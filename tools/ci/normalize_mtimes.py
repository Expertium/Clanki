# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Normalize source file mtimes so restored build caches can be reused.

Cargo and ninja decide what to rebuild by comparing source file mtimes with
cached output mtimes. A fresh checkout gives every source file the current
time, so every cached artifact looks stale. After restoring a build cache we
therefore set unchanged tracked files (including submodule files) to an
older timestamp than any restored cache output, and leave files whose git blob
differs from the cached tree at their checkout time.

The manifest of the tree that produced the build cache is kept inside out/,
which is the directory saved by actions/cache. It is written to a pending file
until `--promote` runs after a successful build, so a failed build can never
save a manifest that describes artifacts which were never produced. The legacy
hidden name is also written so older cache keys that list it still restore and
save cleanly.
"""

import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MANIFEST = Path("out/source-tree-manifest.json")
LEGACY_MANIFEST = Path("out/.source-tree-manifest.json")
PENDING_MANIFEST = Path("out/source-tree-manifest.pending.json")
CI_MANIFEST = Path("ci-manifest/source-tree-manifest.json")
# Older than any restored cache output, but not before 1980: zip files (created
# by the installer tests) reject timestamps before the DOS epoch.
OLD_TIME = 315619200  # 1980-01-02 UTC
# node_modules comes from a separate cache. Pin its outputs just after the
# restored tools that YarnInstall lists as inputs, while staying before the
# downstream build outputs stored in the same out cache.


def git(*args: str, cwd: str | None = None) -> bytes:
    return subprocess.check_output(["git", *args], cwd=cwd)


def ensure_clean_working_tree() -> None:
    """Refuse to trust committed hashes when tracked files are modified locally."""
    status = git("status", "--porcelain", "--untracked-files=no").decode().strip()
    if status:
        raise SystemExit(
            "normalize_mtimes requires a clean working tree; "
            f"tracked files differ from HEAD:\n{status}"
        )


def tracked_tree() -> dict[str, str]:
    tree: dict[str, str] = {}
    output = git("ls-tree", "-r", "-z", "HEAD")
    for record in output.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, kind, sha = meta.decode().split()
        if kind == "blob":
            tree[path.decode()] = sha
    if not Path(".gitmodules").exists():
        return tree
    paths = subprocess.run(
        ["git", "config", "--file", ".gitmodules", "--get-regexp", r"\.path$"],
        capture_output=True,
        check=False,
    ).stdout
    for line in paths.decode().splitlines():
        submodule = line.rsplit(None, 1)[1]
        if (Path(submodule) / ".git").exists():
            output = git("ls-tree", "-r", "-z", "HEAD", cwd=submodule)
            for record in output.split(b"\0"):
                if not record:
                    continue
                meta, path = record.split(b"\t", 1)
                mode, kind, sha = meta.decode().split()
                if kind == "blob":
                    tree[f"{submodule}/{path.decode()}"] = sha
        else:
            hash_plain_directory(tree, submodule)
    return tree


def hash_plain_directory(tree: dict[str, str], submodule: str) -> None:
    base = Path(submodule)
    if not base.is_dir():
        return
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for filename in filenames:
            if filename == ".git":
                continue
            path = Path(dirpath) / filename
            if path.is_symlink():
                data = os.readlink(path).encode()
            else:
                data = path.read_bytes()
            sha = hashlib.sha1(
                b"blob " + str(len(data)).encode() + b"\0" + data
            ).hexdigest()
            relative = path.relative_to(base).as_posix()
            tree[f"{submodule}/{relative}"] = sha


YARN_INPUTS = {"package.json", "yarn.lock", ".yarnrc.yml"}
PROTO_GENERATED = (
    Path("out/rslib/proto/descriptors.bin"),
    Path("out/pylib/anki/_backend_generated.py"),
    Path("out/ts/lib/generated/backend.ts"),
)
FTL_GENERATED = (
    Path("out/pylib/anki/_fluent.py"),
    Path("out/ts/lib/generated/ftl.ts"),
)
COVERAGE_SUPPORT_DIRS = (
    Path("out/python-libs"),
    Path("out/extracted/protoc"),
    Path("out/rust/llvm-cov-target/cov-support"),
)


def set_time(path: Path, when: int) -> None:
    try:
        os.utime(path, (when, when))
    except OSError:
        pass


def set_old_time(path: Path) -> None:
    set_time(path, OLD_TIME)


BUILD_DIR = Path("out")
NODE_MODULES = BUILD_DIR / "node_modules"
NODE_MODULES_MARKERS = (NODE_MODULES / ".marker", NODE_MODULES / "marker")


def node_modules_time() -> int:
    # YarnInstall lists the restored runner and yarn launcher as inputs, so the
    # restored node_modules outputs must be newer than them, while staying older
    # than the downstream build outputs saved in the same out cache.
    rust_dir = BUILD_DIR / "rust"
    tools = list(rust_dir.glob("*/runner.exe")) + list(rust_dir.glob("*/runner"))
    for relative in (
        "extracted/node/yarn.cmd",
        "extracted/node/yarn",
        "extracted/node/bin/yarn",
    ):
        tools.append(BUILD_DIR / relative)
    times = [tool.stat().st_mtime for tool in tools if tool.exists()]
    if not times:
        return OLD_TIME + 30
    return int(max(times)) + 1


def invalidate_node_modules_marker() -> None:
    """Force ninja to reinstall when package.json or the lockfile changed."""
    for marker in NODE_MODULES_MARKERS:
        marker.unlink(missing_ok=True)


def pin_node_modules_outputs() -> None:
    """Make restored node_modules outputs older than downstream cached outputs."""
    when = node_modules_time()
    build_ninja = BUILD_DIR / "build.ninja"
    if build_ninja.exists():
        for line in build_ninja.read_text(errors="ignore").splitlines():
            if ": YarnInstall" not in line:
                continue
            for token in line.split():
                token = token.rstrip(":")
                for separator in ("\\", "/"):
                    prefix = f"$builddir{separator}"
                    if not token.startswith(prefix):
                        continue
                    rel = token.removeprefix(prefix).replace("\\", "/")
                    if rel.startswith("node_modules/"):
                        path = BUILD_DIR / rel
                        if path.is_file():
                            set_time(path, when)
    for marker in NODE_MODULES_MARKERS:
        if marker.exists():
            set_time(marker, when)
    bin_dir = NODE_MODULES / ".bin"
    if bin_dir.is_dir():
        for entry in bin_dir.iterdir():
            if entry.is_file():
                set_time(entry, when)


def normalize_coverage_support(changed_paths: set[str]) -> None:
    """Validate or pin restored coverage support files against tracked inputs."""
    proto_changed = any(
        path.startswith(("proto/", "rslib/proto/")) for path in changed_paths
    )
    ftl_changed = any(
        path.startswith(("ftl/", "rslib/i18n/")) for path in changed_paths
    )
    for paths, changed in (
        (PROTO_GENERATED, proto_changed),
        (FTL_GENERATED, ftl_changed),
    ):
        for path in paths:
            if changed:
                path.unlink(missing_ok=True)
            elif path.exists():
                set_old_time(path)

    buildhash = Path("out/buildhash")
    if buildhash.exists():
        # Like the build runner on non-release builds, keep the cached hash so
        # changing commit does not trigger a full rebuild of the anki crate.
        set_old_time(buildhash)
    else:
        buildhash.parent.mkdir(parents=True, exist_ok=True)
        buildhash.write_text(git("rev-parse", "--short=8", "HEAD").decode().strip())

    for directory in COVERAGE_SUPPORT_DIRS:
        if not directory.exists():
            continue
        for path in directory.rglob("*"):
            if path.is_file():
                set_old_time(path)


def promote_manifest() -> None:
    if not PENDING_MANIFEST.exists():
        print("normalize_mtimes: no pending manifest to promote")
        return
    serialized = PENDING_MANIFEST.read_text()
    MANIFEST.write_text(serialized)
    LEGACY_MANIFEST.write_text(serialized)
    PENDING_MANIFEST.unlink()


def stage_manifest() -> None:
    """Write the current source tree as a pending manifest without touching mtimes."""
    current = tracked_tree()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    PENDING_MANIFEST.write_text(json.dumps(current, separators=(",", ":")))


def load_previous() -> tuple[dict[str, str] | None, str]:
    # A manifest saved beside a restored build or coverage cache must win over
    # the separate CI manifest: it describes the artifacts in that cache.
    # The CI manifest is only a fallback for cache misses and the fast path.
    for candidate, label in (
        (MANIFEST, "visible"),
        (LEGACY_MANIFEST, "legacy"),
        (CI_MANIFEST, "ci"),
    ):
        if candidate.exists():
            return json.loads(candidate.read_text()), label
    return None, "none"


def change_flags(changes: set[str], has_previous: bool) -> dict[str, bool]:
    if not has_previous:
        return {
            "source-changed": True,
            "outputs-changed": True,
        }

    def matches(path: str, prefixes: tuple[str, ...]) -> bool:
        return any(path == prefix or path.startswith(prefix) for prefix in prefixes)

    rust = any(
        matches(
            path,
            (
                "rslib/",
                "pylib/rsbridge/",
                "proto/",
                "build/",
                "Cargo.toml",
                "Cargo.lock",
                "rust-toolchain.toml",
                ".cargo/",
            ),
        )
        or path.endswith(".rs")
        or path.endswith("Cargo.toml")
        for path in changes
    )
    proto = any(
        matches(path, ("proto/", "rslib/proto/")) or path.endswith(".proto")
        for path in changes
    )
    ftl = any(
        matches(path, ("ftl/", "rslib/i18n/")) or path.endswith(".ftl")
        for path in changes
    )
    ts = any(
        matches(
            path,
            (
                "ts/",
                "package.json",
                "yarn.lock",
                ".yarnrc.yml",
                "svelte.config.js",
                "vite.config.ts",
                "playwright.config.ts",
                "playwright.state.config.ts",
                "tsconfig.json",
            ),
        )
        for path in changes
    )
    qt_build = any(
        path.startswith("qt/") and not path.endswith(".py") for path in changes
    )

    def pure_source(path: str) -> bool:
        return (
            (path.startswith(("pylib/", "qt/")) and path.endswith(".py"))
            or matches(
                path,
                (
                    "docs/",
                    "release-notes/",
                    "spec/",
                    ".github/",
                    "tools/",
                ),
            )
            or path.endswith(".md")
        )

    outputs_changed = (
        rust
        or proto
        or ftl
        or ts
        or qt_build
        or any(not pure_source(path) for path in changes)
    )
    return {
        "source-changed": bool(changes),
        "outputs-changed": outputs_changed,
    }


def classify() -> None:
    current = tracked_tree()
    previous, _ = load_previous()
    if previous is None:
        flags = change_flags(set(), False)
    else:
        changes = {
            path for path, sha in current.items() if previous.get(path) != sha
        } | (set(previous) - set(current))
        flags = change_flags(changes, True)
    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with open(output_file, "a", encoding="utf-8") as handle:
            for name, value in flags.items():
                handle.write(f"{name}={str(value).lower()}\n")


def main() -> None:
    ensure_clean_working_tree()
    current = tracked_tree()
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    previous, source = load_previous()
    source_changed = True
    if previous is not None:
        changed = 0
        changed_paths: set[str] = set()
        unchanged: list[Path] = []
        for path, sha in current.items():
            file = Path(path)
            if not file.is_file():
                continue
            if previous.get(path) != sha:
                changed += 1
                changed_paths.add(path)
            else:
                unchanged.append(file)
        if unchanged:
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(set_old_time, unchanged))
        if changed_paths & YARN_INPUTS:
            invalidate_node_modules_marker()
        else:
            pin_node_modules_outputs()
        removed = set(previous) - set(current)
        normalize_coverage_support(changed_paths | removed)
        source_changed = bool(changed_paths or removed)
        print(
            f"normalize_mtimes: {source} manifest, "
            f"{changed + len(removed)}/{len(current)} tracked files changed"
        )
    else:
        print("normalize_mtimes: no cached manifest; leaving mtimes unchanged")
    if output_file := os.environ.get("GITHUB_OUTPUT"):
        with open(output_file, "a", encoding="utf-8") as handle:
            handle.write(f"source-changed={str(source_changed).lower()}\n")
    serialized = json.dumps(current, separators=(",", ":"))
    PENDING_MANIFEST.write_text(serialized)


if __name__ == "__main__":
    if "--promote" in sys.argv[1:]:
        promote_manifest()
    elif "--stage" in sys.argv[1:]:
        stage_manifest()
    elif "--classify" in sys.argv[1:]:
        classify()
    else:
        main()
