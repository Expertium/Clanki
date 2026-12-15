# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""The review heatmap on the deck list, the deck overview and the legacy
stats screen.

Ported into Clanki from Glutanimate's "Review Heatmap" add-on
(https://github.com/glutanimate/review-heatmap, GNU AGPLv3), settings
included; they live in Preferences > Review Heatmap (spec
ui.review-heatmap). The calendar itself is drawn by the add-on's JS bundle
(cal-heatmap on d3), vendored under qt/aqt/data/web/js/vendor/.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
from enum import Enum
from typing import TYPE_CHECKING, Any, Callable, Sequence

from anki.collection import Config
from anki.decks import DeckId
from anki.utils import ids2str, is_mac, is_win
from aqt import gui_hooks

if TYPE_CHECKING:
    from anki.collection import Collection
    from aqt.deckbrowser import DeckBrowser, DeckBrowserContent
    from aqt.main import AnkiQt
    from aqt.overview import Overview, OverviewContent

# the forecast never goes more than 5 years ahead, a leap day included
# (Andrew, 2026-09-15; spec ui.review-heatmap)
MAX_FORECAST_DAYS = 5 * 365 + 1
DEFAULT_ROLLOVER = 4

logger = logging.getLogger(__name__)

WEB_BASE = "/_anki"
PLATFORM = "mac" if is_mac else ("win" if is_win else "lin")

# the collection config key holding the settings
CONFIG_KEY = "reviewHeatmap"
# where the add-on kept its settings: collection config and profile
ADDON_CONFIG_KEY = "heatmap"
# the add-on's folders (AnkiWeb ids of its versions, and a source install)
ADDON_DIRS = ("1771074083", "1722241614", "723520343", "review_heatmap")
# pm.meta flag: the "add-on disabled" notice was shown
ADDON_NOTICE_SHOWN_KEY = "reviewHeatmapAddonNoticeShown"

COLOR_SCHEMES: dict[str, str] = {
    "lime": "Lime",
    "olive": "Olive",
    "ice": "Ice",
    "magenta": "Magenta",
    "flame": "Flame",
}

CALENDAR_MODES: dict[str, dict[str, Any]] = {
    "year": {
        "label": "Yearly overview",
        "domain": "year",
        "subdomain": "day",
        "range": 1,
        "domLabForm": "%Y",
    },
    "months": {
        "label": "Continuous timeline",
        "domain": "month",
        "subdomain": "day",
        "range": 9,
        "domLabForm": "%b '%y",
    },
}


class HeatmapView(Enum):
    deckbrowser = "deckbrowser"
    overview = "overview"
    stats = "stats"


def _valid_setting_value(default: object, value: object) -> bool:
    """Whether a stored setting has the type and range of its default."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return isinstance(value, str)


# Settings
######################################################################


@dataclass(frozen=True)
class HeatmapSettings:
    """Everything the add-on's options dialog offered (spec ui.review-heatmap).

    Whether the heatmap is drawn at all is the separate collection flag
    `reviewHeatmapEnabled`.
    """

    colors: str = "magenta"
    mode: str = "year"
    # history shown on the deck list and overview: days back, 0 = no limit
    history_limit_days: int = 0
    # ignore reviews before this day (unix seconds), 0 = none
    ignore_before: int = 0
    # forecast shown on the deck list and overview: days ahead, 0 = no limit
    forecast_limit_days: int = 0
    exclude_deleted_cards: bool = False
    exclude_manual_reschedules: bool = True
    # decks (with their subdecks) left out of the deck-list heatmap
    excluded_decks: tuple[int, ...] = field(default_factory=tuple)
    show_on_deck_list: bool = True
    show_on_overview: bool = True
    show_on_stats: bool = True
    # show the four figures even where the calendar is hidden
    streak_stats_always: bool = True

    def to_config(self) -> dict[str, Any]:
        data = asdict(self)
        data["excluded_decks"] = list(self.excluded_decks)
        return data

    @classmethod
    def from_config(cls, data: object) -> HeatmapSettings:
        """Settings from stored JSON; anything missing or invalid is the default."""

        if not isinstance(data, Mapping):
            return cls()
        default = cls()
        values: dict[str, Any] = {}
        for name, default_value in asdict(default).items():
            value = data.get(name, default_value)
            if name == "excluded_decks":
                if isinstance(value, (list, tuple)):
                    values[name] = tuple(
                        int(did)
                        for did in value
                        if isinstance(did, int) and not isinstance(did, bool)
                    )
                continue
            if _valid_setting_value(default_value, value):
                values[name] = value
        settings = replace(default, **values)
        if settings.colors not in COLOR_SCHEMES:
            settings = replace(settings, colors=default.colors)
        if settings.mode not in CALENDAR_MODES:
            settings = replace(settings, mode=default.mode)
        return settings

    def shows(self, view: HeatmapView) -> bool:
        return {
            HeatmapView.deckbrowser: self.show_on_deck_list,
            HeatmapView.overview: self.show_on_overview,
            HeatmapView.stats: self.show_on_stats,
        }[view]


def settings_from_addon(synced: object, profile: object) -> HeatmapSettings:
    """The add-on's stored settings in Clanki's terms.

    A colour scheme left at the add-on's own default (lime) is not carried
    over, so such a user gets Clanki's default (magenta).
    """

    synced = synced if isinstance(synced, Mapping) else {}
    profile = profile if isinstance(profile, Mapping) else {}
    display = profile.get("display")
    display = display if isinstance(display, Mapping) else {}
    data: dict[str, Any] = {
        "mode": synced.get("mode"),
        "history_limit_days": synced.get("limhist"),
        "ignore_before": synced.get("limdate"),
        "forecast_limit_days": synced.get("limfcst"),
        "exclude_deleted_cards": synced.get("limcdel"),
        "exclude_manual_reschedules": synced.get("limresched"),
        "excluded_decks": synced.get("limdecks"),
        "show_on_deck_list": display.get("deckbrowser"),
        "show_on_overview": display.get("overview"),
        "show_on_stats": display.get("stats"),
        "streak_stats_always": profile.get("statsvis"),
    }
    if synced.get("colors") != "lime":
        data["colors"] = synced.get("colors")
    return HeatmapSettings.from_config(
        {key: value for key, value in data.items() if value is not None}
    )


def load_settings(col: Collection, profile: object = None) -> HeatmapSettings:
    """The stored settings; until Clanki's are saved once, the add-on's."""

    stored = col.get_config(CONFIG_KEY, None)
    if stored is not None:
        return HeatmapSettings.from_config(stored)
    addon_synced = col.get_config(ADDON_CONFIG_KEY, None)
    addon_profile = (
        profile.get(ADDON_CONFIG_KEY) if isinstance(profile, Mapping) else None
    )
    if addon_synced is None and addon_profile is None:
        return HeatmapSettings()
    return settings_from_addon(addon_synced, addon_profile)


def save_settings(col: Collection, settings: HeatmapSettings) -> None:
    col.set_config(CONFIG_KEY, settings.to_config())


# Activity report
######################################################################


@dataclass(frozen=True)
class HeatmapStats:
    streak_max: int
    streak_cur: int
    pct_days_active: int
    activity_daily_avg: int


@dataclass(frozen=True)
class ActivityReport:
    activity: dict[int, int]
    """day start (seconds) -> reviews done (positive) or cards due (negative)"""
    start: int | None
    """first day with history, in ms (cal-heatmap wants ms)"""
    stop: int | None
    """last forecast day, in ms"""
    today: int
    """today's day start, in ms"""
    offset: int
    """the 'next day starts at' hour"""
    stats: HeatmapStats


def compute_activity(
    history: Sequence[Sequence[int]],
    forecast: Sequence[Sequence[int]],
    today: int,
    offset: int,
) -> ActivityReport:
    """Streaks, averages and the merged day->count map.

    `history` and `forecast` are (day start in seconds, count) rows sorted
    by day; forecast counts are negative so the calendar can colour the
    future differently. `history` must not be empty.
    """
    first_day = history[0][0]
    last_day = forecast[-1][0] if forecast else 0

    streak_max = 0
    streak_cur = 0
    streak_last = 0
    current = 0
    total = 0
    idx = 0

    for idx, (timestamp, count) in enumerate(history):
        current += 1
        next_timestamp = history[idx + 1][0] if idx + 1 < len(history) else None
        if next_timestamp is None:
            streak_last = current
        if timestamp + 86400 != next_timestamp:  # a gap of more than a day
            streak_max = max(streak_max, current)
            current = 0
        total += count

    days_learned = idx + 1

    # the current streak counts only while the last active day is today or
    # yesterday
    if history[-1][0] in (today, today - 86400):
        streak_cur = streak_last

    avg_cur = int(round(total / max(days_learned, 1)))

    # share of days with activity since the first recorded review
    days_total = (today - first_day) / 86400 + 1
    if days_total <= 1:
        pdays = 100
    else:
        pdays = int(round((days_learned / days_total) * 100))

    activity: dict[int, int] = {int(day): int(n) for day, n in forecast}
    activity.update({int(day): int(n) for day, n in history})  # history wins for today

    return ActivityReport(
        activity=activity,
        start=first_day * 1000 if first_day else None,
        stop=last_day * 1000 if last_day else None,
        today=today * 1000,
        offset=offset,
        stats=HeatmapStats(
            streak_max=streak_max,
            streak_cur=streak_cur,
            pct_days_active=pdays,
            activity_daily_avg=avg_cur,
        ),
    )


@dataclass
class _Contents:
    """The card and review sums of an input fingerprint, with the database
    connection and the card and review write stamp they were read at: (db,
    writes, sums), one tuple so that a draw on another thread sees all three
    or none."""

    last: tuple[Any, tuple[Any, ...], tuple[Any, ...]] | None = None


@dataclass
class _OlderReviews:
    """Reviews per day of the reviews before `cutoff` (a review-log id), and
    what they were counted from."""

    key: tuple[Any, ...]
    cutoff: int
    days: dict[int, int]


@dataclass
class _OlderReviewsByDeck:
    """Reviews per day of the reviews before `cutoff`, per deck of the
    reviewed card when they were counted, so that the reviews of any set of
    decks are a sum; `cards` holds each deck's number and sum of ids of the
    cards made before the cut-off, then."""

    key: tuple[Any, ...]
    cutoff: int
    cards: dict[int, tuple[int, float]]
    days: dict[int, dict[int, int]]


# where ReviewHeatmap's older-reviews cache keeps the per-deck counts
_BY_DECK = "by deck"

# The two older-review counts that cost a pass over the whole review log, the
# per-deck counts and the whole collection's, are kept beside the collection
# for the next session (spec ui.review-heatmap-kept-counts). They are used only
# when their key still matches, exactly as within a session.
_KEPT_SUFFIX = ".heatmap-cache.json"
_KEPT_VERSION = 1
# The reviews after a kept count's cut-off are counted on every draw, so a
# kept count older than this is made again instead.
_KEPT_MAX_AGE_MS = 7 * 86400 * 1000
_KEPT_SCOPES = {"by deck": _BY_DECK, "all": None}


def _kept_path(collection_path: str) -> str:
    return os.path.splitext(collection_path)[0] + _KEPT_SUFFIX


def _tuples(value: Any) -> Any:
    """A key read back from JSON, with its lists made tuples again."""
    if isinstance(value, list):
        return tuple(_tuples(item) for item in value)
    return value


def _kept_to_json(entry: Any) -> dict[str, Any]:
    kept: dict[str, Any] = {"key": entry.key, "cutoff": entry.cutoff}
    if isinstance(entry, _OlderReviewsByDeck):
        kept["cards"] = {str(did): list(sums) for did, sums in entry.cards.items()}
        kept["days"] = {
            str(did): {str(day): n for day, n in days.items()}
            for did, days in entry.days.items()
        }
    else:
        kept["days"] = {str(day): n for day, n in entry.days.items()}
    return kept


def _kept_from_json(kept: dict[str, Any], by_deck: bool) -> Any:
    key, cutoff = _tuples(kept["key"]), int(kept["cutoff"])
    if by_deck:
        return _OlderReviewsByDeck(
            key,
            cutoff,
            {int(did): (sums[0], sums[1]) for did, sums in kept["cards"].items()},
            {
                int(did): {int(day): n for day, n in days.items()}
                for did, days in kept["days"].items()
            },
        )
    return _OlderReviews(key, cutoff, {int(day): n for day, n in kept["days"].items()})


def read_kept_counts(collection_path: str) -> dict[Any, Any]:
    """The kept older-review counts of a collection, by the scope they are
    kept under in ReviewHeatmap's cache; none if the file is missing,
    unreadable, of another version, or too old."""
    try:
        with open(_kept_path(collection_path), encoding="utf-8") as file:
            data = json.load(file)
        if data.get("version") != _KEPT_VERSION:
            return {}
        oldest = int(time.time() * 1000) - _KEPT_MAX_AGE_MS
        counts: dict[Any, Any] = {}
        for name, scope in _KEPT_SCOPES.items():
            if (kept := data["counts"].get(name)) is not None:
                entry = _kept_from_json(kept, scope == _BY_DECK)
                if entry.cutoff >= oldest:
                    counts[scope] = entry
        return counts
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        logger.debug("the kept heatmap counts were not read", exc_info=True)
        return {}


def write_kept_counts(collection_path: str, older_reviews: Mapping[Any, Any]) -> None:
    """Keep the counts that cost a pass over the whole review log."""
    counts = {
        name: _kept_to_json(older_reviews[scope])
        for name, scope in _KEPT_SCOPES.items()
        if scope in older_reviews
    }
    path = _kept_path(collection_path)
    try:
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump({"version": _KEPT_VERSION, "counts": counts}, file)
        os.replace(temporary, path)
    except OSError:
        logger.debug("the heatmap counts were not kept", exc_info=True)


# the reviews of existing cards, with their card
_REVIEWED_CARDS = "revlog JOIN cards ON cards.id = revlog.cid"


class ActivityReporter:
    """Reads review history and the due forecast from the collection."""

    # days counted per review-log query (see _review_days_by_day_ranges)
    _CHUNK_DAYS = 64

    def __init__(
        self,
        col: Collection,
        settings: HeatmapSettings,
        older_reviews: dict[Any, Any] | None = None,
        contents: _Contents | None = None,
    ) -> None:
        self._col = col
        self._settings = settings
        # per set of decks counted; kept between reporters by ReviewHeatmap
        self._older_reviews = {} if older_reviews is None else older_reviews
        # the last card and review sums; kept between reporters too
        self._contents = _Contents() if contents is None else contents

    def get_report(
        self,
        current_deck_only: bool,
        history_days: int | None = None,
        forecast_days: int | None = None,
    ) -> ActivityReport | None:
        """`history_days` / `forecast_days` override the settings' limits
        (the stats screen passes its period); None means use the settings."""

        today = self._today()
        history_start = (
            self._days_from_today(today, -history_days)
            if history_days is not None
            else self._settings_history_start(today)
        )
        if forecast_days is None:
            forecast_days = self._settings.forecast_limit_days or MAX_FORECAST_DAYS
        forecast_stop = self._days_from_today(
            today, min(forecast_days, MAX_FORECAST_DAYS)
        )
        history = self._cards_done(current_deck_only, history_start)
        if not history:
            return None
        forecast = self._cards_due(
            start=today, stop=forecast_stop, current_deck_only=current_deck_only
        )
        return compute_activity(history, forecast, today, self._offset())

    def input_fingerprint(self, current_deck_only: bool) -> tuple[Any, ...]:
        """Everything a report reads, cheaply: equal fingerprints give equal
        reports. The collection's modified time is not used, because
        collapsing a deck or a config write changes it without changing the
        report. The report reads each card's deck, due day and queue: a
        change of any of them changes one of the sums below, unless changes
        cancel out exactly within one second (the resolution of a card's
        modified time). Reviews are only added or removed, never edited:
        that changes the review count, and a removal followed by a new
        review also changes the newest id (both read from indexes; a sum
        over the review log would take ~90 ms on a large collection)."""
        dids = self._deck_ids(current_deck_only)
        return (
            self._today(),
            self._offset(),
            self._col.sched.today,
            None if dids is None else tuple(dids),
            *self._card_and_review_sums(),
        )

    def _card_and_review_sums(self) -> tuple[Any, ...]:
        """The card sums (a scan of every card, ~20-60 ms on 160k cards) and
        review sums of the fingerprint. They are read again only after a
        write to the cards or the review log: the backend counts the rows of
        those two tables that its connection inserts, updates or deletes
        (card_and_review_changes()), and the collection file is opened by
        one connection only, in exclusive locking mode. A write anywhere
        else (selecting a deck writes the config; the passes write the
        retrievability cache) leaves the count alone. A DELETE without a
        WHERE clause empties a table without being counted; it changes a
        table's largest id, which is read with the count. Reopening the
        collection gives a new connection, with its own count, and a new
        col.db."""
        db = self._col.db
        # read before the sums: a write in between makes the next call
        # read them again, never the reverse
        writes = tuple(
            db.first(
                "SELECT card_and_review_changes(), "
                "(SELECT max(id) FROM cards), (SELECT max(id) FROM revlog)"
            )
        )
        last = self._contents.last
        if last is not None and last[0] is db and last[1] == writes:
            return last[2]
        cards = db.first(
            "SELECT count(), total(mod), total(did), total(due), total(queue) FROM cards"
        )
        # two queries: together SQLite reads every row (~60 ms on 1.3M
        # reviews); apart, both are answered from the b-tree (<1 ms)
        reviews = (
            db.scalar("SELECT count() FROM revlog"),
            db.scalar("SELECT max(id) FROM revlog"),
        )
        sums = (tuple(cards), reviews)
        self._contents.last = (db, writes, sums)
        return sums

    def _offset(self) -> int:
        """The 'next day starts at' hour."""
        return int(self._col.get_config("rollover", DEFAULT_ROLLOVER))

    def _today(self) -> int:
        """Unix timestamp (seconds) of today's day start, 00:00 UTC."""
        return int(
            self._col.db.scalar(
                "SELECT CAST(STRFTIME('%s', 'now', ?, 'localtime', 'start of day') AS int)",
                f"-{self._offset()} hours",
            )
        )

    def _day_start(self, timestamp: int) -> int:
        """Start of the local day holding `timestamp`, as the day keys are."""
        return int(
            self._col.db.scalar(
                "SELECT CAST(STRFTIME('%s', ?, 'unixepoch', 'localtime', 'start of day') AS int)",
                timestamp,
            )
        )

    @staticmethod
    def _days_from_today(today: int, days: int) -> int:
        return today + 86400 * days

    def _settings_history_start(self, today: int) -> int | None:
        limits = []
        if self._settings.history_limit_days:
            limits.append(
                self._days_from_today(today, -self._settings.history_limit_days)
            )
        if self._settings.ignore_before:
            limits.append(self._day_start(self._settings.ignore_before))
        return max(limits) if limits else None

    def _deck_ids(self, current_deck_only: bool) -> list[int] | None:
        """The decks counted, or None for all of them."""

        decks = self._col.decks
        if current_deck_only:
            return list(decks.deck_and_child_ids(decks.get_current_id()))
        if not self._settings.excluded_decks:
            return None
        excluded: set[int] = set()
        for did in self._settings.excluded_decks:
            if decks.name_if_exists(DeckId(did)) is not None:
                excluded.update(map(int, decks.deck_and_child_ids(DeckId(did))))
        return [
            int(deck.id)
            for deck in decks.all_names_and_ids()
            if deck.id not in excluded
        ]

    def _cards_done(
        self, current_deck_only: bool, start: int | None
    ) -> list[Sequence[int]]:
        """Reviews per day, grouped in local time with the rollover applied,
        from the day `start` on.

        A review's day depends on that review alone, so the reviews before a
        cut-off are counted once and kept (grouping 1.3M reviews takes about
        2 s), and only the newer ones are counted on each call."""
        dids = self._deck_ids(current_deck_only)
        older = self._older_review_days(dids)
        days = dict(older.days)
        for day, count in self._review_days(dids, f"id >= {older.cutoff}").items():
            days[day] = days.get(day, 0) + count
        return [
            (day, days[day]) for day in sorted(days) if start is None or day >= start
        ]

    def _cards_by_deck(
        self, cutoff: int, dids: list[int] | None = None
    ) -> dict[int, tuple[int, float]]:
        condition = "id < ?" if dids is None else f"id < ? AND did IN {ids2str(dids)}"
        rows = self._col.db.all(
            f"SELECT did, count(), total(id) FROM cards WHERE {condition} GROUP BY did",
            cutoff,
        )
        return {did: (count, total) for did, count, total in rows}

    def _review_days(self, dids: list[int] | None, condition: str) -> dict[int, int]:
        """Reviews per day of the reviews that meet `condition`, a condition
        on the review-log id alone."""
        where = [condition]
        if self._settings.exclude_manual_reschedules:
            where.append("ease >= 1")
        # EXISTS looks up each review's card; IN would first collect the ids
        # of every card, which costs more than the few newer reviews
        card = "SELECT 1 FROM cards WHERE cards.id = revlog.cid"
        if dids is not None:
            where.append(f"EXISTS ({card} AND did IN {ids2str(dids)})")
        elif self._settings.exclude_deleted_cards:
            where.append(f"EXISTS ({card})")
        counts = self._grouped_review_days(condition, " AND ".join(where))
        return {day: count for (day, _), count in counts.items()}

    def _review_days_by_deck(self, cutoff: int) -> dict[int, dict[int, int]]:
        """Reviews per deck (the reviewed card's) and day, of the reviews
        before `cutoff`. Reviews of deleted cards are left out."""
        condition = f"revlog.id < {cutoff}"
        where = [condition]
        if self._settings.exclude_manual_reschedules:
            where.append("revlog.ease >= 1")
        by_deck: dict[int, dict[int, int]] = {}
        counts = self._grouped_review_days(condition, " AND ".join(where), True)
        for (day, did), count in counts.items():
            by_deck.setdefault(did, {})[day] = count
        return by_deck

    def _grouped_review_days(
        self, condition: str, where: str, by_deck: bool = False
    ) -> dict[tuple[int, int], int]:
        """Reviews per (day, deck of the reviewed card) of the reviews that
        meet `where`, or per (day, 0) when not by deck."""
        counts = self._review_days_by_day_ranges(condition, where, by_deck)
        if counts is None:
            counts = self._review_days_one_by_one(where, by_deck)
        return counts

    def _review_days_one_by_one(
        self, where: str, by_deck: bool = False
    ) -> dict[tuple[int, int], int]:
        """Reviews per day (and deck), each review's local day computed on
        its own."""
        offset_secs = self._offset() * 3600
        rows = self._col.db.all(
            f"""
SELECT CAST(STRFTIME('%s', revlog.id / 1000 - {offset_secs}, 'unixepoch',
                     'localtime', 'start of day') AS int) AS day,
       {"cards.did" if by_deck else 0} AS deck, COUNT()
FROM {_REVIEWED_CARDS if by_deck else "revlog"} WHERE {where}
GROUP BY day, deck"""
        )
        return {(day, deck): count for day, deck, count in rows}

    def _review_days_by_day_ranges(
        self, condition: str, where: str, by_deck: bool = False
    ) -> dict[tuple[int, int], int] | None:
        """The counts of _review_days_one_by_one, from one review-log id
        range per day: converting every review's time to local time is what
        makes that slow (about 0.5 s per million reviews); here only the
        ends of each day are converted.

        A day's range runs from the UTC time of its local midnight (the
        rollover hour applied) to the next day's. The range's reviews all
        fall on that day when both ends of the range convert to that day
        and the UTC offset is the same at both ends, so that local time runs
        on evenly in between (one clock change within a day shows as
        different offsets). Every range is checked; the reviews of a range
        that fails (a daylight saving change, a skipped day) are counted one
        by one. None when the ranges cannot be used at all: they are out of
        order or miss a review, too many fail, or reviews are dated before
        1970 or span more than 50,000 days."""
        db = self._col.db
        low, high = db.first(
            f"SELECT (SELECT min(id) FROM revlog WHERE {condition}),"
            f" (SELECT max(id) FROM revlog WHERE {condition})"
        )
        if low is None:
            return {}
        offset_secs = self._offset() * 3600
        # a review's time as the one-by-one grouping sees it
        first, last = low // 1000 - offset_secs, high // 1000 - offset_secs
        # (a review dated far in the future would give millions of days)
        if low < 0 or last - first > 50_000 * 86400:
            return None
        day = (
            "CAST(STRFTIME('%s', {}, 'unixepoch', 'localtime', 'start of day') AS int)"
        )
        first_day, last_day = db.first(
            f"SELECT {day.format('?')}, {day.format('?')}", first, last
        )
        utc_offset = "(STRFTIME('%s', {0}, 'unixepoch', 'localtime') - ({0}))"
        ids = (
            f"revlog.id >= (lo + {offset_secs}) * 1000"
            f" AND revlog.id < (hi + {offset_secs}) * 1000"
        )
        if by_deck:
            # per deck, as a JSON object {deck: count}
            count_sql = f"""(SELECT json_group_object(did, n) FROM (
    SELECT cards.did AS did, COUNT() AS n FROM {_REVIEWED_CARDS}
    WHERE {ids} AND {where} GROUP BY cards.did))"""
        else:
            count_sql = f"(SELECT COUNT() FROM revlog WHERE {ids} AND {where})"
        # The outer SELECT is needed: the backend treats a statement that
        # does not start with SELECT as a write, and a write drops the undo
        # step and the study queues (spec ui.review-heatmap-read-only).
        query = f"""
SELECT * FROM (WITH RECURSIVE
  days(d, last) AS (
    SELECT ?, ?
    UNION ALL SELECT d + 86400, last FROM days WHERE d <= last),
  starts(d, lo) AS (
    SELECT d, CAST(STRFTIME('%s', d, 'unixepoch', 'utc') AS int) FROM days),
  ranges(d, lo, hi) AS (
    SELECT d, lo, LEAD(lo) OVER (ORDER BY d) FROM starts),
  checked(d, lo, hi, ok) AS (
    SELECT d, lo, hi,
      {day.format("lo")} = d AND {day.format("hi - 1")} = d
        AND {utc_offset.format("lo")} = {utc_offset.format("hi - 1")}
    FROM ranges WHERE hi IS NOT NULL)
SELECT d, lo, hi, ok, CASE WHEN ok THEN {count_sql} END
FROM checked)"""
        # A few weeks of days per query: a query holds the collection, and
        # the UI thread waits for it. In one piece, 656k reviews held it
        # for 441 ms at start-up. A day's row depends on that day only, so
        # the slices give the rows of the single query.
        rows: list[Any] = []
        step = self._CHUNK_DAYS * 86400
        for start in range(first_day, last_day + 1, step):
            rows += db.all(query, start, min(start + step - 86400, last_day))
        rows.sort(key=lambda row: row[0])
        if not (
            rows
            and all(lo < hi for _, lo, hi, _, _ in rows)
            and all(rows[i][2] == rows[i + 1][1] for i in range(len(rows) - 1))
            and rows[0][1] <= first
            and rows[-1][2] > last
        ):
            return None
        counts: dict[tuple[int, int], int] = {}
        for d, _, _, ok, value in rows:
            if not ok or not value:
                continue
            if by_deck:
                for did, n in json.loads(value).items():
                    counts[(d, int(did))] = n
            else:
                counts[(d, 0)] = value
        failed = [
            f"(revlog.id >= {(lo + offset_secs) * 1000}"
            f" AND revlog.id < {(hi + offset_secs) * 1000})"
            for _, lo, hi, ok, _ in rows
            if not ok
        ]
        if len(failed) > 100:
            return None
        if failed:
            rest = self._review_days_one_by_one(
                f"({' OR '.join(failed)}) AND {where}", by_deck
            )
            for key, count in rest.items():
                counts[key] = counts.get(key, 0) + count
        return counts

    def _older_review_days(self, dids: list[int] | None) -> _OlderReviews:
        scope = None if dids is None else tuple(dids)
        older = self._older_reviews.get(scope)
        if older is not None and older.key == self._older_key(dids, older.cutoff):
            return older
        if dids is not None and (older := self._older_review_days_of_decks(dids)):
            self._older_reviews[scope] = older
            return older
        cutoff = int(time.time() * 1000)
        # the key is read before the reviews: a review added in between
        # makes the next call count again, never the reverse
        key = self._older_key(dids, cutoff)
        days = self._review_days(dids, f"id < {cutoff}")
        older = self._older_reviews[scope] = _OlderReviews(key, cutoff, days)
        return older

    def _older_review_days_of_decks(self, dids: list[int]) -> _OlderReviews | None:
        """The older reviews of a set of decks, as the sum of the per-deck
        counts, which are made once for all decks: the first heatmap of each
        further deck then needs no pass over the review log. When a deck's
        cards made before the cut-off changed since (their number or the sum
        of their ids: a card moved or deleted), the per-deck counts are made
        again, once; None if they still do not fit."""
        by_deck, fresh = self._older_reviews_by_deck()
        older = self._older_review_days_from(by_deck, dids)
        if older is None and not fresh:
            by_deck, _ = self._older_reviews_by_deck(again=True)
            older = self._older_review_days_from(by_deck, dids)
        return older

    def _older_review_days_from(
        self, by_deck: _OlderReviewsByDeck, dids: list[int]
    ) -> _OlderReviews | None:
        # read before the check: a change in between fails the next check
        key = self._older_key(dids, by_deck.cutoff)
        cards_now = self._cards_by_deck(by_deck.cutoff, dids)
        cards_then = {did: by_deck.cards[did] for did in dids if did in by_deck.cards}
        if key[:-1] != by_deck.key or cards_now != cards_then:
            return None
        days: dict[int, int] = {}
        for did in set(dids):
            for day, count in by_deck.days.get(did, {}).items():
                days[day] = days.get(day, 0) + count
        return _OlderReviews(key, by_deck.cutoff, days)

    def _older_reviews_by_deck(
        self, again: bool = False
    ) -> tuple[_OlderReviewsByDeck, bool]:
        """The per-deck counts, and whether they were made just now."""
        by_deck = self._older_reviews.get(_BY_DECK)
        if (
            not again
            and isinstance(by_deck, _OlderReviewsByDeck)
            and by_deck.key == self._older_review_log_key(by_deck.cutoff)
        ):
            return by_deck, False
        cutoff = int(time.time() * 1000)
        # the key and the cards are read before the reviews: a change in
        # between makes the next call count again, never the reverse
        key = self._older_review_log_key(cutoff)
        cards = self._cards_by_deck(cutoff)
        days = self._review_days_by_deck(cutoff)
        by_deck = _OlderReviewsByDeck(key, cutoff, cards, days)
        self._older_reviews[_BY_DECK] = by_deck
        return by_deck, True

    def _older_key(self, dids: list[int] | None, cutoff: int) -> tuple[Any, ...]:
        """What the counts of the reviews before `cutoff` read. Reviews are
        only added or removed, never edited, so the number of reviews before
        the cut-off and the newest of them show a change (both from the
        review log's index). Of the cards, only those created before the
        cut-off can have such reviews: a change in which of them exist, or in
        which of them are in the decks counted, changes their number or the
        sum of their ids. The local time zone and the rollover hour decide
        the days."""
        db = self._col.db
        log_key = self._older_review_log_key(cutoff)
        cards: Any = None
        if dids is not None:
            cards = db.first(
                f"SELECT count(), total(id) FROM cards WHERE id < ? AND did IN {ids2str(dids)}",
                cutoff,
            )
        elif self._settings.exclude_deleted_cards:
            cards = db.first(
                "SELECT count(), total(id) FROM cards WHERE id < ?", cutoff
            )
        return (*log_key, None if cards is None else tuple(cards))

    def _older_review_log_key(self, cutoff: int) -> tuple[Any, ...]:
        """_older_key without the cards."""
        db = self._col.db
        reviews = (
            db.scalar("SELECT count() FROM revlog")
            - db.scalar("SELECT count() FROM revlog WHERE id >= ?", cutoff),
            db.scalar("SELECT max(id) FROM revlog WHERE id < ?", cutoff),
        )
        return (
            self._col.path,
            self._offset(),
            db.scalar(
                "SELECT STRFTIME('%s', 'now', 'localtime') - STRFTIME('%s', 'now')"
            ),
            self._settings.exclude_manual_reschedules,
            self._settings.exclude_deleted_cards,
            reviews,
        )

    def _cards_due(
        self, start: int, stop: int, current_deck_only: bool
    ) -> list[Sequence[int]]:
        """Cards due per day from today on, as negative counts.

        A card's day is the start of today plus (due - today) days. The range
        of days is also given as a range of `due`, a day wider on both sides
        (the division rounds toward zero), so that SQLite reads only those
        cards through the scheduler's index instead of computing the day of
        every card; the exact day range still decides."""
        where = ["queue IN (2,3)"]
        dids = self._deck_ids(current_deck_only)
        if dids is not None:
            where.append(f"did IN {ids2str(dids)}")
        today = self._col.sched.today
        rows = self._col.db.all(
            f"""
WITH base AS (
  SELECT STRFTIME('%s', 'now', ?, 'localtime', 'start of day') AS start_of_today
)
SELECT start_of_today + (due - ?) * 86400 AS day, -COUNT()
FROM cards, base
WHERE {" AND ".join(where)}
AND due >= ? + (? - start_of_today) / 86400 - 1
AND due <= ? + (? - start_of_today) / 86400 + 1
AND day >= ? AND day < ?
GROUP BY due ORDER BY due""",
            f"-{self._offset()} hours",
            today,
            today,
            start,
            today,
            stop,
            start,
            stop,
        )
        return [(int(day), int(count)) for day, count in rows]


# Rendering
######################################################################

CSS_COLORS = (
    "rh-col0",
    "rh-col11",
    "rh-col12",
    "rh-col13",
    "rh-col14",
    "rh-col15",
    "rh-col16",
    "rh-col17",
    "rh-col18",
    "rh-col19",
    "rh-col20",
)

STREAK_LEVELS = list(
    zip((0, 14, 30, 90, 180, 365), [CSS_COLORS[i] for i in (0, 2, 4, 6, 9, 10)])
)
PERCENTAGE_LEVELS = list(zip((0, 25, 50, 60, 70, 80, 85, 90, 95, 99), CSS_COLORS))
DYNAMIC_LEGEND_FACTORS = (0.125, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 4.0)

HTML_MAIN = f"""
<script type="text/javascript" src="{WEB_BASE}/js/vendor/d3.min.js"></script>
<script type="text/javascript" src="{WEB_BASE}/js/vendor/anki-review-heatmap.js"></script>
<script>
var rhPlatform = "{PLATFORM}";
var rhNewFinderAPI = true;
</script>
<div class="rh-container {{classes}}">
{{content}}
</div>
"""

# The add-on's styles size the settings button differently from the three
# navigation buttons; all four get one width. The settings button shows the
# deck list's own gear (`imgs/gears.svg`), which is drawn in black; the invert
# turns it into the same grey as the three navigation icons, in both themes.
# The gear itself is drawn larger than the three arrows: it carries more
# detail, so at their size it reads as a smudge (spec ui.review-heatmap).
HEATMAP_BUTTON_CSS = """
<style>
.heatmap .heatmap-controls .hm-btn {
    box-sizing: border-box;
    width: 28px;
    padding: 2px 0;
    text-align: center;
}
.heatmap .heatmap-controls .hm-btn > img {
    height: 10px;
    width: 10px;
    object-fit: contain;
}
.heatmap .heatmap-controls .opts-btn > img {
    height: 14px;
    width: 14px;
    filter: invert(62%);
}
</style>
"""

HTML_HEATMAP = f"""
<div class="heatmap">
    <div class="heatmap-controls">
        <div class="alignleft">
            <span>&nbsp;</span>
        </div>
        <div class="aligncenter">
            <div title="Go back\n(Shift-click for first year)" onclick="reviewHeatmap.onHmNavigate(event, this, 'prev');" class="hm-btn">
                <img height="10px" src="{WEB_BASE}/imgs/heatmap-left.svg" />
            </div>
            <div title="Today\n(Shift-click to switch the calendar mode)" onclick="reviewHeatmap.onHmHome(event, this);" class="hm-btn">
                <img height="10px" src="{WEB_BASE}/imgs/heatmap-circle.svg" />
            </div>
            <div title="Go forward\n(Shift-click for last year)" onclick="reviewHeatmap.onHmNavigate(event, this, 'next');" class="hm-btn">
                <img height="10px" src="{WEB_BASE}/imgs/heatmap-right.svg" />
            </div>
        </div>
        <div class="alignright">
            <div class="hm-btn opts-btn" title="Settings\n(Shift-click to switch the colours)" onclick="reviewHeatmap.onHmOpts(event, this);">
                <img src="{WEB_BASE}/imgs/gears.svg" />
            </div>
        </div>
        <div style="clear: both;">&nbsp;</div>
    </div>
    <div id="cal-heatmap"></div>
</div>
<script type="text/javascript">
    if (window.rhStill) {{{{
        // shown before in this session: the cells appear at once
        var rhInit = CalHeatMap.prototype.init;
        CalHeatMap.prototype.init = function (settings) {{{{
            settings.animationDuration = 0;
            return rhInit.call(this, settings);
        }}}};
    }}}}
    // for this calendar only: a later one drawn into the same page
    // (aqt.webview, into_open_page) says again whether it animates
    window.rhStill = false;
    window.reviewHeatmap = new ReviewHeatmap({{options}});
    reviewHeatmap.create({{data}});
</script>
"""

# Put before a heatmap's HTML: its cells appear at once instead of taking the
# calendar's 500 ms animation (spec ui.review-heatmap-fills-in)
HTML_STILL = "<script>window.rhStill = true;</script>"

HTML_STREAK = """
<div class="streak">
    <span class="streak-info">Daily average:</span>
    <span title="Average reviews on active days"
        class="sstats {class_activity_daily_avg}">{text_activity_daily_avg}</span>
    <span class="streak-info">Days learned:</span>
    <span title="Percentage of days with review activity over entire review history"
        class="sstats {class_pct_days_active}">{text_pct_days_active}%</span>
    <span class="streak-info">Longest streak:</span>
    <span title="Longest continuous streak of review activity. All types of repetitions included."
        class="sstats {class_streak_max}">{text_streak_max}</span>
    <span class="streak-info">Current streak:</span>
    <span title="Current card review activity streak. All types of repetitions included."
        class="sstats {class_streak_cur}">{text_streak_cur}</span>
</div>
"""

HTML_NODATA = """
No review activity to show yet
(<span class="linkspan" onclick='pycmd("revhm_opts");'>settings</span>).
"""


def _dynamic_legend(average: int) -> list[float]:
    avg = max(20, average)
    return [factor * avg for factor in DYNAMIC_LEGEND_FACTORS]


def _heatmap_legend(legend: list[float]) -> list[float]:
    # negative mirror for future (due) days, so the calendar can colour the
    # forecast differently without changes to cal-heatmap
    return [-i for i in legend[::-1]] + [0.0] + legend


def _level_class(value: int, levels: Sequence[tuple[float, str]]) -> str:
    css_class = CSS_COLORS[0]
    for threshold, css_class in levels:
        if value <= threshold:
            break
    return css_class


def _pluralize(count: int, term: str) -> str:
    return f"{count} {term}{'s' if abs(count) != 1 else ''}"


def render_stats(stats: HeatmapStats) -> str:
    dynamic_levels = list(zip(_dynamic_legend(stats.activity_daily_avg), CSS_COLORS))
    return HTML_STREAK.format(
        class_activity_daily_avg=_level_class(stats.activity_daily_avg, dynamic_levels),
        text_activity_daily_avg=_pluralize(stats.activity_daily_avg, "card"),
        class_pct_days_active=_level_class(stats.pct_days_active, PERCENTAGE_LEVELS),
        text_pct_days_active=str(stats.pct_days_active),
        class_streak_max=_level_class(stats.streak_max, STREAK_LEVELS),
        text_streak_max=_pluralize(stats.streak_max, "day"),
        class_streak_cur=_level_class(stats.streak_cur, STREAK_LEVELS),
        text_streak_cur=_pluralize(stats.streak_cur, "day"),
    )


def render_heatmap(
    report: ActivityReport, current_deck_only: bool, settings: HeatmapSettings
) -> str:
    mode = CALENDAR_MODES[settings.mode]
    options = {
        "domain": mode["domain"],
        "subdomain": mode["subdomain"],
        "range": mode["range"],
        "domLabForm": mode["domLabForm"],
        "start": report.start,
        "stop": report.stop,
        "today": report.today,
        "offset": report.offset,
        "legend": _heatmap_legend(_dynamic_legend(report.stats.activity_daily_avg)),
        "whole": not current_deck_only,
    }
    return HEATMAP_BUTTON_CSS + HTML_HEATMAP.format(
        options=json.dumps(options), data=json.dumps(report.activity)
    )


def render_report(
    report: ActivityReport | None,
    view: HeatmapView,
    current_deck_only: bool,
    settings: HeatmapSettings = HeatmapSettings(),
) -> str:
    classes = [
        f"rh-platform-{PLATFORM}",
        f"rh-theme-{settings.colors}",
        f"rh-mode-{settings.mode}",
        f"rh-view-{view.value}",
    ]
    if report is None:
        return HTML_MAIN.format(content=HTML_NODATA, classes=" ".join(classes))
    content = ""
    if settings.shows(view):
        content += render_heatmap(report, current_deck_only, settings)
    else:
        classes.append("rh-disable-heatmap")
    content += render_stats(report.stats)
    return HTML_MAIN.format(content=content, classes=" ".join(classes))


# Integration
######################################################################


@dataclass(frozen=True)
class _RenderCache:
    html: str
    key: tuple[Any, ...]


# How long a screen whose counts are ready waits for its heatmap's report, to
# draw once with it (spec ui.review-heatmap-fills-in). The report starts with
# the counts and runs right after them on the one collection worker; on a copy
# of Andrew's collection (159k cards, 1.3M reviews) the deck list's report
# took 40 ms (p90 44, max 48). A second draw costs about 96 ms more than the
# first there, so a wait longer than that would finish later than drawing
# twice.
EARLY_REPORT_WAIT_MS = 100


@dataclass
class EarlyReport:
    """A place's report, started together with its screen's counts."""

    col: Any
    state: Any
    finished: bool = False
    # draws waiting for the report
    waiting: list[Callable[[], None]] = field(default_factory=list)
    # a draw went ahead without it: draw again when it arrives
    drawn_without: bool = False


class ReviewHeatmap:
    """Draws the heatmap into the deck list, the overview and the legacy
    stats screen, and handles the calendar's clicks."""

    def __init__(self, mw: AnkiQt) -> None:
        self.mw = mw
        # one entry per place drawn (deck list, overview, stats period), so
        # going between the deck list and a deck draws neither again
        self._cache: dict[tuple[Any, ...], _RenderCache] = {}
        self._older_reviews: dict[Any, Any] = {}
        # the collection whose kept counts _older_reviews was loaded with
        self._kept_for: str | None = None
        self._contents = _Contents()
        # the places whose heatmap a background step is computing right now
        self._filling: set[tuple[HeatmapView, bool]] = set()
        # of those, the ones started together with their screen's counts
        self._early: dict[tuple[HeatmapView, bool], EarlyReport] = {}
        # the collection whose deck list or overview has shown a calendar
        self._shown_for: str | None = None

    def enabled(self) -> bool:
        col = self.mw.col
        if col is None:
            return False
        return col.get_config_bool(Config.Bool.REVIEW_HEATMAP_ENABLED)

    def settings(self) -> HeatmapSettings:
        col = self.mw.col
        if col is None:
            return HeatmapSettings()
        pm = getattr(self.mw, "pm", None)
        return load_settings(col, getattr(pm, "profile", None))

    def _visible_settings(self, view: HeatmapView) -> HeatmapSettings | None:
        """The settings if the heatmap is drawn for `view`, or None."""
        if not self.enabled():
            return None
        settings = self.settings()
        if not settings.shows(view) and not settings.streak_stats_always:
            return None
        return settings

    def render(
        self,
        view: HeatmapView,
        current_deck_only: bool,
        history_days: int | None = None,
        forecast_days: int | None = None,
    ) -> str:
        col = self.mw.col
        settings = self._visible_settings(view) if col is not None else None
        if col is None or settings is None:
            return ""
        reporter = self._reporter(col, settings)
        place = (view, current_deck_only, history_days, forecast_days)
        key = (settings, reporter.input_fingerprint(current_deck_only))
        cached = self._cache.get(place)
        if cached is not None and cached.key == key:
            return cached.html
        kept = self._kept_counts()
        report = reporter.get_report(current_deck_only, history_days, forecast_days)
        if self._kept_counts() != kept:
            write_kept_counts(col.path, self._older_reviews)
        html = render_report(report, view, current_deck_only, settings)
        self._cache[place] = _RenderCache(html, key)
        return html

    def cached_html(self, view: HeatmapView, current_deck_only: bool) -> str | None:
        """The place's HTML without computing a report: the empty string
        where nothing is drawn, the cached HTML where it is still current,
        and None where the report has to be computed first."""
        col = self.mw.col
        settings = self._visible_settings(view) if col is not None else None
        if col is None or settings is None:
            return ""
        place = (view, current_deck_only, None, None)
        cached = self._cache.get(place)
        if cached is None:
            # no fingerprint is read here: it costs a scan of the cards, and
            # there is nothing for it to validate
            return None
        reporter = self._reporter(col, settings)
        key = (settings, reporter.input_fingerprint(current_deck_only))
        return cached.html if cached.key == key else None

    def read_fingerprint_sums(self, view: HeatmapView, current_deck_only: bool) -> None:
        """For a screen's background step, before the screen draws: read the
        card and review sums that cached_html() is about to check on the main
        thread, so that the draw finds them kept instead of scanning every
        card there (after a review, ~20 ms on 160k cards). Only where
        cached_html() reads a fingerprint at all: the place is drawn and has a
        cached heatmap. Nothing is computed that the draw would not read, and
        a failure here leaves the read to the draw, as before."""
        col = self.mw.col
        if col is None:
            return
        try:
            place = (view, current_deck_only, None, None)
            settings = self._visible_settings(view)
            if settings is None or place not in self._cache:
                return
            ActivityReporter(
                col, settings, None, self._contents
            )._card_and_review_sums()
        except Exception:
            logger.debug("the heatmap sums were not read ahead", exc_info=True)

    def _reporter(self, col: Collection, settings: HeatmapSettings) -> ActivityReporter:
        if self._kept_for != col.path:
            # another collection's counts can never match: they go
            self._older_reviews.clear()
            self._older_reviews.update(read_kept_counts(col.path))
            self._kept_for = col.path
        return ActivityReporter(col, settings, self._older_reviews, self._contents)

    def _kept_counts(self) -> list[int]:
        """Which counts are in the cache now, to see whether a report made
        new ones."""
        return [id(self._older_reviews.get(scope)) for scope in _KEPT_SCOPES.values()]

    def render_when_ready(self, view: HeatmapView, current_deck_only: bool) -> str:
        """The place's HTML if it is ready, and otherwise nothing now and a
        background step that computes it and draws the screen again (spec
        ui.review-heatmap-fills-in). That second draw asks again: a deck
        opened while the first report was being computed gets its own."""
        html = self.cached_html(view, current_deck_only)
        if html is not None:
            return html
        self._schedule_fill_in(view, current_deck_only)
        return ""

    def _compute_report(self, view: HeatmapView, current_deck_only: bool) -> bool:
        try:
            self.render(view, current_deck_only)
        except Exception:
            logger.debug("the heatmap report failed", exc_info=True)
            return False
        return True

    def _schedule_fill_in(self, view: HeatmapView, current_deck_only: bool) -> None:
        from aqt.operations import QueryOp

        place = (view, current_deck_only)
        early = self._live_early_report(place)
        if early is not None:
            # the report started with the counts is still running: it draws
            # the screen again when it arrives
            early.drawn_without = True
            return
        if place in self._filling:
            return
        self._filling.add(place)
        state = getattr(self.mw, "state", None)

        def compute(_col: Collection) -> bool:
            return self._compute_report(view, current_deck_only)

        def drawn(computed: bool) -> None:
            self._filling.discard(place)
            # a report that failed leaves the screen as it is: drawing it
            # again would ask for the same report for ever
            if not computed:
                return
            if getattr(self.mw, "state", None) == state:
                self.redraw_in_place()

        try:
            QueryOp(parent=self.mw, op=compute, success=drawn).run_in_background()
        except Exception:
            self._filling.discard(place)
            raise

    def _live_early_report(self, place: tuple[HeatmapView, bool]) -> EarlyReport | None:
        early = self._early.get(place)
        if early is not None and early.col is not self.mw.col:
            # started for a collection since closed: it will never finish
            del self._early[place]
            self._filling.discard(place)
            return None
        return early

    def start_early_report(
        self, view: HeatmapView, current_deck_only: bool
    ) -> EarlyReport | None:
        """For a screen about to read its counts: start its heatmap's report
        now, so that it is computed right after the counts on the collection
        worker, and the screen can draw once with it
        (draw_after_early_report()). Only where this session has drawn the
        place's heatmap before: the first report of a session can take a
        second or more (spec ui.review-heatmap-fills-in), and the screen then
        draws at once and fills in, as always. The report is the one render()
        makes; a report that is cached and current costs a fingerprint check
        only. None where no report is started."""
        from aqt.operations import QueryOp

        col = self.mw.col
        place = (view, current_deck_only)
        if col is None or (view, current_deck_only, None, None) not in self._cache:
            return None
        early = self._live_early_report(place)
        if early is not None:
            return early
        if place in self._filling:
            return None
        early = EarlyReport(col, getattr(self.mw, "state", None))

        def compute(_col: Collection) -> bool:
            return self._compute_report(view, current_deck_only)

        def finished(computed: bool) -> None:
            early.finished = True
            if self._early.get(place) is early:
                del self._early[place]
            waiting, early.waiting = early.waiting, []
            if computed:
                # a waiting draw that still misses (another deck opened
                # meanwhile) asks for its own report
                self._filling.discard(place)
            try:
                for draw in waiting:
                    draw()
            finally:
                # a report that failed is not asked for again by the draws
                # above: the screen is left as it is
                self._filling.discard(place)
            if (
                computed
                and early.drawn_without
                and getattr(self.mw, "state", None) == early.state
            ):
                self.redraw_in_place()

        self._filling.add(place)
        self._early[place] = early
        try:
            QueryOp(parent=self.mw, op=compute, success=finished).run_in_background()
        except Exception:
            del self._early[place]
            self._filling.discard(place)
            raise
        return early

    def draw_after_early_report(
        self, early: EarlyReport | None, draw: Callable[[], None]
    ) -> None:
        """Draw the screen once its early report is in, or after
        EARLY_REPORT_WAIT_MS without it; then the report draws the screen
        again when it arrives, as a fill-in does. At once without a report."""
        if early is None or early.finished:
            draw()
            return
        early.waiting.append(draw)

        def give_up() -> None:
            if draw not in early.waiting:
                return
            early.waiting.remove(draw)
            # a draw that leaves the heatmap out marks the report to draw
            # the screen again (_schedule_fill_in)
            draw()

        self.mw.progress.single_shot(EARLY_REPORT_WAIT_MS, give_up, False)

    def redraw_in_place(self) -> None:
        """Draw the current screen again, without recomputing its counts."""
        state = getattr(self.mw, "state", None)
        if state == "deckBrowser":
            self.mw.deckBrowser._renderPage(reuse=True)
        elif state == "overview":
            self.mw.overview._renderPage()

    def render_for_stats(self, period: int, whole_collection: bool) -> str:
        """The legacy stats screen: 1 month, 1 year or the whole history."""

        days = {0: 31, 1: 365}.get(period)
        return self.render(
            HeatmapView.stats,
            current_deck_only=not whole_collection,
            history_days=days,
            forecast_days=days,
        )

    def _animated_once(self, html: str) -> str:
        """The calendar animates its cells the first time the deck list or
        the overview shows it in a session (a collection opened); every
        later draw shows them at once (spec ui.review-heatmap-fills-in)."""
        if 'id="cal-heatmap"' not in html:
            return html
        col = self.mw.col
        path = None if col is None else col.path
        if self._shown_for != path:
            self._shown_for = path
            return html
        return HTML_STILL + html

    # hooks

    def on_deck_browser_will_render_content(
        self, deck_browser: DeckBrowser, content: DeckBrowserContent
    ) -> None:
        content.stats += self._animated_once(
            self.render_when_ready(HeatmapView.deckbrowser, current_deck_only=False)
        )

    def on_overview_will_render_content(
        self, overview: Overview, content: OverviewContent
    ) -> None:
        content.table += self._animated_once(
            self.render_when_ready(HeatmapView.overview, current_deck_only=True)
        )

    def on_webview_did_receive_js_message(
        self, handled: tuple[bool, Any], message: str, context: Any
    ) -> tuple[bool, Any]:
        if not message.startswith("revhm_"):
            return handled
        command, _, payload = message[len("revhm_") :].partition(":")
        if command == "browse" and payload:
            self.open_browser(payload)
        elif command == "opts":
            self.open_settings()
        elif command == "modeswitch":
            self._cycle_setting("mode", list(CALENDAR_MODES), context)
        elif command == "themeswitch":
            self._cycle_colors(context)
        # the add-on's contribution links are not ported
        return (True, None)

    def open_browser(self, search: str) -> None:
        import aqt

        aqt.dialogs.open("Browser", self.mw, search=(search,))

    def open_settings(self) -> None:
        """Preferences, on the Review Heatmap tab."""

        import aqt

        preferences = aqt.dialogs.open("Preferences", self.mw)
        show_tab = getattr(preferences, "show_review_heatmap_tab", None)
        if callable(show_tab):
            show_tab()

    def _cycle_setting(self, name: str, values: list[str], context: Any) -> None:
        col = self.mw.col
        if col is None:
            return
        settings = self.settings()
        current = getattr(settings, name)
        following = values[(values.index(current) + 1) % len(values)]
        changes: dict[str, Any] = {name: following}
        save_settings(col, replace(settings, **changes))
        self.redraw(context)

    def _cycle_colors(self, context: Any) -> None:
        """Save the next colour scheme. The schemes are CSS only (one
        `rh-theme-*` class on each heatmap), so on the deck list and the deck
        overview the class is swapped in the open page instead of drawing the
        page again; other screens are redrawn."""

        from aqt.deckbrowser import DeckBrowser
        from aqt.overview import Overview

        col = self.mw.col
        if col is None:
            return
        settings = self.settings()
        values = list(COLOR_SCHEMES)
        following = values[(values.index(settings.colors) + 1) % len(values)]
        save_settings(col, replace(settings, colors=following))
        web = getattr(context, "web", None)
        if not isinstance(context, (DeckBrowser, Overview)) or web is None:
            self.redraw(context)
            return
        web.eval(theme_swap_js(following))
        # the deck list compares its next stats with the drawn ones before
        # redrawing its tree in place; they now carry the new class
        rendered_stats = getattr(context, "_rendered_stats", None)
        if isinstance(context, DeckBrowser) and isinstance(rendered_stats, str):
            context._rendered_stats = rendered_stats.replace(
                f"rh-theme-{settings.colors}", f"rh-theme-{following}"
            )

    def redraw_current_screen(self) -> None:
        state = getattr(self.mw, "state", None)
        if state == "deckBrowser":
            self.redraw(self.mw.deckBrowser)
        elif state == "overview":
            self.redraw(self.mw.overview)

    def redraw(self, context: Any) -> None:
        """Draw the screen showing the heatmap again, without recomputing
        the deck list's due counts."""

        from aqt.deckbrowser import DeckBrowser
        from aqt.overview import Overview

        if isinstance(context, DeckBrowser):
            context._renderPage(reuse=True)
        elif isinstance(context, Overview):
            context.refresh()
        else:
            refresh = getattr(context, "refresh", None)
            if callable(refresh):
                refresh()


def theme_swap_js(colors: str) -> str:
    """JS that gives every heatmap on the page the `rh-theme-{colors}` class
    in place of its current theme class."""

    themes = json.dumps([f"rh-theme-{name}" for name in COLOR_SCHEMES])
    return (
        "document.querySelectorAll('.rh-container').forEach(function (e) {"
        f"e.classList.remove.apply(e.classList, {themes});"
        f"e.classList.add({json.dumps(f'rh-theme-{colors}')});"
        "});"
    )


def disable_review_heatmap_addon(addon_manager: object) -> list[str]:
    """Disable an installed, enabled Review Heatmap add-on (Clanki draws the
    heatmap itself, and both would show). Returns the folders disabled."""

    all_addons = getattr(addon_manager, "allAddons", None)
    is_enabled = getattr(addon_manager, "isEnabled", None)
    toggle = getattr(addon_manager, "toggleEnabled", None)
    if not all(callable(f) for f in (all_addons, is_enabled, toggle)):
        return []
    disabled = []
    for folder in all_addons():
        if folder in ADDON_DIRS and is_enabled(folder):
            toggle(folder, enable=False)
            disabled.append(folder)
    return disabled


_instance: ReviewHeatmap | None = None


def instance() -> ReviewHeatmap | None:
    return _instance


def read_sums_before_draw(view: HeatmapView, current_deck_only: bool) -> None:
    """ReviewHeatmap.read_fingerprint_sums() of the heatmap in use, if any;
    for the deck list's and the overview's background steps."""
    heatmap = instance()
    if heatmap is not None:
        heatmap.read_fingerprint_sums(view, current_deck_only)


def start_report_with_counts(
    view: HeatmapView, current_deck_only: bool
) -> EarlyReport | None:
    """ReviewHeatmap.start_early_report() of the heatmap in use, if any; for
    the deck list and the overview, as they start to read their counts."""
    heatmap = instance()
    if heatmap is None:
        return None
    return heatmap.start_early_report(view, current_deck_only)


def draw_after_report(early: EarlyReport | None, draw: Callable[[], None]) -> None:
    """ReviewHeatmap.draw_after_early_report() of the heatmap in use; draws
    at once without one."""
    heatmap = instance()
    if heatmap is None or early is None:
        draw()
        return
    heatmap.draw_after_early_report(early, draw)


def initialize(mw: AnkiQt) -> ReviewHeatmap:
    global _instance
    heatmap = ReviewHeatmap(mw)
    gui_hooks.deck_browser_will_render_content.append(
        heatmap.on_deck_browser_will_render_content
    )
    gui_hooks.overview_will_render_content.append(
        heatmap.on_overview_will_render_content
    )
    gui_hooks.webview_did_receive_js_message.append(
        heatmap.on_webview_did_receive_js_message
    )
    _instance = heatmap
    return heatmap
