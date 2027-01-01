# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import html
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import aqt
import aqt.addons
import aqt.advance_postpone
import aqt.operations
import aqt.rwkv_scheduler
import aqt.ui_split
import aqt.usage_stats
from anki.collection import Collection, OpChanges
from anki.decks import DeckCollapseScope, DeckId, DeckTreeNode
from aqt import AnkiQt, gui_hooks
from aqt.deckoptions import display_options_for_deck_id
from aqt.operations import QueryOp
from aqt.operations.deck import (
    add_deck_dialog,
    remove_decks,
    rename_deck,
    reparent_decks,
    set_current_deck,
    set_deck_collapsed,
)
from aqt.page_reveal import page_reveal
from aqt.qt import *
from aqt.sound import av_player
from aqt.toolbar import BottomBar
from aqt.utils import getOnlyText, openLink, shortcut, showInfo, tr
from aqt.webview import only_builtin_handlers as _only_builtin_handlers


class DeckBrowserBottomBar:
    def __init__(self, deck_browser: DeckBrowser) -> None:
        self.deck_browser = deck_browser


@dataclass
class RenderData:
    """Data from collection that is required to show the page."""

    tree: DeckTreeNode
    current_deck_id: DeckId
    studied_today: str
    sched_upgrade_required: bool
    rwkv_count_scope_ids: tuple[int, ...]


@dataclass
class DeckBrowserContent:
    """Stores sections of HTML content that the deck browser will be
    populated with.

    Attributes:
        tree {str} -- HTML of the deck tree section
        stats {str} -- HTML of the stats section
    """

    tree: str
    stats: str


@dataclass
class RenderDeckNodeContext:
    current_deck_id: DeckId
    review_limit_labels: dict[int, tuple[str, str]]
    # Whether the Learn column is shown, read once for the whole tree. Every
    # read of it asks the backend, and the backend waits for whatever else
    # holds the collection, so one read per deck row turned a busy collection
    # into a visible delay on the deck list.
    show_learn_count: bool


# the deck list's bottom-row buttons and their items of the split
DECK_LIST_BUTTONS = {
    "shared": "main.deck_list.find_decks_online",
    "get_addons": "main.deck_list.get_addons",
    "create": "main.deck_list.create_deck",
    "import": "main.deck_list.import_file",
}


def _get_addons_label() -> str:
    """The Add-ons dialog's button shares this string; its "..." says a dialog
    opens, but the deck list's buttons carry none (spec
    ui.get-decks-and-get-addons)."""
    return tr.addons_get_addons().rstrip(" .…")


def _without_still_flag(stats: str) -> str:
    """The stats section without the heatmap's "cells appear at once" flag.
    The flag only tells a calendar that is created whether to animate (it is
    left out of the first draw of a session and put into every later one), so
    a page that shows the calendar already shows the same stats."""
    from aqt.review_heatmap import HTML_STILL

    return stats.replace(HTML_STILL, "")


class DeckBrowser:
    _usage_deck_toggle: tuple[float, str] | None = None
    _usage_startup_hook_added = False
    _render_data: RenderData
    # the web view's content_serial right after the deck list drew its page
    _drawn_content_serial: int | None = None

    def __init__(self, mw: AnkiQt) -> None:
        self.mw = mw
        self.web = mw.web
        self.bottom = BottomBar(mw, mw.bottomWeb)
        self.scrollPos = QPoint(0, 0)
        self._refresh_needed = False
        self._rwkv_count_generation = 0
        self._rwkv_pending_deck_ids: set[int] = set()
        self._pending_collapse: dict[int, bool] = {}

    def show(self) -> None:
        av_player.stop_and_clear_queue()
        # the page and the bottom bar are drawn after the counts are read;
        # the toolbar and the bottom bar's height wait for them
        # (spec ui.toolbar-switch-one-frame)
        page_reveal().expect(self.web)
        page_reveal().expect(self.bottom.web)
        self.web.set_bridge_command(self._linkHandler, self)
        # redraw top bar for theme change
        self.mw.toolbar.redraw()
        # a fresh page of a screen the user has just opened: at the top
        self._refresh(keep_position=False)

    def refresh(self) -> None:
        """Draw the deck list again with the counts read again. The scroll
        position of the open page stays (spec ui.deck-list-refresh-scroll)."""
        self._refresh(keep_position=True)

    def _refresh(self, *, keep_position: bool) -> None:
        self._renderPage(keep_position=keep_position)
        self._refresh_needed = False

    def refresh_if_needed(self) -> None:
        if self._refresh_needed:
            self.refresh()

    def redraw_for_ui_mode(self) -> None:
        """Redraw after a Simple/Advanced switch without touching the due
        counts (spec ui.mode-switch). Of the deck list, the bottom bar (the
        Import button) and the deck tree's New/Learn/Due columns
        (spec ui.simple-mode-deck-counts) read the mode; both are redrawn
        from the tree already on screen, so no count is recomputed."""
        if hasattr(self, "_render_data"):
            if not self._redraw_buttons_in_place():
                self._drawButtons()
            if not self._redraw_tree_in_place():
                self._renderPage(reuse=True)
        else:
            self.refresh()

    def _redraw_buttons_in_place(self) -> bool:
        """Swap the buttons in the open bottom bar instead of drawing the bar
        again, as the deck table is swapped on a collapse. Only when the bar
        shows this deck list's buttons, no add-on listens to the hook that
        decorates a freshly drawn page, and no add-on has replaced the
        drawing of the buttons or of the bar; otherwise the caller draws."""
        web = self.bottom.web
        context = getattr(web, "_bridge_context", None)
        if not (
            isinstance(context, DeckBrowserBottomBar)
            and context.deck_browser is self
            and _only_builtin_handlers(gui_hooks.webview_will_set_content)
            and getattr(self._drawButtons, "__func__", None) is _DRAW_BUTTONS
            and getattr(self.bottom.draw, "__func__", None) is _DRAW_BOTTOM_BAR
        ):
            return False
        web.eval(
            "(() => { const buttons = document.querySelector('.deck-buttons');"
            f" if (buttons) buttons.outerHTML = {json.dumps(self._buttons_html())}; }})();"
        )
        web.adjustHeightToFit()
        return True

    def cancel_rwkv_count_refresh(self) -> None:
        self._rwkv_count_generation += 1

    def op_executed(
        self, changes: OpChanges, handler: object | None, focused: bool
    ) -> bool:
        if changes.study_queues and handler is not self:
            self._refresh_needed = True

        if focused:
            self.refresh_if_needed()

        return self._refresh_needed

    # Event handlers
    ##########################################################################

    def _linkHandler(self, url: str) -> Any:
        cmd, _, arg = url.partition(":")
        if cmd == "open":
            self.set_current_deck(DeckId(int(arg)))
        elif cmd == "opts":
            self._showOptions(arg)
        elif cmd == "shared":
            self._onShared()
        elif cmd == "get_addons":
            self._on_get_addons()
        elif cmd == "import":
            self.mw.onImport()
        elif cmd == "create":
            self._on_create()
        elif cmd == "drag":
            source, target = arg.split(",")
            self._handle_drag_and_drop(DeckId(int(source)), DeckId(int(target or 0)))
        elif cmd == "collapse":
            self._collapse(DeckId(int(arg)))
        elif cmd == "v2upgrade":
            self._confirm_upgrade()
        elif cmd == "v2upgradeinfo":
            if self.mw.col.sched_ver() == 1:
                openLink("https://faqs.ankiweb.net/the-anki-2.1-scheduler.html")
            else:
                openLink("https://faqs.ankiweb.net/the-2021-scheduler.html")
        elif cmd == "select":
            set_current_deck(
                parent=self.mw, deck_id=DeckId(int(arg))
            ).run_in_background()
        return False

    def set_current_deck(self, deck_id: DeckId) -> None:
        aqt.usage_stats.record_event("deck.open")
        self.mw._usage_deck_open_started_at = time.monotonic()
        self.cancel_rwkv_count_refresh()
        set_current_deck(parent=self.mw, deck_id=deck_id).success(
            lambda _: self.mw.progress.single_shot(0, self.mw.onOverview)
        ).run_in_background(initiator=self)

    # HTML generation
    ##########################################################################

    _body = """
<center>
<table id=decktree cellspacing=0 cellpadding=3>
%(tree)s
</table>

<br>
%(stats)s
</center>
"""

    def _renderPage(self, reuse: bool = False, keep_position: bool = False) -> None:
        """Draw the deck list. `reuse` draws it again from the data already
        read; otherwise the counts are read again in the background first.
        `keep_position` keeps the scroll position of the open page: the deck
        table is swapped in the open page where that gives the same page (the
        path a collapse uses), and the position is saved and put back around
        the draw otherwise."""
        if not reuse:
            self.cancel_rwkv_count_refresh()
            generation = self._rwkv_count_generation
            started_on_deck_list = self.mw.state == "deckBrowser"
            from aqt.review_heatmap import (
                EarlyReport,
                HeatmapView,
                draw_after_report,
                read_sums_before_draw,
                start_report_with_counts,
            )

            def get_data(col: Collection) -> RenderData:
                aqt.rwkv_scheduler.clear_deck_browser_rwkv_count_scores(self.mw)
                tree = col.sched.deck_due_tree()
                data = RenderData(
                    tree=tree,
                    current_deck_id=col.decks.get_current_id(),
                    studied_today=col.studied_today(),
                    sched_upgrade_required=not col.v3_scheduler(),
                    rwkv_count_scope_ids=(
                        aqt.rwkv_scheduler.deck_browser_rwkv_count_scope_ids(
                            self.mw,
                            tree,
                        )
                    ),
                )
                # the draw checks the heatmap's fingerprint on the main
                # thread; its card scan is done here instead
                read_sums_before_draw(HeatmapView.deckbrowser, current_deck_only=False)
                return data

            def start_rwkv_counts(output: RenderData) -> None:
                aqt.rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
                    self.mw,
                    output.rwkv_count_scope_ids,
                    should_continue=lambda: self._rwkv_count_refresh_active(generation),
                    on_update=self._update_rwkv_deck_counts,
                    on_done=lambda clear_pending: self._finish_rwkv_count_refresh(
                        generation,
                        clear_pending=clear_pending,
                    ),
                )

            def success(output: RenderData) -> None:
                if generation != self._rwkv_count_generation:
                    return
                if self._left_the_deck_list(started_on_deck_list):
                    return
                self._apply_pending_collapse(output.tree)
                self._render_data = output
                self._rwkv_pending_deck_ids = self._deck_ids_in_rwkv_scopes(
                    output.tree,
                    output.rwkv_count_scope_ids,
                )
                # one draw with the heatmap when its report is in soon
                # (spec ui.review-heatmap-fills-in)
                draw_after_report(early_report, lambda: draw(output))

            def draw(output: RenderData) -> None:
                if generation != self._rwkv_count_generation:
                    return
                # the draw can wait up to 100 ms for the heatmap report
                if self._left_the_deck_list(started_on_deck_list):
                    return
                keep = keep_position and self._page_is_drawn()
                if keep and self._redraw_tree_in_place():
                    # the counts changed in the open page; nothing moved
                    start_rwkv_counts(output)
                elif keep:

                    def draw_at_offset(offset: int | None) -> None:
                        # the page answers the scroll position a moment later
                        if self._left_the_deck_list(started_on_deck_list):
                            return
                        self.__renderPage(offset)
                        start_rwkv_counts(output)

                    self.web.evalWithCallback("window.pageYOffset", draw_at_offset)
                else:
                    self.__renderPage(None)
                    start_rwkv_counts(output)

            early_report: EarlyReport | None = None
            QueryOp(
                parent=self.mw,
                op=get_data,
                success=success,
            ).run_in_background()
            # queued behind the counts on the collection worker
            early_report = start_report_with_counts(
                HeatmapView.deckbrowser, current_deck_only=False
            )
        else:
            self.web.evalWithCallback("window.pageYOffset", self.__renderPage)

    def __renderPage(self, offset: int | None) -> None:
        data = self._render_data
        content = DeckBrowserContent(
            tree=self._renderDeckTree(data.tree),
            stats=self._renderStats(),
        )
        gui_hooks.deck_browser_will_render_content(self, content)
        self._rendered_stats = content.stats
        self.web.stdHtml(
            self._v1_upgrade_message(data.sched_upgrade_required)
            + self._body % content.__dict__,
            css=["css/deckbrowser.css"],
            js=[
                "js/vendor/jquery.min.js",
                "js/vendor/jquery-ui.min.js",
                "js/deckbrowser.js",
            ],
            context=self,
            # with the bottom bar, in one finished frame (spec ui.screen-one-frame)
            held=True,
            # a deck's overview can be drawn into this page (a deck list drawn
            # into the open page shows no sooner than a loaded one); not with
            # an add-on that decorates the page
            shares_frame=all(
                _only_builtin_handlers(hook)
                for hook in (
                    gui_hooks.deck_browser_will_render_content,
                    gui_hooks.deck_browser_did_render,
                )
            ),
        )
        if not self._usage_startup_hook_added and aqt.usage_stats.startup_pending():
            self._usage_startup_hook_added = True
            page_reveal().at_show(aqt.usage_stats.finish_startup)
        page_reveal().at_show(
            lambda: aqt.usage_stats.finish_transition_timings(self.mw)
        )
        page_reveal().at_show(self._finish_deck_toggle_timing)
        self._drawn_content_serial = self.web.content_serial
        self._drawButtons()
        if offset is not None:
            self._scrollToOffset(offset)
        gui_hooks.deck_browser_did_render(self)

    def _left_the_deck_list(self, started_on_deck_list: bool) -> bool:
        """The main window left the deck list while its counts were read (for
        example Study during the refresh at the end of the RWKV start-up
        restore). Drawing it now would cover the review screen, which then
        stays blank (spec ui.deck-list-refresh-after-leaving); the next showing
        of the deck list reads the counts again. A refresh asked for while
        another screen was open (an add-on can do that) still draws, as
        before."""
        if not started_on_deck_list or self.mw.state == "deckBrowser":
            return False
        self._refresh_needed = True
        return True

    def _rwkv_count_refresh_active(self, generation: int) -> bool:
        return (
            generation == self._rwkv_count_generation and self.mw.state == "deckBrowser"
        )

    def _deck_ids_in_rwkv_scopes(
        self,
        tree: DeckTreeNode,
        scope_ids: tuple[int, ...] | list[int],
    ) -> set[int]:
        target_scopes = set(scope_ids)
        deck_ids: set[int] = set()

        def collect(node: DeckTreeNode, in_scope: bool = False) -> None:
            in_scope = in_scope or node.deck_id in target_scopes
            if in_scope:
                deck_ids.add(node.deck_id)
            for child in node.children:
                collect(child, in_scope)

        for child in tree.children:
            collect(child)
        return deck_ids

    def _update_rwkv_deck_counts(
        self,
        scope_id: int,
        tree: DeckTreeNode | None,
    ) -> None:
        completed_deck_ids = self._deck_ids_in_rwkv_scopes(
            self._render_data.tree,
            [scope_id],
        )
        self._rwkv_pending_deck_ids.difference_update(completed_deck_ids)
        if tree is not None:
            self._render_data.tree = tree
        self._render_rwkv_deck_counts()

    def _finish_rwkv_count_refresh(
        self,
        generation: int,
        *,
        clear_pending: bool,
    ) -> None:
        if not self._rwkv_count_refresh_active(generation):
            return
        if clear_pending:
            self._rwkv_pending_deck_ids.clear()
        self._render_rwkv_deck_counts()

    def _review_limit_labels(self, tree: DeckTreeNode) -> dict[int, tuple[str, str]]:
        labels: dict[int, tuple[str, str]] = {}

        def collect(node: DeckTreeNode) -> int:
            total = node.review_uncapped + sum(
                collect(child) for child in node.children
            )
            if (
                node.deck_id not in self._rwkv_pending_deck_ids
                and total > node.review_count
            ):
                labels[node.deck_id] = (
                    f" (/{total})",
                    tr.decks_review_limit_tooltip(total=total, count=node.review_count),
                )
            else:
                labels[node.deck_id] = ("", "")
            return total

        for child in tree.children:
            collect(child)
        return labels

    def _render_rwkv_deck_counts(self) -> None:
        rows: list[tuple[int, int, int, int | None]] = []
        advanced = aqt.ui_split.shown(self.mw, "main.learn_count")

        def collect(node: DeckTreeNode) -> None:
            rows.append(
                (
                    node.deck_id,
                    node.new_count,
                    node.learn_count,
                    (
                        None
                        if node.deck_id in self._rwkv_pending_deck_ids
                        # Simple mode folds Learn into Due for display only
                        # (spec ui.simple-mode-deck-counts); the "learn"
                        # element this also sends does not exist in Simple
                        # mode's DOM, so updating it is a no-op.
                        else node.review_count
                        if advanced
                        else node.review_count + node.learn_count
                    ),
                )
            )
            for child in node.children:
                collect(child)

        for child in self._render_data.tree.children:
            collect(child)

        self.web.eval(
            """
            (() => {
                const rows = %s;
                const limitLabels = %s;
                const kinds = ["new", "learn", "review"];
                for (const [deckId, ...counts] of rows) {
                    kinds.forEach((kind, index) => {
                        const element = document.getElementById(
                            `deck-${deckId}-${kind}-count`
                        );
                        if (!element) return;
                        const count = counts[index];
                        element.textContent = count === null ? "…" : count;
                        element.className = count === null || count
                            ? `${kind}-count`
                            : "zero-count";
                    });
                    const limit = document.getElementById(`deck-${deckId}-review-limit`);
                    if (limit) {
                        const [text, title] = limitLabels[deckId];
                        limit.textContent = text;
                        limit.title = title;
                    }
                }
            })();
            """
            % (
                json.dumps(rows),
                json.dumps(self._review_limit_labels(self._render_data.tree)),
            )
        )

    def _page_is_drawn(self) -> bool:
        """True when the deck list is the page on screen (or the page that is
        loading), so that its scroll position can be read and put back and its
        table swapped. An add-on may call refresh() from another screen, whose
        page has no deck list to keep in place. The state alone is not enough:
        the main window sets it before it draws, so after a quick switch from
        a deck's overview to the deck list the page can still be the overview
        (`replaceDeckTree` is not defined there, and the deck list would never
        be drawn)."""
        return (
            getattr(self, "_rendered_stats", None) is not None
            and getattr(self.mw, "state", None) == "deckBrowser"
            and self._drawn_content_serial is not None
            and self._drawn_content_serial == self.web.content_serial
        )

    def _apply_pending_collapse(self, tree: DeckTreeNode) -> None:
        """Put a collapse or an expand that the user just made into data that
        was read again. A refresh that was already reading the counts when the
        click came would otherwise draw the deck open again, and the page would
        move under the scroll position that is put back. An entry goes away
        once the data that is read has it."""
        if not self._pending_collapse:
            return
        remaining: dict[int, bool] = {}

        def walk(node: DeckTreeNode) -> None:
            wanted = self._pending_collapse.get(node.deck_id)
            if wanted is not None and node.collapsed != wanted:
                node.collapsed = wanted
                remaining[node.deck_id] = wanted
            for child in node.children:
                walk(child)

        for child in tree.children:
            walk(child)
        self._pending_collapse = remaining

    def _scrollToOffset(self, offset: int) -> None:
        self.web.eval("window.scrollTo(0, %d, 'instant');" % offset)

    def _renderStats(self) -> str:
        return '<div id="studiedToday"><span>{}</span></div>'.format(
            self._render_data.studied_today
        )

    def _renderDeckTree(self, top: DeckTreeNode) -> str:
        # Simple mode has no Learn column: Learn is folded into Due (spec
        # ui.simple-mode-deck-counts).
        show_learn_count = aqt.ui_split.shown(self.mw, "main.learn_count")
        count_header_args: list[str] = [tr.actions_new()]
        if show_learn_count:
            count_header_args.append(tr.decks_learn_header())
        count_header_args.append(tr.decks_review_header())
        count_headers = "<th class=count>{}</th>" * len(count_header_args)
        buf = (
            "<tr><th colspan=5 align=start>{}</th>"
            + count_headers
            + "<th class=optscol></th></tr>"
        ).format(tr.decks_deck(), *count_header_args)
        buf += self._topLevelDragRow()

        ctx = RenderDeckNodeContext(
            current_deck_id=self._render_data.current_deck_id,
            review_limit_labels=self._review_limit_labels(top),
            show_learn_count=show_learn_count,
        )

        for child in top.children:
            buf += self._render_deck_node(child, ctx)

        return buf

    def _render_deck_node(self, node: DeckTreeNode, ctx: RenderDeckNodeContext) -> str:
        prefix = "+" if node.collapsed else "−"

        def indent() -> str:
            return "&nbsp;" * 6 * (node.level - 1)

        klass = "deck current" if node.deck_id == ctx.current_deck_id else "deck"

        buf = (
            "<tr class='%s' id='%d' onclick='if(event.shiftKey) return pycmd(\"select:%d\")'>"
            % (
                klass,
                node.deck_id,
                node.deck_id,
            )
        )
        # deck link
        if node.children:
            collapse = (
                "<a class=collapse href=# onclick='return pycmd(\"collapse:%d\")'>%s</a>"
                % (node.deck_id, prefix)
            )
        else:
            collapse = "<span class=collapse></span>"
        extraclass = "filtered" if node.filtered else ""
        buf += """

        <td class=decktd colspan=5>%s%s<a class="deck %s"
        href=# onclick="return pycmd('open:%d')">%s</a></td>""" % (
            indent(),
            collapse,
            extraclass,
            node.deck_id,
            html.escape(node.name),
        )

        # due counts
        def nonzeroColour(cnt: int, klass: str, count_id: str) -> str:
            if not cnt:
                klass = "zero-count"
            return f'<span id="{count_id}" class="{klass}">{cnt}</span>'

        advanced = ctx.show_learn_count
        # Simple mode shows one Due count that already includes Learn
        # (spec ui.simple-mode-deck-counts); the stored counts themselves are
        # untouched, only what is displayed is summed.
        due_count = (
            node.review_count if advanced else node.review_count + node.learn_count
        )
        if node.deck_id in self._rwkv_pending_deck_ids:
            review = (
                f'<span id="deck-{node.deck_id}-review-count" '
                'class="review-count">…</span>'
            )
        else:
            review = nonzeroColour(
                due_count,
                "review-count",
                f"deck-{node.deck_id}-review-count",
            )
        limit_text, limit_title = ctx.review_limit_labels[node.deck_id]
        review += (
            f'<span id="deck-{node.deck_id}-review-limit" class="review-limit" '
            f'title="{html.escape(limit_title, quote=True)}">{html.escape(limit_text)}</span>'
        )
        new_cell = nonzeroColour(
            node.new_count,
            "new-count",
            f"deck-{node.deck_id}-new-count",
        )

        if advanced:
            learn = nonzeroColour(
                node.learn_count,
                "learn-count",
                f"deck-{node.deck_id}-learn-count",
            )
            buf += ("<td align=end>%s</td>" * 3) % (new_cell, learn, review)
        else:
            buf += ("<td align=end>%s</td>" * 2) % (new_cell, review)
        # options
        buf += (
            "<td align=center class=opts><a onclick='return pycmd(\"opts:%d\");'>"
            "<img src='/_anki/imgs/gears.svg' class=gears></a></td></tr>" % node.deck_id
        )
        # children
        if not node.collapsed:
            for child in node.children:
                buf += self._render_deck_node(child, ctx)
        return buf

    def _topLevelDragRow(self) -> str:
        return "<tr class='top-level-drag-row'><td colspan='6'>&nbsp;</td></tr>"

    # Options
    ##########################################################################

    def _showOptions(self, did: str) -> None:
        m = QMenu(self.mw)
        # the split decides which entries show (spec ui.split-configurable)
        shows = aqt.ui_split.visibility(self.mw)

        def add(label: str, handler: Callable[[DeckId], None]) -> None:
            action = m.addAction(label)
            assert action is not None
            qconnect(action.triggered, lambda _checked, d=did: handler(DeckId(int(d))))

        if shows("main.deck_menu.rename"):
            add(tr.actions_rename(), self._rename)
        if shows("main.deck_menu.options"):
            add(tr.actions_options(), self._options)
        aqt.advance_postpone.add_deck_menu_actions(m, self.mw, int(did))
        self._add_rwkv_menu(m, did)
        if shows("main.deck_menu.export"):
            add(tr.actions_export(), self._export)
        if shows("main.deck_menu.delete"):
            add(tr.actions_delete(), self._delete)
        gui_hooks.deck_browser_will_show_options_menu(m, int(did))
        m.popup(QCursor.pos())

    def _add_rwkv_menu(self, m: QMenu, did: str) -> None:
        """The RWKV submenu of the deck menu; Advanced mode only by default
        (spec ui.mode-switch, ui.split-configurable)."""
        if not aqt.ui_split.shown(self.mw, "main.deck_menu.rwkv"):
            return
        rwkv_menu = m.addMenu(tr.decks_rwkv())
        assert rwkv_menu is not None
        a = rwkv_menu.addAction(tr.decks_reschedule_with_rwkv_curve())
        assert a is not None
        qconnect(
            a.triggered,
            lambda b, did=did: self._reschedule_with_rwkv_curve(DeckId(int(did))),
        )
        a = rwkv_menu.addAction(tr.decks_rwkv_reschedule_all_decks())
        assert a is not None
        qconnect(a.triggered, self._reschedule_all_decks_with_rwkv_curve)

    def _export(self, did: DeckId) -> None:
        self.mw.onExport(did=did)

    def _rename(self, did: DeckId) -> None:
        def prompt(name: str) -> None:
            new_name = getOnlyText(
                tr.decks_new_deck_name(), default=name, title=tr.actions_rename()
            )
            if not new_name or new_name == name:
                return
            rename_deck(
                parent=self.mw, deck_id=did, new_name=new_name
            ).run_in_background()

        QueryOp(
            parent=self.mw, op=lambda col: col.decks.name(did), success=prompt
        ).run_in_background()

    def _options(self, did: DeckId) -> None:
        display_options_for_deck_id(did)

    def _reschedule_with_rwkv_curve(self, did: DeckId) -> None:
        aqt.rwkv_scheduler.reschedule_rwkv_review_cards_with_progress(
            self.mw,
            deck_id=did,
        )

    def _reschedule_all_decks_with_rwkv_curve(self) -> None:
        aqt.rwkv_scheduler.reschedule_rwkv_review_cards_with_progress(self.mw)

    def _collapse(self, did: DeckId) -> None:
        node = self.mw.col.decks.find_deck_in_tree(self._render_data.tree, did)
        if node:
            node.collapsed = not node.collapsed
            action = "deck.collapse" if node.collapsed else "deck.expand"
            pending = (time.monotonic(), action)
            self._usage_deck_toggle = pending
            aqt.usage_stats.record_event(action)
            self._pending_collapse[int(did)] = node.collapsed
            set_deck_collapsed(
                parent=self.mw,
                deck_id=did,
                collapsed=node.collapsed,
                scope=DeckCollapseScope.REVIEWER,
            ).run_in_background(initiator=self)
            if not self._redraw_tree_in_place(pending):
                self._renderPage(reuse=True)

    def _redraw_tree_in_place(
        self, usage_toggle: tuple[float, str] | None = None
    ) -> bool:
        """Swap the deck table in the open page instead of reloading the page
        and the bottom bar. The content hook still runs, add-ons included;
        the swap happens only when the result can be the same page: the
        stats section is unchanged, the new table has no script (scripts do
        not run when inserted this way), and no add-on listens to the hooks
        that decorate a freshly loaded page. Otherwise the caller reloads."""
        if getattr(self, "_rendered_stats", None) is None:
            return False
        # the page must be the deck list's own: another page has no
        # replaceDeckTree, and the swap would leave that page on screen
        if (
            self._drawn_content_serial is None
            or self._drawn_content_serial != self.web.content_serial
        ):
            return False
        if not all(
            _only_builtin_handlers(hook)
            for hook in (
                gui_hooks.deck_browser_did_render,
                gui_hooks.webview_will_set_content,
            )
        ):
            return False
        content = DeckBrowserContent(
            tree=self._renderDeckTree(self._render_data.tree),
            stats=self._renderStats(),
        )
        gui_hooks.deck_browser_will_render_content(self, content)
        if (
            _without_still_flag(content.stats)
            != _without_still_flag(self._rendered_stats)
            or "<script" in content.tree.lower()
        ):
            return False
        self.web.evalWithCallback(
            f"replaceDeckTree({json.dumps(content.tree)});",
            lambda _result, toggle=usage_toggle: self._finish_deck_toggle_timing(
                toggle
            ),
        )
        return True

    def _finish_deck_toggle_timing(
        self, pending: tuple[float, str] | None = None
    ) -> None:
        if pending is None:
            pending = self._usage_deck_toggle
        if pending is None:
            return
        if self._usage_deck_toggle is pending:
            self._usage_deck_toggle = None
        started, action = pending
        aqt.usage_stats.record_elapsed(action, started)

    def _handle_drag_and_drop(self, source: DeckId, target: DeckId) -> None:
        reparent_decks(
            parent=self.mw, deck_ids=[source], new_parent=target
        ).run_in_background()

    def _delete(self, did: DeckId) -> None:
        deck = self.mw.col.decks.find_deck_in_tree(self._render_data.tree, did)
        assert deck is not None
        deck_name = deck.name
        remove_decks(
            parent=self.mw, deck_ids=[did], deck_name=deck_name
        ).run_in_background()

    # Top buttons
    ######################################################################

    # Mode-only buttons sit at the ends so that the shared buttons keep the
    # same positions when Simple and Advanced switch.
    drawLinks = [
        ["", "get_addons", _get_addons_label()],
        ["", "shared", tr.decks_get_shared()],
        ["", "create", tr.decks_create_deck()],
        ["Ctrl+Shift+I", "import", tr.decks_import_file()],
    ]

    def _drawButtons(self) -> None:
        self.bottom.draw(
            buf=self._buttons_html(),
            link_handler=self._linkHandler,
            web_context=DeckBrowserBottomBar(self),
        )

    def _buttons_html(self) -> str:
        buf = ""
        # By default Simple mode keeps Find Decks Online and Create Deck
        # (spec ui.mode-switch); Import stays in the File menu, and Get
        # Add-ons is Advanced-only, the same split as the Tools menu's own
        # Add-ons entry (spec ui.get-decks-and-get-addons). The split
        # decides (spec ui.split-configurable).
        shows = aqt.ui_split.visibility(self.mw)
        # a button an add-on added is not ours to hide
        drawLinks = [
            list(b)
            for b in self.drawLinks
            if b[1] not in DECK_LIST_BUTTONS or shows(DECK_LIST_BUTTONS[b[1]])
        ]
        for b in drawLinks:
            if b[0]:
                b[0] = tr.actions_shortcut_key(val=shortcut(b[0]))
            buf += """
<button class='deck-button' title='%s' onclick='pycmd(\"%s\");'>%s</button>""" % tuple(
                b
            )
        # one grid so that every button takes the width of the widest label
        return f'<span class="deck-buttons">{buf}</span>'

    def _onShared(self) -> None:
        openLink(f"{aqt.appShared}decks")

    def _on_get_addons(self) -> None:
        """Advanced-mode-only button (spec ui.get-decks-and-get-addons): the
        same Install add-on dialog Tools > Add-ons > Get Add-ons opens."""
        obj = aqt.addons.GetAddons(self.mw, self.mw.addonManager)
        if obj.ids:
            aqt.addons.download_addons(
                self.mw,
                self.mw.addonManager,
                obj.ids,
                lambda log: aqt.addons.show_log_to_user(self.mw, log) if log else None,
                force_enable=True,
            )

    def _on_create(self) -> None:
        if op := add_deck_dialog(
            parent=self.mw, default_text=self.mw.col.decks.current()["name"]
        ):
            op.run_in_background()

    ######################################################################

    def _v1_upgrade_message(self, required: bool) -> str:
        if not required:
            return ""

        update_required = tr.scheduling_update_required().replace("V2", "v3")

        return f"""
<center>
<div class=callout>
    <div>
      {update_required}
    </div>
    <div>
      <button onclick='pycmd("v2upgrade")'>
        {tr.scheduling_update_button()}
      </button>
      <button onclick='pycmd("v2upgradeinfo")'>
        {tr.scheduling_update_more_info_button()}
      </button>
    </div>
</div>
</center>
"""

    def _confirm_upgrade(self) -> None:
        if self.mw.col.sched_ver() == 1:
            self.mw.col.mod_schema(check=True)
            self.mw.col.upgrade_to_v2_scheduler()
        self.mw.col.set_v3_scheduler(True)

        showInfo(tr.scheduling_update_done())
        self.refresh()


# as defined here, to tell whether an add-on has replaced them
_DRAW_BUTTONS = DeckBrowser._drawButtons
_DRAW_BOTTOM_BAR = BottomBar.draw
