# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Tests for mediasrv security utilities."""

from __future__ import annotations

import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

import pytest

import aqt
import aqt.rwkv_scheduler as rwkv
from anki import decks_pb2, image_occlusion_pb2, notes_pb2
from anki.stats_pb2 import CardStatsResponse, GraphsRequest, GraphsResponse
from aqt import mediasrv, stats_prefetch
from aqt.mediasrv import (
    RWKV_RETRIEVABILITY_LATER_HEADER,
    RWKV_STATS_PENDING_HEADER,
    TRUSTED_PAGE_CSP,
    UNTRUSTED_MEDIA_CSP,
    BundledFileRequest,
    LegacyPage,
    LocalFileRequest,
    NotFound,
    PageContext,
    UnsafePathException,
    _add_rwkv_curve,
    _check_dynamic_request_permissions,
    _editor_content_security_policy,
    _extract_addon_request,
    _extract_collection_post_request,
    _handle_builtin_file_request,
    _handle_local_file_request,
    _legacy_editor_content_security_policy,
    _rwkv_raw_backend_mutation_note_ids,
    _should_log_request,
    _untrusted_sveltekit_content_security_policy,
    app,
    card_stats,
    ensure_safe_path,
    get_sveltekit_route,
    graphs,
    is_localhost_origin,
    legacy_page_data,
    post_handler_list,
    post_handlers,
    reschedule_rwkv_review_cards,
)
from aqt.rwkv_scheduler import (
    RwkvIntervalOverride,
    RwkvReviewPrediction,
    RwkvStatsPreparationStatus,
    set_reviewer_backend,
)


def test_rwkv_raw_backend_mutation_scopes() -> None:
    update_notes = notes_pb2.UpdateNotesRequest(
        notes=[notes_pb2.Note(id=10), notes_pb2.Note(id=20)]
    )
    update_image = image_occlusion_pb2.UpdateImageOcclusionNoteRequest(note_id=30)

    assert _rwkv_raw_backend_mutation_note_ids("add_note", b"") == ()
    assert _rwkv_raw_backend_mutation_note_ids("add_image_occlusion_note", b"") == ()
    assert _rwkv_raw_backend_mutation_note_ids(
        "update_notes",
        update_notes.SerializeToString(),
    ) == (10, 20)
    assert _rwkv_raw_backend_mutation_note_ids(
        "update_image_occlusion_note",
        update_image.SerializeToString(),
    ) == (30,)
    assert _rwkv_raw_backend_mutation_note_ids("remove_notes", b"") is None


def test_post_handler_list_has_no_rwkv_workload_handlers() -> None:
    # Pins spec/deck-options.md deck-options.simulator-fsrs-only: the desktop
    # no longer serves the RWKV workload simulation endpoints.
    from aqt import rwkv_scheduler

    handler_names = {handler.__name__ for handler in post_handler_list}

    assert "reschedule_rwkv_review_cards" in handler_names
    assert not {name for name in handler_names if "workload" in name}
    assert not hasattr(rwkv_scheduler, "simulate_rwkv_workload")


class TestEnsureSafePath:
    def setup_method(self) -> None:
        self.tmpdir = tempfile.mkdtemp()
        subdir = Path(self.tmpdir) / "sub"
        subdir.mkdir()
        (subdir / "file.txt").write_text("ok")

    def test_valid_subpath(self) -> None:
        result = ensure_safe_path(self.tmpdir, "sub/file.txt")
        assert result == os.path.join(os.path.realpath(self.tmpdir), "sub", "file.txt")

    def test_rejects_parent_traversal(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, "../etc/passwd")

    def test_rejects_double_traversal(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, "sub/../../etc/passwd")

    def test_rejects_absolute_path_escape(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, "/etc/passwd")

    def test_rejects_base_dir_itself(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, ".")

    def test_rejects_empty_path(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, "")

    def test_accepts_pathlib_args(self) -> None:
        result = ensure_safe_path(Path(self.tmpdir), Path("sub/file.txt"))
        assert result.endswith(os.path.join("sub", "file.txt"))

    def test_normalizes_redundant_separators(self) -> None:
        result = ensure_safe_path(self.tmpdir, "sub///file.txt")
        assert result == os.path.join(os.path.realpath(self.tmpdir), "sub", "file.txt")

    def test_rejects_traversal_after_normalization(self) -> None:
        with pytest.raises(UnsafePathException):
            ensure_safe_path(self.tmpdir, "sub/../../../etc/passwd")


class TestIsLocalhostOrigin:
    @pytest.mark.parametrize(
        "origin",
        [
            "http://127.0.0.1:40000",
            "http://localhost:40000",
            "http://[::1]:40000",
            "https://127.0.0.1:40000",
            "https://localhost:40000",
            "https://[::1]:40000",
            "http://127.0.0.1",
            "http://localhost",
            "http://[::1]",
            "http://127.0.0.1/",
            "http://localhost/path",
        ],
    )
    def test_allowed_origins(self, origin: str) -> None:
        assert is_localhost_origin(origin) is True

    @pytest.mark.parametrize(
        "origin",
        [
            "http://evil.com",
            "http://127.0.0.1.evil.com",
            "http://localhost.evil.com",
            "http://evil.com:127.0.0.1",
            "http://notlocalhost:40000",
            "https://evil.com",
            "",
        ],
    )
    def test_rejected_origins(self, origin: str) -> None:
        assert is_localhost_origin(origin) is False


class TestGetSveltekitRoute:
    def test_deck_options_is_internal_page(self) -> None:
        assert get_sveltekit_route("deck-options") == "deck-options"
        assert get_sveltekit_route("deck-options/_app/start.js") == "deck-options"

    def test_removed_dynamic_desired_retention_plot_is_not_a_page(self) -> None:
        assert get_sveltekit_route("dynamic-desired-retention-plot") is None


class TestRequestLogging:
    def test_latest_progress_polling_is_not_logged(self) -> None:
        assert not _should_log_request("_anki/latestProgress")

    def test_regular_requests_are_logged(self) -> None:
        assert _should_log_request("_anki/evaluateParamsLegacy")


def _fake_main_window(
    monkeypatch: pytest.MonkeyPatch,
    graphs_raw: Any,
    run_in_background: Any = None,
    col_mod: int = 100,
    today: int = 5,
    advanced_ui: bool = False,
) -> list[Any]:
    """A main window for the graphs handler: a backend, a collection state
    and a task runner. The returned list holds the background tasks; they
    run only when `run_in_background` is given."""
    stats_prefetch.clear()
    tasks: list[Any] = []

    def collect(task: Any) -> None:
        tasks.append(task)
        if run_in_background is not None:
            run_in_background(task)

    monkeypatch.setattr(
        aqt,
        "mw",
        SimpleNamespace(
            col=SimpleNamespace(
                mod=col_mod,
                sched=SimpleNamespace(today=today),
                get_config_bool=lambda key: advanced_ui,
                _backend=SimpleNamespace(graphs_raw=graphs_raw),
            ),
            taskman=SimpleNamespace(
                run_in_background=collect,
                # the handler hops to the main thread before it starts the
                # prefetch (see the test at the end of this file)
                run_on_main=lambda closure: closure(),
            ),
        ),
        raising=False,
    )
    return tasks


def _record_prepare(calls: list[str], status: Any) -> Any:
    def prepare(reviewer: object, search: str, **kwargs: object) -> Any:
        calls.append(search)
        return status

    return prepare


def _serve_graphs(request: GraphsRequest) -> Any:
    with app.test_request_context(data=request.SerializeToString()):
        return graphs()


class TestGraphs:
    @pytest.mark.parametrize(
        ("status", "expected_header"),
        [
            ("PENDING", "1"),
            ("READY", None),
        ],
    )
    def test_graphs_sets_rwkv_pending_header(
        self,
        monkeypatch: pytest.MonkeyPatch,
        status: str,
        expected_header: str | None,
    ) -> None:
        calls: list[str] = []
        _fake_main_window(monkeypatch, lambda data: b"graph-data")
        monkeypatch.setattr(
            rwkv,
            "prepare_stats_retrievability_scores",
            _record_prepare(calls, getattr(RwkvStatsPreparationStatus, status)),
        )
        response = _serve_graphs(GraphsRequest(search="rated:7", days=365))

        assert calls == ["rated:7"]
        assert response.get_data() == b"graph-data"
        assert response.headers.get("Content-Type") == "application/binary"
        assert response.headers.get(RWKV_STATS_PENDING_HEADER) == expected_header

    @pytest.mark.parametrize(
        ("graphs", "prepared"),
        [
            ((), True),
            (("RETRIEVABILITY", "REVIEWS"), True),
            (("REVIEWS", "CARD_COUNTS", "TRUE_RETENTION"), False),
        ],
    )
    def test_graphs_prepare_rwkv_scores_only_for_the_retrievability_graph(
        self,
        monkeypatch: pytest.MonkeyPatch,
        graphs: tuple[str, ...],
        prepared: bool,
    ) -> None:
        calls: list[str] = []
        _fake_main_window(monkeypatch, lambda data: b"graph-data")
        monkeypatch.setattr(
            rwkv,
            "prepare_stats_retrievability_scores",
            _record_prepare(calls, RwkvStatsPreparationStatus.PENDING),
        )
        response = _serve_graphs(
            GraphsRequest(
                search="deck:current",
                days=365,
                graphs=[getattr(GraphsRequest, name) for name in graphs],
            )
        )

        assert calls == (["deck:current"] if prepared else [])
        assert response.get_data() == b"graph-data"
        assert response.headers.get(RWKV_STATS_PENDING_HEADER) == (
            "1" if prepared else None
        )

    @pytest.mark.parametrize("rwkv", [True, False])
    def test_graphs_leave_rwkv_retrievability_for_later_when_asked(
        self, monkeypatch: pytest.MonkeyPatch, rwkv: bool
    ) -> None:
        # Pins spec/ui.md#ui.stats-one-algorithm: under RWKV the other graphs
        # do not wait for RWKV to score the search
        prepared: list[str] = []
        backend_requests: list[GraphsRequest] = []

        def graphs_raw(data: bytes) -> bytes:
            backend_request = GraphsRequest()
            backend_request.ParseFromString(data)
            backend_requests.append(backend_request)
            return b"other-graphs"

        _fake_main_window(monkeypatch, graphs_raw)
        monkeypatch.setattr(
            "aqt.rwkv_scheduler.prepare_stats_retrievability_scores",
            _record_prepare(prepared, RwkvStatsPreparationStatus.PENDING),
        )
        monkeypatch.setattr(
            "aqt.rwkv_scheduler.rwkv_collection_active", lambda reviewer: rwkv
        )

        response = _serve_graphs(
            GraphsRequest(
                search="deck:current", days=365, rwkv_retrievability_later=True
            )
        )

        if rwkv:
            # every graph but Retrievability, and no RWKV scoring yet
            assert prepared == []
            assert response.get_data() == b"other-graphs"
            assert response.headers.get(RWKV_RETRIEVABILITY_LATER_HEADER) == "1"
            assert response.headers.get(RWKV_STATS_PENDING_HEADER) is None
            (backend_request,) = backend_requests
            assert set(backend_request.graphs) == set(GraphsRequest.Graph.values()) - {
                GraphsRequest.RETRIEVABILITY
            }
        else:
            # FSRS-7: one response with every graph, as before
            assert prepared == ["deck:current"]
            assert response.get_data() == b"other-graphs"
            assert response.headers.get(RWKV_RETRIEVABILITY_LATER_HEADER) is None
            (backend_request,) = backend_requests
            assert list(backend_request.graphs) == []


class TestStatsPrefetch:
    """aqt.stats_prefetch: after a Simple-mode graphs request the Advanced
    graphs are computed in the background, and the page's switch takes them."""

    @pytest.fixture(autouse=True)
    def _clear(self) -> Any:
        stats_prefetch.clear()
        yield
        stats_prefetch.clear()

    @staticmethod
    def _simple_request() -> Any:
        return GraphsRequest(
            search="deck:current",
            days=365,
            graphs=[
                GraphsRequest.REVIEWS,
                GraphsRequest.CARD_COUNTS,
                GraphsRequest.TRUE_RETENTION,
            ],
        )

    def _advanced_request(self) -> Any:
        return stats_prefetch.advanced_request(self._simple_request())

    def test_the_advanced_request_of_a_simple_one(self) -> None:
        advanced = stats_prefetch.advanced_request(self._simple_request())
        assert advanced is not None
        assert advanced.search == "deck:current"
        assert advanced.days == 365
        assert list(advanced.graphs) == []
        assert advanced.rwkv_retrievability_later
        # a request for every graph is an Advanced one already, and a request
        # for Retrievability alone is the page's later RWKV request
        assert stats_prefetch.advanced_request(GraphsRequest(days=365)) is None
        assert (
            stats_prefetch.advanced_request(
                GraphsRequest(days=365, graphs=[GraphsRequest.RETRIEVABILITY])
            )
            is None
        )

    def test_the_identical_request_takes_the_result_once(self) -> None:
        request = self._advanced_request()
        stats_prefetch.start(
            request, (100, 5), lambda req: (b"out", {"h": "1"}), lambda task: task()
        )
        assert stats_prefetch.take(request, lambda: (100, 5)) == (b"out", {"h": "1"})
        assert stats_prefetch.take(request, lambda: (100, 5)) is None

    @pytest.mark.parametrize(
        ("days", "state"),
        [
            (30, (100, 5)),  # another period
            (365, (101, 5)),  # the collection changed
            (365, (100, 6)),  # a new day
        ],
    )
    def test_anything_else_computes_again(
        self, days: int, state: tuple[int, int]
    ) -> None:
        request = self._advanced_request()
        stats_prefetch.start(
            request, (100, 5), lambda req: (b"out", {}), lambda task: task()
        )
        other = GraphsRequest(
            search="deck:current", days=days, graphs=[], rwkv_retrievability_later=True
        )
        assert stats_prefetch.take(other, lambda: state) is None

    def test_a_failed_prefetch_computes_again(self) -> None:
        def fail(request: Any) -> Any:
            raise RuntimeError("backend")

        request = self._advanced_request()
        stats_prefetch.start(request, (1, 1), fail, lambda task: task())
        assert stats_prefetch.take(request, lambda: (1, 1)) is None

    def test_the_same_request_is_not_started_twice(self) -> None:
        request = self._advanced_request()
        started: list[Any] = []
        for _ in range(3):
            stats_prefetch.start(
                request,
                (100, 5),
                lambda req: (b"out", {}),
                lambda task: started.append(task) or task(),
            )
        assert len(started) == 1

    def test_the_handler_prefetches_after_a_simple_request_and_serves_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend_calls: list[GraphsRequest] = []

        def graphs_raw(data: bytes) -> bytes:
            parsed = GraphsRequest()
            parsed.ParseFromString(data)
            backend_calls.append(parsed)
            # the mode the collection is in while the prefetch runs
            return GraphsResponse(
                rollover_hour=len(parsed.graphs), advanced_ui=False
            ).SerializeToString()

        _fake_main_window(
            monkeypatch,
            graphs_raw,
            run_in_background=lambda task: task(),
            advanced_ui=True,
        )
        monkeypatch.setattr(
            rwkv,
            "prepare_stats_retrievability_scores",
            lambda reviewer, search, **kwargs: RwkvStatsPreparationStatus.READY,
        )
        monkeypatch.setattr(rwkv, "rwkv_collection_active", lambda reviewer: True)

        _serve_graphs(self._simple_request())
        # the Simple request, then the Advanced one in the background
        simple_call, advanced_call = backend_calls
        assert list(simple_call.graphs) == [
            GraphsRequest.REVIEWS,
            GraphsRequest.CARD_COUNTS,
            GraphsRequest.TRUE_RETENTION,
        ]
        assert set(advanced_call.graphs) == set(GraphsRequest.Graph.values()) - {
            GraphsRequest.RETRIEVABILITY
        }

        # the switch's request is answered without the backend, and carries
        # the UI mode of the moment it is served
        advanced = GraphsRequest(
            search="deck:current", days=365, graphs=[], rwkv_retrievability_later=True
        )
        response = _serve_graphs(advanced)
        served = GraphsResponse()
        served.ParseFromString(response.get_data())
        assert served.rollover_hour == len(advanced_call.graphs)
        assert served.advanced_ui
        assert len(backend_calls) == 2

    def test_writing_the_ui_mode_flag_keeps_the_prefetch(self) -> None:
        col = SimpleNamespace(mod=100)
        request = self._advanced_request()
        stats_prefetch.start(
            request, (100, 5), lambda req: (b"out", {}), lambda task: task()
        )
        # the switch writes the flag, which changes the modification time
        with stats_prefetch.ui_mode_write(col):
            col.mod = 101
        assert stats_prefetch.take(request, lambda: (101, 5)) == (b"out", {})

    def test_any_other_write_during_the_ui_mode_write_ends_it(self) -> None:
        col = SimpleNamespace(mod=100)
        request = self._advanced_request()
        stats_prefetch.start(
            request, (100, 5), lambda req: (b"out", {}), lambda task: task()
        )
        with stats_prefetch.ui_mode_write(col):
            col.mod = 101
        # a review answered afterwards moves the modification time again
        assert stats_prefetch.take(request, lambda: (102, 5)) is None


def _make_media_file(tmpdir: str, filename: str, content: bytes = b"test") -> str:
    path = os.path.join(tmpdir, filename)
    with open(path, "wb") as f:
        f.write(content)
    return filename


def _get_csp(response) -> str | None:
    return response.headers.get("Content-Security-Policy")


def _csp_directives(csp: str) -> dict[str, str]:
    directives = {}
    for part in csp.split(";"):
        name, _, value = part.strip().partition(" ")
        directives[name] = value
    return directives


def _local_file_response(
    filename: str, content: bytes, *, untrusted: bool = True
) -> Any:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        fname = _make_media_file(tmpdir, filename, content)
        req = LocalFileRequest(root=tmpdir, path=fname, untrusted=untrusted)
        with app.test_request_context():
            return _handle_local_file_request(req)


class TestMediaFileCSP:
    """CSP headers on media file responses should block script execution."""

    @pytest.mark.parametrize("doctype", ["html", "svg"])
    def test_doc_has_csp_header(self, doctype: str) -> None:
        resp = _local_file_response(
            f"test.{doctype}", f"<{doctype}></{doctype}>".encode()
        )
        csp = _get_csp(resp)
        assert csp is not None, f"{doctype} response must have CSP header"

    def test_csp_blocks_connect_to_local_api(self) -> None:
        """Scripts must not be able to fetch() the local /_anki/ API.

        Even if script-src somehow gets relaxed in the future, connect-src
        should not allow http: (which includes http://127.0.0.1).
        """
        resp = _local_file_response("test.svg", b"<svg></svg>")
        csp = _get_csp(resp)
        assert csp is not None

        directives = _csp_directives(csp)
        connect_src = directives.get("connect-src", directives.get("default-src"))
        assert connect_src == "'none'", (
            f"CSP must not allow connections (enables local API access): {csp}"
        )

    def test_untrusted_media_is_sandboxed(self) -> None:
        resp = _local_file_response("test.svg", b"<svg></svg>")
        csp = _get_csp(resp)
        assert csp == UNTRUSTED_MEDIA_CSP

        directives = _csp_directives(csp)
        assert directives["default-src"] == "'none'"
        assert directives["script-src"] == "'none'"
        assert directives["connect-src"] == "'none'"
        assert directives["object-src"] == "'none'"
        assert directives["frame-src"] == "'none'"
        assert directives["child-src"] == "'none'"
        assert directives["base-uri"] == "'none'"
        assert directives["form-action"] == "'none'"
        assert directives["sandbox"] == "allow-same-origin"
        assert "frame-ancestors" not in directives

    def test_untrusted_media_can_load_its_own_presentation(self) -> None:
        """Media embedded via <object>/<iframe> is a document of its own, and has to
        be able to load the stylesheets/images/fonts stored next to it."""
        directives = _csp_directives(UNTRUSTED_MEDIA_CSP)

        assert directives["style-src"] == "'self' 'unsafe-inline'"
        assert directives["img-src"] == "'self'"
        assert directives["font-src"] == "'self'"
        assert directives["media-src"] == "'self'"

        # ...but only passive resources, and only from our own server, so that
        # cards can neither execute code nor phone home
        for directive in ("script-src", "connect-src", "object-src", "frame-src"):
            assert directives[directive] == "'none'"
        for name, value in directives.items():
            assert not any(
                remote in value for remote in ("http:", "https:", "data:", "*")
            ), f"{name} must not allow remote sources: {value}"

    def test_trusted_local_file_does_not_get_untrusted_media_csp(self) -> None:
        """Add-on exports use LocalFileRequest too, but should not be sandboxed."""
        resp = _local_file_response("addon.html", b"<html></html>", untrusted=False)
        assert _get_csp(resp) is None


class TestRwkvReschedule:
    @pytest.mark.parametrize("deck_id", [None, 100])
    def test_reschedule_forwards_requested_deck_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
        deck_id: int | None,
    ) -> None:
        mw = object()
        calls: list[tuple[object, int | None]] = []

        def reschedule(mw_arg: object, *, deck_id: int | None = None) -> None:
            calls.append((mw_arg, deck_id))

        monkeypatch.setattr(aqt, "mw", mw, raising=False)
        monkeypatch.setattr(
            "aqt.rwkv_scheduler.reschedule_rwkv_review_cards_with_progress",
            reschedule,
        )

        data = (
            decks_pb2.DeckId(did=deck_id).SerializeToString()
            if deck_id is not None
            else b""
        )
        with app.test_request_context(data=data):
            assert reschedule_rwkv_review_cards() == b""

        assert calls == [(mw, deck_id)]


def test_web_page_backend_request_counts_as_collection_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.taskman import TaskManager

    mw = SimpleNamespace(col=object())
    mw.weakref = lambda: mw  # type: ignore[attr-defined]
    mw.taskman = TaskManager(mw)  # type: ignore[attr-defined]
    monkeypatch.setattr(aqt, "mw", mw, raising=False)
    busy_during_request: list[bool] = []

    def handler() -> bytes:
        busy_during_request.append(mw.taskman.collection_busy())
        raise RuntimeError("the count must drop after a failure too")

    monkeypatch.setitem(post_handlers, "clankiTestRequest", handler)
    with app.test_request_context(method="POST"):
        _extract_collection_post_request("clankiTestRequest")()

    assert busy_during_request == [True]
    assert not mw.taskman.collection_busy()


def _card_stats_with_two_reviews() -> Any:
    response = CardStatsResponse()
    response.memory_state.stability = 30.0
    # newest first; a manual entry (no answer button) on top
    manual = response.revlog.add(time=300, button_chosen=0)
    manual.memory_state.stability = 30.0
    latest = response.revlog.add(time=200, button_chosen=3)
    latest.memory_state.stability = 30.0
    older = response.revlog.add(time=100, button_chosen=3)
    older.memory_state.stability = 12.0
    return response


def _enable_rwkv_card_info(monkeypatch: pytest.MonkeyPatch, curve_result: Any) -> None:
    monkeypatch.setattr(rwkv, "rwkv_review_enabled", lambda reviewer, card: True)
    monkeypatch.setattr(
        rwkv, "rwkv_curve_last_replayed_review_id", lambda reviewer, card: 200_000
    )
    monkeypatch.setattr(rwkv, "rwkv_card_info_curve_result", curve_result)


@pytest.mark.parametrize("has_curve", [True, False])
def test_card_info_gets_rwkv_curves_own_curve_and_s90(
    monkeypatch: pytest.MonkeyPatch, has_curve: bool
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve and
    #ui.card-info-one-algorithm"""
    curve = rwkv.RwkvCardCurve(
        elapsed_days=(0.0, 1.0), recall=(1.0, 0.8), s90=0.4, current_recall=0.93
    )
    elapsed: list[float | None] = []

    def card_info_curve(
        reviewer: object, card: object, *, elapsed_days: float | None = None
    ) -> object:
        elapsed.append(elapsed_days)
        return rwkv.RwkvCardCurveResult(curve=curve if has_curve else None)

    _enable_rwkv_card_info(monkeypatch, card_info_curve)
    monkeypatch.setattr("aqt.mediasrv.time.time", lambda: 200 + 2 * 86_400)
    response = _card_stats_with_two_reviews()

    _add_rwkv_curve(response, object(), object())

    assert response.HasField("rwkv_curve")
    if has_curve:
        assert list(response.rwkv_curve.elapsed_days) == [0.0, 1.0]
        assert list(response.rwkv_curve.recall) == pytest.approx([1.0, 0.8])
        assert response.rwkv_curve.s90 == pytest.approx(0.4)
        # the card's R: the curve two days after the latest answered review
        # (spec ui.card-info-one-algorithm)
        assert response.rwkv_curve.current_recall == pytest.approx(0.93)
        assert elapsed == [pytest.approx(2.0)]
        # the latest review shows the drawn curve's S90
        assert response.revlog[1].memory_state.stability == pytest.approx(0.4)
    else:
        assert not response.rwkv_curve.elapsed_days
        assert not response.rwkv_curve.HasField("s90")
        assert not response.rwkv_curve.HasField("current_recall")
        # no FSRS-7 value stands in for the missing curve
        assert not response.revlog[1].HasField("memory_state")
    # RWKV answered, so card info does not ask again
    assert not response.rwkv_curve.pending
    # older reviews keep no FSRS-7 memory state; the newer manual entry and
    # the card's own state stay (card info decides which rows to show)
    assert not response.revlog[2].HasField("memory_state")
    assert response.revlog[0].memory_state.stability == 30.0
    assert response.memory_state.stability == 30.0


def test_card_info_sends_rwkv_curves_of_the_earlier_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve: each earlier answered review
    with a saved curve reaches card info at its revlog time; the last
    answered review's segment is the curve RWKV holds now."""
    curve = rwkv.RwkvCardCurve(
        elapsed_days=(0.0, 1.0),
        recall=(1.0, 0.8),
        s90=0.4,
        past=(
            rwkv.RwkvPastCurve(review_id=100_123, recall=(1.0, 0.7), s90=0.3),
            rwkv.RwkvPastCurve(review_id=200_456, recall=(1.0, 0.8), s90=0.4),
        ),
    )
    _enable_rwkv_card_info(
        monkeypatch,
        lambda reviewer, card, *, elapsed_days=None: rwkv.RwkvCardCurveResult(
            curve=curve
        ),
    )
    response = _card_stats_with_two_reviews()

    _add_rwkv_curve(response, object(), object())

    past = response.rwkv_curve.past
    assert [segment.review_time for segment in past] == [100]
    assert list(past[0].recall) == pytest.approx([1.0, 0.7])
    assert past[0].s90 == pytest.approx(0.3)
    # still no FSRS-7 memory state on the older review
    assert not response.revlog[2].HasField("memory_state")


def test_card_info_marks_the_rwkv_curve_pending_until_rwkv_is_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-curve-messages"""
    _enable_rwkv_card_info(
        monkeypatch,
        lambda reviewer, card, *, elapsed_days=None: rwkv.RwkvCardCurveResult(
            curve=None, pending=True
        ),
    )
    response = _card_stats_with_two_reviews()

    _add_rwkv_curve(response, object(), object())

    assert response.HasField("rwkv_curve")
    assert response.rwkv_curve.pending
    assert not response.rwkv_curve.elapsed_days
    # still no FSRS-7 value while RWKV is not ready
    assert not response.revlog[1].HasField("memory_state")


def test_card_info_measures_rwkv_curve_r_from_the_replayed_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-one-algorithm: a preview newer than the
    last replayed review moves neither the curve's R nor the review that
    shows its S90, and keeps no FSRS-7 memory state."""
    curve = rwkv.RwkvCardCurve(
        elapsed_days=(0.0, 1.0), recall=(1.0, 0.8), s90=0.4, current_recall=0.9
    )
    elapsed: list[float | None] = []

    def card_info_curve(
        reviewer: object, card: object, *, elapsed_days: float | None = None
    ) -> object:
        elapsed.append(elapsed_days)
        return rwkv.RwkvCardCurveResult(curve=curve)

    # the review at time 200 is the replayed one
    _enable_rwkv_card_info(monkeypatch, card_info_curve)
    monkeypatch.setattr("aqt.mediasrv.time.time", lambda: 200 + 3 * 86_400)
    response = CardStatsResponse()
    # newest first: a preview one day after the replayed review
    for review_time in (200 + 86_400, 200, 100):
        entry = response.revlog.add(time=review_time, button_chosen=3)
        entry.memory_state.stability = 30.0

    _add_rwkv_curve(response, object(), object())

    # three days since the replayed review, not two since the preview
    assert elapsed == [pytest.approx(3.0)]
    assert not response.revlog[0].HasField("memory_state")
    assert response.revlog[1].memory_state.stability == pytest.approx(0.4)
    assert not response.revlog[2].HasField("memory_state")


def test_card_info_has_no_rwkv_curve_for_other_algorithms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rwkv, "rwkv_review_enabled", lambda reviewer, card: False)
    response = _card_stats_with_two_reviews()

    _add_rwkv_curve(response, object(), object())

    assert not response.HasField("rwkv_curve")
    assert response.memory_state.stability == 30.0
    assert response.revlog[2].memory_state.stability == 12.0


# Pins spec/ui.md#ui.card-info-rwkv-curve and
# spec/scheduling.md#sched.rwkv-recordings-automatic: card info is the other
# reader of the per-review recordings, so opening it asks for the pass that
# saves them. A card's own past curves cannot be worked out from the card
# alone: RWKV's state after one review depends on every review before it.
def test_card_info_starts_the_recording_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[object] = []
    monkeypatch.setattr(rwkv, "start_rwkv_recordings_pass_if_needed", asked.append)
    monkeypatch.setattr(rwkv, "rwkv_review_active", lambda reviewer, card: True)
    monkeypatch.setattr(rwkv, "has_reviewer_backend", lambda: True)
    monkeypatch.setattr(rwkv, "rwkv_card_info_rows", lambda **kwargs: [])
    monkeypatch.setattr("aqt.mediasrv._add_rwkv_curve", lambda *args: None)
    response = _card_stats_with_two_reviews()

    class _Backend:
        def card_stats_raw(self, data: bytes) -> bytes:
            return response.SerializeToString()

    mw = SimpleNamespace(
        col=SimpleNamespace(
            _backend=_Backend(), get_card=lambda card_id: SimpleNamespace(id=card_id)
        ),
        reviewer=None,
    )
    monkeypatch.setattr(aqt, "mw", mw, raising=False)

    with app.test_request_context(method="POST", data=b""):
        card_stats()

    assert asked == [mw]


class TestCheckDynamicRequestPermissions:
    """A missing Content-type header must abort(403), not raise KeyError."""

    def test_missing_content_type_header_aborts_403(self, monkeypatch) -> None:
        from werkzeug.exceptions import Forbidden

        monkeypatch.setattr(aqt, "mw", mock.Mock(), raising=False)

        with app.test_request_context(method="POST"):
            with pytest.raises(Forbidden):
                _check_dynamic_request_permissions()


class TestEditorPageCSP:
    def test_editor_csp_does_not_block_user_embeds(self) -> None:
        csp = _editor_content_security_policy(port=12345)
        directives = _csp_directives(csp)

        assert directives["script-src"] == (
            "http://127.0.0.1:12345/_anki/ http://127.0.0.1:12345/_addons/"
        )
        assert "object-src" not in directives
        assert "frame-src" not in directives
        assert "child-src" not in directives
        assert "img-src" not in directives

    @pytest.mark.parametrize(
        "csp",
        [
            _legacy_editor_content_security_policy(port=12345),
            _untrusted_sveltekit_content_security_policy(12345, "'sha256-abc='"),
        ],
    )
    def test_editor_csp_blocks_navigation_and_framing(self, csp: str) -> None:
        """Field content must not navigate the editor webview via a form, and
        the editor itself must not be framed by other pages."""
        directives = _csp_directives(csp)
        assert directives["form-action"] == "'none'"
        assert directives["frame-ancestors"] == "'none'"

    @pytest.mark.parametrize(
        "csp",
        [
            _legacy_editor_content_security_policy(port=12345),
            _untrusted_sveltekit_content_security_policy(12345, "'sha256-abc='"),
        ],
    )
    def test_editor_csp_keeps_base_url_on_local_server(self, csp: str) -> None:
        """The page's API calls use root-relative URLs, so a <base> in field
        content must not be able to point them at another origin. The legacy
        editor injects its own same-origin <base>, so 'none' is not an option."""
        directives = _csp_directives(csp)
        assert directives["base-uri"] == "http://127.0.0.1:12345"

    def test_sveltekit_editor_csp_allows_render_script_hash(self) -> None:
        csp = _untrusted_sveltekit_content_security_policy(12345, "'sha256-abc='")
        directives = _csp_directives(csp)
        assert directives["script-src"].split() == [
            "http://127.0.0.1:12345/_anki/",
            "http://127.0.0.1:12345/_app/",
            "http://127.0.0.1:12345/_addons/",
            "'sha256-abc='",
        ]


class TestTrustedPageCSP:
    """Internal pages are only shown top-level. Refusing frame ancestors keeps
    note HTML in the editor from embedding them in the API-access profile
    (GHSA-jw6j-j4mf-8jgm)."""

    SVELTEKIT_INDEX = (
        b'<html><head><meta http-equiv="content-security-policy" '
        b"content=\"script-src 'self' 'sha256-abc='\"></head></html>"
    )

    def _mock_mw(self, monkeypatch) -> mock.Mock:
        mw = mock.Mock()
        mw.mediaServer.getPort.return_value = 12345
        monkeypatch.setattr(aqt, "mw", mw, raising=False)
        return mw

    def _serve_builtin(self, monkeypatch, request: BundledFileRequest, data: bytes):
        self._mock_mw(monkeypatch)
        monkeypatch.setattr(mediasrv, "_builtin_data", lambda path: data)
        with mediasrv.app.test_request_context():
            return _handle_builtin_file_request(request)

    def _legacy_page_response(self, monkeypatch, page: LegacyPage):
        mw = self._mock_mw(monkeypatch)
        mw.mediaServer.get_page.return_value = page
        with app.test_request_context("/_anki/legacyPageData?id=1"):
            return legacy_page_data()

    def test_trusted_sveltekit_page_refuses_framing(self, monkeypatch) -> None:
        request = BundledFileRequest(
            "sveltekit/index.html", sveltekit_route="deck-options"
        )
        resp = self._serve_builtin(monkeypatch, request, self.SVELTEKIT_INDEX)
        assert _get_csp(resp) == TRUSTED_PAGE_CSP
        assert b"content-security-policy" not in resp.get_data()

    @pytest.mark.parametrize("route", ["editor", "image-occlusion"])
    def test_untrusted_sveltekit_page_refuses_framing(
        self, monkeypatch, route: str
    ) -> None:
        request = BundledFileRequest("sveltekit/index.html", sveltekit_route=route)
        resp = self._serve_builtin(monkeypatch, request, self.SVELTEKIT_INDEX)
        csp = _get_csp(resp)
        assert csp is not None
        directives = _csp_directives(csp)
        assert directives["form-action"] == "'none'"
        assert directives["frame-ancestors"] == "'none'"
        assert "'sha256-abc='" in directives["script-src"]

    def test_bundled_html_page_refuses_framing(self, monkeypatch) -> None:
        request = BundledFileRequest("pages/deckconfig.html")
        resp = self._serve_builtin(monkeypatch, request, b"<html></html>")
        assert _get_csp(resp) == TRUSTED_PAGE_CSP

    def test_bundled_asset_has_no_csp(self, monkeypatch) -> None:
        request = BundledFileRequest("js/foo.js")
        resp = self._serve_builtin(monkeypatch, request, b"console.log(1)")
        assert _get_csp(resp) is None

    @pytest.mark.parametrize(
        "path",
        [
            "js/vendor/jquery.min.js",
            "js/deckbrowser.js",
            "css/webview.css",
            "imgs/x.svg",
        ],
    )
    def test_own_scripts_styles_and_images_are_cached(self, monkeypatch, path) -> None:
        monkeypatch.setattr(mediasrv, "dev_mode", False)
        resp = self._serve_builtin(monkeypatch, BundledFileRequest(path), b"x")
        assert resp.headers["Cache-Control"] == "max-age=31536000"
        # web-watch rebuilds them under a running dev build
        monkeypatch.setattr(mediasrv, "dev_mode", True)
        resp = self._serve_builtin(monkeypatch, BundledFileRequest(path), b"x")
        assert "Cache-Control" not in resp.headers

    def test_pages_are_not_cached(self, monkeypatch) -> None:
        monkeypatch.setattr(mediasrv, "dev_mode", False)
        for request in (
            BundledFileRequest("pages/deckconfig.html"),
            BundledFileRequest("sveltekit/index.html", sveltekit_route="deck-options"),
        ):
            resp = self._serve_builtin(monkeypatch, request, self.SVELTEKIT_INDEX)
            assert "Cache-Control" not in resp.headers

    @pytest.mark.parametrize(
        "context", [PageContext.REVIEWER, PageContext.PREVIEWER, PageContext.UNKNOWN]
    )
    def test_legacy_page_refuses_framing(self, monkeypatch, context) -> None:
        resp = self._legacy_page_response(
            monkeypatch, LegacyPage("<html></html>", context)
        )
        assert _get_csp(resp) == TRUSTED_PAGE_CSP

    def test_legacy_editor_page_gets_editor_csp(self, monkeypatch) -> None:
        resp = self._legacy_page_response(
            monkeypatch, LegacyPage("<html></html>", PageContext.EDITOR)
        )
        assert _get_csp(resp) == _legacy_editor_content_security_policy(12345)


@contextmanager
def _reviewer_backend(backend: Any) -> Any:
    previous = set_reviewer_backend(backend)
    try:
        yield
    finally:
        set_reviewer_backend(previous)


def _card_stats_collection(
    response: CardStatsResponse, card: object, deck_config: Any = None
) -> Any:
    def get_card(card_id: int) -> object:
        assert card_id == 123
        return card

    def card_stats_raw(_data: bytes) -> bytes:
        return response.SerializeToString()

    col = SimpleNamespace(
        _backend=SimpleNamespace(card_stats_raw=card_stats_raw),
        get_card=get_card,
    )
    if deck_config is not None:

        def config_for_deck(deck_id: int) -> Any:
            assert deck_id == 10
            return deck_config

        col.decks = SimpleNamespace(config_dict_for_deck_id=config_for_deck)
    return col


def _card_stats_response(monkeypatch: pytest.MonkeyPatch, mw: Any) -> CardStatsResponse:
    monkeypatch.setattr(aqt, "mw", mw)
    with app.test_request_context(data=b""):
        raw_output = card_stats()
    output = CardStatsResponse()
    output.ParseFromString(raw_output)
    return output


class TestCardStats:
    @pytest.mark.parametrize(
        "deck_config",
        [
            {"id": 1, "rwkvReviewInstantOrderEnabled": True},
            {
                "id": 1,
                "other": {
                    "jschoreels.fsrs": {
                        "rwkv_review_instant_order_enabled": True,
                    },
                },
            },
        ],
    )
    def test_card_info_includes_rwkv_diagnostics_without_reviewer_cache(
        self, monkeypatch: pytest.MonkeyPatch, deck_config: dict[str, object]
    ) -> None:
        card = SimpleNamespace(id=123, did=10)
        response = CardStatsResponse(card_id=123)

        class Backend:
            def predict_review(
                self,
                *,
                reviewer: object,
                card: object,
            ) -> RwkvReviewPrediction:
                return RwkvReviewPrediction(
                    retrievability=0.61,
                    interval_overrides=RwkvIntervalOverride(
                        again=1,
                        hard=2,
                        good=4,
                        easy=8,
                    ),
                )

            def review_answered(
                self,
                *,
                reviewer: object,
                card: object,
                ease: int,
            ) -> None:
                pass

        mw = SimpleNamespace(col=_card_stats_collection(response, card, deck_config))
        reviewer = SimpleNamespace(mw=mw)
        mw.reviewer = reviewer

        with _reviewer_backend(Backend()):
            output = _card_stats_response(monkeypatch, mw)

        assert [(row.label, row.value) for row in output.extra_rows] == [
            ("RWKV computed R", "61%"),
        ]

    def test_card_info_reports_rwkv_unavailable_when_backend_missing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        card = SimpleNamespace(id=123, did=10)
        response = CardStatsResponse(card_id=123)
        response.memory_state.stability = 1.0
        col = _card_stats_collection(
            response, card, {"id": 1, "rwkvReviewInstantOrderEnabled": True}
        )

        monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
        monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
        monkeypatch.setattr(rwkv, "embedded_rwkv_model_path", lambda: None)
        with _reviewer_backend(None):
            output = _card_stats_response(monkeypatch, SimpleNamespace(col=col))

        # no model: an error instead of a wait (spec sched.rwkv-no-model-error)
        assert [(row.label, row.value) for row in output.extra_rows] == [
            ("RWKV computed R", "RWKV model not found"),
        ]

    def test_card_info_hook_can_append_rows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from aqt import gui_hooks
        from aqt.browser.card_info import CardInfoRow

        card = object()
        response = CardStatsResponse(card_id=123)
        col = _card_stats_collection(response, card)

        def add_row(rows: list[CardInfoRow], hook_card: object) -> None:
            assert hook_card is card
            rows.append(CardInfoRow(label="Dynamic DR", value="0.71"))

        gui_hooks.card_info_will_add_rows.append(add_row)
        try:
            output = _card_stats_response(monkeypatch, SimpleNamespace(col=col))
        finally:
            gui_hooks.card_info_will_add_rows.remove(add_row)

        assert len(output.extra_rows) == 1
        assert output.extra_rows[0].label == "Dynamic DR"
        assert output.extra_rows[0].value == "0.71"


# Pins spec/ui.md#ui.stats-advanced-prefetch: the prefetch is started from the
# Qt main thread. The media server runs its handlers on its own threads, and
# `TaskManager.run_in_background` off the main thread prints a bug warning and
# skips its pending on-main closures.
def test_the_stats_prefetch_starts_on_the_main_thread(monkeypatch) -> None:
    on_main: list[str] = []
    in_background: list[str] = []

    class Taskman:
        def run_on_main(self, closure):
            on_main.append("main")
            closure()

        def run_in_background(self, task, *args, **kwargs):
            in_background.append("background")

    class Mw:
        col = object()
        taskman = Taskman()

    launchers: list = []

    def fake_start(request, state, compute, launch):
        launchers.append(launch)

    monkeypatch.setattr(aqt, "mw", Mw())
    monkeypatch.setattr(stats_prefetch, "start", fake_start)
    monkeypatch.setattr(mediasrv, "_collection_state", lambda: (0, 0))

    request = GraphsRequest(search="deck:current", days=365)
    request.graphs.append(GraphsRequest.REVIEWS)
    mediasrv._prefetch_advanced_stats_graphs(request)

    assert len(launchers) == 1
    launchers[0](lambda: None)
    assert on_main == ["main"]
    assert in_background == ["background"]


# Pins spec/scheduling.md#sched.fsrs-rs-latest: the card info page can ask
# the backend for fsrs-rs's recall at the points of its FSRS-7 chart.
def test_card_info_can_ask_for_the_exact_fsrs7_recall() -> None:
    from anki._backend import RustBackend
    from anki.cards_pb2 import FsrsMemoryState
    from anki.stats_pb2 import FsrsCurveRecallRequest

    assert "fsrsCurveRecall" in post_handlers
    curve = FsrsCurveRecallRequest.Curve(
        memory_state=FsrsMemoryState(stability=10, difficulty=5),
        elapsed_days=[0, 10, 100],
    )
    curves = RustBackend().fsrs_curve_recall(params=[], curves=[curve])
    recall = list(curves[0].recall)
    assert recall[0] == pytest.approx(1.0, abs=1e-4)
    assert 1 > recall[1] > recall[2] > 0


class TestAddonRequestExtraction:
    def _mock_mw(self, monkeypatch) -> mock.Mock:
        import aqt

        mw = mock.Mock()
        mw.addonManager.getWebExports.return_value = "bar"
        mw.addonManager.addonsFolder.return_value = "addons2"
        monkeypatch.setattr(aqt, "mw", mw, raising=False)
        return mw

    def test_only_addons_prefix_matched(self, monkeypatch) -> None:
        self._mock_mw(monkeypatch)
        assert _extract_addon_request("_addons/foo/bar") == LocalFileRequest(
            root="addons2", path="foo/bar", untrusted=False
        )
        assert _extract_addon_request("_anki/foo/bar") is None

    def test_no_fallback(self, monkeypatch) -> None:
        """If the prefix matches but other conditions don't apply (e.g., no pattern matches), NotFound should be returned."""
        mw = self._mock_mw(monkeypatch)

        # Add-on manager is not set
        manager = mw.addonManager
        del mw.addonManager
        assert isinstance(_extract_addon_request("_addons/foo/bar"), NotFound)
        mw.addonManager = manager

        # No subpath
        assert isinstance(_extract_addon_request("_addons/"), NotFound)

        # Empty add-on name
        assert isinstance(_extract_addon_request("_addons//bar"), NotFound)

        # No pattern
        mw.addonManager.getWebExports.return_value = ""
        assert isinstance(_extract_addon_request("_addons/foo/bar"), NotFound)

        # No matching pattern
        mw.addonManager.getWebExports.return_value = "bar"
        assert isinstance(_extract_addon_request("_addons/foo/baz"), NotFound)


class TestAddonPathTraversal:
    """/_addons/ URLs that match no add-on must not fall through to collection
    media."""

    def _get(self, monkeypatch, media_dir: str, url: str):
        import aqt
        from aqt.mediasrv import app

        mw = mock.Mock()
        mw.addonManager.getWebExports.return_value = None
        mw.col.media.dir.return_value = media_dir
        monkeypatch.setattr(aqt, "mw", mw, raising=False)
        client = app.test_client()
        return client.get(url, base_url="http://127.0.0.1:40000")

    def test_media_file_is_served_directly(self, monkeypatch) -> None:
        """Control: the file is reachable as plain media."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as media_dir:
            _make_media_file(media_dir, "file.js")
            resp = self._get(monkeypatch, media_dir, "/file.js")
            assert resp.status_code == 200

    @pytest.mark.parametrize(
        "url",
        [
            # encoded backslash
            "/_addons/..%5cfile.js",
            # encoded slash
            "/_addons/..%2ffile.js",
            "/_addons/..%2Ffile.js",
            "/_addons/%2e%2e%2ffile.js",
            "/_addons/foo/..%2f..%2ffile.js",
        ],
    )
    def test_encoded_traversal_does_not_reach_media(
        self, monkeypatch, url: str
    ) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as media_dir:
            _make_media_file(media_dir, "file.js")
            resp = self._get(monkeypatch, media_dir, url)
            assert resp.status_code == 404


class TestOpenLink:
    """Only https links are opened."""

    def _open_link(self, monkeypatch, url: str) -> mock.Mock:
        import aqt
        from anki import generic_pb2
        from aqt import mediasrv

        mw = mock.Mock()
        mw.taskman.run_on_main.side_effect = lambda fn: fn()
        monkeypatch.setattr(aqt, "mw", mw, raising=False)
        open_link_mock = mock.Mock()
        monkeypatch.setattr(mediasrv, "openLink", open_link_mock)
        with mediasrv.app.test_request_context(
            method="POST", data=generic_pb2.String(val=url).SerializeToString()
        ):
            mediasrv.open_link()
        return open_link_mock

    def test_opens_https_link(self, monkeypatch) -> None:
        url = "https://docs.ankiweb.net/"
        self._open_link(monkeypatch, url).assert_called_once_with(url)

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/hosts",
            "http://example.com/",
            "javascript:alert(1)",
            "/_anki/legacyPageData?id=1",
            "",
        ],
    )
    def test_ignores_other_links(self, monkeypatch, url: str) -> None:
        self._open_link(monkeypatch, url).assert_not_called()
