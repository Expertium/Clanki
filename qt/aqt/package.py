# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Helpers for the packaged version of Anki."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

from anki.collection import GithubRelease, Progress
from anki.utils import is_win
from aqt.progress import ProgressUpdate
from aqt.utils import openLink, tr


def uv_binary() -> str | None:
    """Return the path to the uv binary."""
    return os.environ.get("ANKI_LAUNCHER_UV")


def launcher_root() -> str | None:
    """Return the path to the launcher root directory (AnkiProgramFiles)."""
    return os.environ.get("UV_PROJECT")


def venv_binary(cmd: str) -> str | None:
    """Return the path to a binary in the launcher's venv."""
    root = launcher_root()
    if not root:
        return None

    root_path = Path(root)
    if is_win:
        binary_path = root_path / ".venv" / "Scripts" / cmd
    else:
        binary_path = root_path / ".venv" / "bin" / cmd

    return str(binary_path)


def add_python_requirements(reqs: list[str]) -> tuple[bool, str]:
    """Add Python requirements to the launcher venv using uv add.

    Returns (success, output)"""

    binary = uv_binary()
    if not binary:
        return (False, "Not in packaged build.")

    uv_cmd = [binary, "add"] + reqs
    result = subprocess.run(uv_cmd, capture_output=True, text=True, check=False)

    if result.returncode == 0:
        root = launcher_root()
        if root:
            sync_marker = Path(root) / ".sync_complete"
            sync_marker.touch()

        return (True, result.stdout)
    else:
        return (False, result.stderr)


def download_github_update_and_install(release: GithubRelease) -> None:
    from aqt import mw

    if release.filename.endswith(".msi"):
        args = ["msiexec", "/i"]
    elif release.filename.endswith(".dmg"):
        args = ["open"]
    else:
        openLink(release.url)
        return

    def on_success(output_path: str) -> None:
        with contextlib.suppress(ResourceWarning):
            creationflags = 0
            if sys.platform == "win32":
                creationflags = (
                    subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
                )
            args.append(output_path)
            subprocess.Popen(
                args,
                start_new_session=True,
                creationflags=creationflags,
            )

        mw.app.quit()

    def update_progress(progress: Progress, update: ProgressUpdate) -> None:
        if not progress.HasField("download_update"):
            return
        download_update = progress.download_update
        if download_update.total_bytes:
            update.label = tr.qt_misc_downloading_update(
                count=download_update.downloaded_bytes // (1024 * 1024),
                total=download_update.total_bytes // (1024 * 1024),
            )
            update.value = download_update.downloaded_bytes
            update.max = download_update.total_bytes
        if update.user_wants_abort:
            update.abort = True

    from aqt.operations import QueryOp

    QueryOp(
        parent=mw,
        op=lambda col: col._backend.download_release(release),
        success=on_success,
    ).with_backend_progress(update_progress).run_in_background()
