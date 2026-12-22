#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Checks that every RPC mocked by the fast state tests still exists in the
real backend and that the mock requests/replies decode with the current
generated protobuf classes.

Usage: python tools/coverage/check_mock_drift.py <rpc-log-prefix>
"""

from __future__ import annotations

import ast
import base64
import glob
import json
import os
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "pylib"))
sys.path.insert(0, str(ROOT / "out" / "pylib"))


def camel_to_snake(name: str) -> str:
    name = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()


def snake_to_camel(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.capitalize() for part in rest)


def backend_types():
    source = (ROOT / "out" / "ts" / "lib" / "generated" / "backend.ts").read_text(
        encoding="utf-8"
    )
    pattern = re.compile(
        r"export async function (\w+)\([^)]*\):[^{]+\{\s*"
        r'return await postProto\("(\w+)", new ([\w.]+)\([^)]*\), ([\w.]+),',
        re.S,
    )
    return {
        method: (camel_to_snake(method), req_type, resp_type)
        for _fn, method, req_type, resp_type in pattern.findall(source)
    }


def special_handlers() -> set[str]:
    source = (ROOT / "qt" / "aqt" / "mediasrv.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "post_handler_list":
                    if isinstance(node.value, ast.List):
                        names = [
                            elt.id
                            for elt in node.value.elts
                            if isinstance(elt, ast.Name)
                        ]
    return {snake_to_camel(name) for name in names}


def exposed_backend_handlers() -> set[str]:
    source = (ROOT / "qt" / "aqt" / "mediasrv.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "exposed_backend_list":
                    if isinstance(node.value, ast.List):
                        names = [
                            elt.value
                            for elt in node.value.elts
                            if isinstance(elt, ast.Constant)
                            and isinstance(elt.value, str)
                        ]
    return {snake_to_camel(name) for name in names}


# Python-only mediasrv handlers have no generated TypeScript wrapper, so their
# protobuf message types are listed here. A tuple item is None when that side
# of the exchange carries no protobuf message.
SPECIAL_PROTO_TYPES: dict[str, tuple[str | None, str | None]] = {
    "buildRwkvStateCache": (None, None),
    "forceBuildRwkvStateCache": (None, None),
    "getUiSplit": (None, "generic.Json"),
    "recomputeRwkvCalibrationData": (None, None),
    "rescheduleRwkvReviewCards": ("decks.DeckId", None),
    "reviewMetricsCancel": ("stats.ReviewMetricsJob", None),
    "reviewMetricsProgress": ("stats.ReviewMetricsJob", "stats.ReviewMetricsProgress"),
    "reviewMetricsStart": ("stats.ReviewMetricsRequest", "stats.ReviewMetricsProgress"),
    "setAdvancedUi": ("generic.Bool", None),
    "totalKnowledgeRwkvCancel": ("stats.TotalKnowledgeRwkvJob", None),
    "totalKnowledgeRwkvProgress": (
        "stats.TotalKnowledgeRwkvJob",
        "stats.TotalKnowledgeRwkvProgress",
    ),
    "totalKnowledgeRwkvStart": (
        "stats.TotalKnowledgeRwkvRequest",
        "stats.TotalKnowledgeRwkvProgress",
    ),
    "updateDeckConfigsAndClose": ("deckConfig.UpdateDeckConfigsRequest", None),
}


def pb2_class(type_name: str):
    module, _, cls = type_name.rpartition(".")
    module_name = f"anki.{camel_to_snake(module)}_pb2" if module else "anki_pb2"
    try:
        obj = __import__(module_name, fromlist=[cls])
    except Exception as exc:
        raise ValueError(f"cannot import {module_name} for {type_name}: {exc}") from exc
    # Nested messages are flattened with underscores in the TypeScript names.
    for part in cls.split("_"):
        obj = getattr(obj, part, None)
        if obj is None:
            raise ValueError(f"unknown protobuf message {type_name} in {module_name}")
    return obj


def main() -> int:
    prefix = sys.argv[1] if len(sys.argv) > 1 else "out/rpc-log"
    files = sorted(glob.glob(f"{prefix}.*.jsonl"))
    if not files:
        print(f"no RPC logs found at {prefix}.*.jsonl")
        return 1

    from anki.collection import Collection

    types = backend_types()

    calls: Counter[str] = Counter()
    undecodable_requests: Counter[str] = Counter()
    undecodable_replies: Counter[str] = Counter()
    untyped_methods: set[str] = set()
    unmapped_specials: set[str] = set()
    unresolved_types: list[str] = []
    specials = special_handlers()
    exposed = exposed_backend_handlers()
    missing_special_mappings = sorted(specials - set(types) - set(SPECIAL_PROTO_TYPES))
    for path in files:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                record = json.loads(line)
                method = record["method"]
                calls[method] += 1
                ok_reply = record.get("status") == 200
                request = base64.b64decode(record.get("request", ""))
                reply = (
                    base64.b64decode(record.get("bodyBase64", "")) if ok_reply else b""
                )
                req_type: str | None
                resp_type: str | None
                if method in types:
                    _snake, req_type, resp_type = types[method]
                elif method in specials:
                    pair = SPECIAL_PROTO_TYPES.get(method)
                    if pair is None:
                        unmapped_specials.add(method)
                        continue
                    req_type, resp_type = pair
                else:
                    untyped_methods.add(method)
                    continue
                if req_type is None and request:
                    undecodable_requests[method] += 1
                    continue
                try:
                    req_cls = pb2_class(req_type) if req_type is not None else None
                    resp_cls = pb2_class(resp_type) if resp_type is not None else None
                except ValueError as exc:
                    unresolved_types.append(f"{method}: {exc}")
                    continue
                if req_cls is not None:
                    try:
                        req_cls().ParseFromString(request)
                    except Exception:
                        undecodable_requests[method] += 1
                if ok_reply and resp_cls is not None:
                    try:
                        resp_cls().ParseFromString(reply)
                    except Exception:
                        undecodable_replies[method] += 1

    missing_types = sorted(untyped_methods)
    with tempfile.TemporaryDirectory(prefix="clanki-drift-") as tmpdir:
        col = Collection(os.path.join(tmpdir, "collection.anki2"))
        try:
            backend = col._backend
            missing: list[str] = []
            not_exposed: list[str] = []
            raw_methods = 0
            special_methods = 0
            for method in sorted(calls):
                snake = camel_to_snake(method)
                if method not in specials and method not in exposed:
                    not_exposed.append(method)
                elif hasattr(backend, f"{snake}_raw"):
                    raw_methods += 1
                elif method in specials:
                    special_methods += 1
                else:
                    missing.append(method)
        finally:
            col.close()

    print(f"RPC logs: {len(files)} files, {sum(calls.values())} mocked calls")
    print(f"distinct mocked RPC methods: {len(calls)}")
    print(f"  backed by Rust raw method: {raw_methods}")
    print(f"  backed by Python mediasrv handler: {special_methods}")
    print(f"  undecodable requests: {sum(undecodable_requests.values())}")
    print(f"  undecodable replies: {sum(undecodable_replies.values())}")
    if missing:
        print("MISSING FROM REAL BACKEND:", ", ".join(missing))
    if not_exposed:
        print("NOT EXPOSED BY MEDIASRV:", ", ".join(not_exposed))
    if missing_types:
        print("NO PROTOBUF TYPE FOR MOCKED RPC:", ", ".join(missing_types))
    if missing_special_mappings:
        print(
            "NO PROTO MAPPING FOR SPECIAL HANDLER:",
            ", ".join(missing_special_mappings),
        )
    if unmapped_specials:
        print(
            "MOCKED SPECIAL HANDLER WITHOUT MAPPING:",
            ", ".join(sorted(unmapped_specials)),
        )
    if unresolved_types:
        print("UNRESOLVED PROTOBUF TYPES:", "; ".join(unresolved_types))
    if undecodable_requests:
        print("UNDECODABLE REQUEST METHODS:", dict(undecodable_requests))
    if undecodable_replies:
        print("UNDECODABLE REPLY METHODS:", dict(undecodable_replies))
    ok = (
        not missing
        and not not_exposed
        and not missing_types
        and not missing_special_mappings
        and not unmapped_specials
        and not unresolved_types
        and not undecodable_requests
        and not undecodable_replies
    )
    print("drift check:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
