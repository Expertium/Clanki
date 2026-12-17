# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import functools
import re
from collections.abc import Callable
from copy import deepcopy

import anki.lang
import aqt
import aqt.forms
import aqt.operations
from anki.collection import OpChanges
from anki.utils import is_mac
from aqt import AnkiQt, four_button_notice
from aqt.ankihub import ankihub_login, ankihub_logout
from aqt.operations.collection import set_preferences
from aqt.profiles import VideoDriver
from aqt.qt import *
from aqt.sync import sync_login
from aqt.theme import Theme
from aqt.url_schemes import show_url_schemes_dialog
from aqt.utils import (
    HelpPage,
    add_ellipsis_to_action_label,
    askUser,
    disable_help_button,
    is_win,
    openHelp,
    showInfo,
    showWarning,
    tr,
)
from aqt.webview import AnkiWebView, AnkiWebViewKind


class _TabBuiltWhenShown(QWidget):
    """A tab page whose content is made the first time the page is shown.

    Opening Preferences then does not pay for a tab the user does not open:
    the UI split tab alone cost ~14 ms of the ~90 ms. Only for a tab well
    below the tallest and the widest pages: the dialog takes its size from
    its biggest page, which an empty page must not change."""

    def __init__(self, build: Callable[[], QWidget]) -> None:
        super().__init__()
        self._build: Callable[[], QWidget] | None = build
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    def showEvent(self, event: QShowEvent | None) -> None:
        if self._build is not None:
            build, self._build = self._build, None
            layout = self.layout()
            assert layout is not None
            layout.addWidget(build())
        super().showEvent(event)


class Preferences(QDialog):
    def __init__(self, mw: AnkiQt) -> None:
        QDialog.__init__(self, mw, Qt.WindowType.Window)
        self.mw = mw
        self.prof = self.mw.pm.profile
        self.form = aqt.forms.preferences.Ui_Preferences()
        self.form.setupUi(self)
        for spinbox in (
            self.form.lrnCutoff,
            self.form.dayOffset,
            self.form.timeLimit,
            self.form.network_timeout,
        ):
            spinbox.setSuffix(f" {spinbox.suffix()}")

        disable_help_button(self)
        help_button = self.form.buttonBox.button(QDialogButtonBox.StandardButton.Help)
        assert help_button is not None
        help_button.setAutoDefault(False)

        close_button = self.form.buttonBox.button(QDialogButtonBox.StandardButton.Close)
        assert close_button is not None
        close_button.setAutoDefault(False)

        qconnect(
            self.form.buttonBox.helpRequested, lambda: openHelp(HelpPage.PREFERENCES)
        )

        self._setup_webview()
        self.silentlyClose = True
        self._four_button_notice_pending = False
        self.setup_collection()
        self.setup_profile()
        self.setup_global()
        self.setup_configurable_answer_keys()
        self.setup_ui_split()
        self.setup_usage_stats()
        self.show()

    def _setup_webview(self) -> None:
        self.web = AnkiWebView(kind=AnkiWebViewKind.PREFERENCES)
        layout = self.form.labsTab.layout()
        assert layout is not None
        layout.addWidget(self.web)
        self.web.load_sveltekit_page("preferences")

    def setup_configurable_answer_keys(self):
        """
        Create a group box in Preferences with widgets that let the user edit answer keys.
        """
        ease_labels = (
            tr.studying_again(),
            tr.studying_hard(),
            tr.studying_good(),
            tr.studying_easy(),
        )
        group = self.form.preferences_answer_keys
        group.setLayout(layout := QFormLayout())
        tab_widget: QWidget = self.form.url_schemes
        for ease, label in enumerate(ease_labels, start=1):
            layout.addRow(
                label,
                line_edit := QLineEdit(self.mw.pm.get_answer_key(ease) or ""),
            )
            QWidget.setTabOrder(tab_widget, line_edit)
            tab_widget = line_edit
            qconnect(
                line_edit.textChanged,
                functools.partial(self.mw.pm.set_answer_key, ease),
            )
            line_edit.setPlaceholderText(tr.preferences_shortcut_placeholder())

    def accept(self) -> None:
        self.accept_with_callback()

    def accept_with_callback(self, callback: Callable[[], None] | None = None) -> None:
        # avoid exception if main window is already closed
        if not self.mw.col:
            return

        def after_collection_update() -> None:
            self.update_profile()
            self.update_global()
            self.mw.pm.save()
            self.done(0)
            aqt.dialogs.markClosed("Preferences")
            self._show_four_button_notice_if_pending()

            if callback:
                callback()

        self.update_collection(after_collection_update)
        self.web.cleanup()

    def reject(self) -> None:
        self.accept()

    # Preferences stored in the collection
    ######################################################################

    def setup_collection(self) -> None:
        self.prefs = self.mw.col.get_preferences()
        self.old_prefs = deepcopy(self.prefs)

        form = self.form

        scheduling = self.prefs.scheduling

        form.lrnCutoff.setValue(int(scheduling.learn_ahead_secs / 60.0))
        form.dayOffset.setValue(scheduling.rollover)
        # collection-wide settings that used to sit in deck options
        # (spec deck-options.collection-wide-in-preferences)
        form.applyAllParentLimits.setChecked(scheduling.apply_all_parent_limits)
        form.fsrsReschedule.setChecked(scheduling.fsrs_reschedule)

        reviewing = self.prefs.reviewing
        form.timeLimit.setValue(int(reviewing.time_limit_secs / 60.0))
        form.showEstimates.setChecked(reviewing.show_intervals_on_buttons)
        form.showColoredButtons.setChecked(reviewing.show_colored_buttons)
        form.twoButtonMode.setChecked(reviewing.two_button_mode)
        form.showProgress.setChecked(reviewing.show_remaining_due_counts)
        form.showPlayButtons.setChecked(not reviewing.hide_audio_play_buttons)
        form.interrupt_audio.setChecked(reviewing.interrupt_audio_when_answering)
        form.showFuzzDelta.setChecked(reviewing.show_fuzz_delta_on_buttons)

        editing = self.prefs.editing
        form.useCurrent.setCurrentIndex(
            0 if editing.adding_defaults_to_current_deck else 1
        )
        form.paste_strips_formatting.setChecked(editing.paste_strips_formatting)
        form.ignore_accents_in_search.setChecked(editing.ignore_accents_in_search)
        form.pastePNG.setChecked(editing.paste_images_as_png)
        form.render_latex.setChecked(editing.render_latex)
        form.default_search_text.setText(editing.default_search_text)

        form.backup_explanation.setText(
            anki.lang.with_collapsed_whitespace(tr.preferences_backup_explanation())
        )
        form.daily_backups.setValue(self.prefs.backups.daily)
        form.weekly_backups.setValue(self.prefs.backups.weekly)
        form.monthly_backups.setValue(self.prefs.backups.monthly)
        form.minutes_between_backups.setValue(self.prefs.backups.minimum_interval_mins)

        add_ellipsis_to_action_label(form.url_schemes)
        qconnect(form.url_schemes.clicked, show_url_schemes_dialog)

        # the Review Heatmap tab, after Review (spec ui.review-heatmap)
        from aqt.review_heatmap_prefs import ReviewHeatmapPreferences

        self.heatmap_tab = ReviewHeatmapPreferences(
            self.mw, reviewing.review_heatmap_enabled
        )
        form.tabWidget.insertTab(
            form.tabWidget.indexOf(form.tab_3) + 1,
            self.heatmap_tab,
            tr.preferences_heatmap_tab(),
        )

    def show_review_heatmap_tab(self) -> None:
        self.form.tabWidget.setCurrentWidget(self.heatmap_tab)

    def update_collection(self, on_done: Callable[[], None]) -> None:
        form = self.form
        prefs = self.prefs

        scheduling = prefs.scheduling
        scheduling.learn_ahead_secs = form.lrnCutoff.value() * 60
        scheduling.rollover = form.dayOffset.value()
        scheduling.apply_all_parent_limits = form.applyAllParentLimits.isChecked()
        scheduling.fsrs_reschedule = form.fsrsReschedule.isChecked()

        reviewing = prefs.reviewing
        reviewing.show_remaining_due_counts = form.showProgress.isChecked()
        reviewing.show_intervals_on_buttons = form.showEstimates.isChecked()
        reviewing.show_colored_buttons = form.showColoredButtons.isChecked()
        reviewing.two_button_mode = form.twoButtonMode.isChecked()
        # the user just asked for four answer buttons, i.e. turned the two
        # buttons off: the notice is shown once the dialog has closed
        # (spec review.four-button-notice)
        self._four_button_notice_pending = (
            self.old_prefs.reviewing.two_button_mode and not reviewing.two_button_mode
        )
        reviewing.time_limit_secs = form.timeLimit.value() * 60
        reviewing.hide_audio_play_buttons = not form.showPlayButtons.isChecked()
        reviewing.interrupt_audio_when_answering = form.interrupt_audio.isChecked()
        reviewing.show_fuzz_delta_on_buttons = form.showFuzzDelta.isChecked()
        reviewing.review_heatmap_enabled = self.heatmap_tab.is_enabled()
        heatmap_settings_changed = self.heatmap_tab.save()

        editing = prefs.editing
        editing.adding_defaults_to_current_deck = not form.useCurrent.currentIndex()
        editing.paste_images_as_png = form.pastePNG.isChecked()
        editing.paste_strips_formatting = form.paste_strips_formatting.isChecked()
        editing.render_latex = form.render_latex.isChecked()
        editing.default_search_text = form.default_search_text.text()
        editing.ignore_accents_in_search = form.ignore_accents_in_search.isChecked()

        backups = prefs.backups
        backups.daily = form.daily_backups.value()
        backups.weekly = form.weekly_backups.value()
        backups.monthly = form.monthly_backups.value()
        backups.minimum_interval_mins = form.minutes_between_backups.value()

        def after_prefs_update(changes: OpChanges | None = None) -> None:
            self.mw.apply_collection_options()
            on_done()

        if prefs == self.old_prefs:
            if heatmap_settings_changed:
                from aqt import review_heatmap

                heatmap = review_heatmap.instance()
                if heatmap is not None:
                    heatmap.redraw_current_screen()
            after_prefs_update()
        else:
            set_preferences(parent=self, preferences=prefs).success(
                after_prefs_update
            ).run_in_background()

    def _show_four_button_notice_if_pending(self) -> None:
        """Explain the four answer buttons once, when they were just turned
        on (spec review.four-button-notice)."""
        if not self._four_button_notice_pending:
            return
        self._four_button_notice_pending = False
        four_button_notice.show(self.mw)

    # Preferences stored in the profile
    ######################################################################

    def setup_profile(self) -> None:
        "Setup options stored in the user profile."
        self.setup_network()

    def update_profile(self) -> None:
        self.update_network()

    # Profile: network
    ######################################################################

    def setup_network(self) -> None:
        form = self.form
        pm = self.mw.pm

        form.media_log.setText(tr.sync_media_log_button())
        qconnect(form.media_log.clicked, self.on_media_log)
        form.syncOnProgramOpen.setChecked(pm.auto_syncing_enabled())
        form.syncMedia.setChecked(pm.media_syncing_enabled())
        form.autoSyncMedia.setChecked(pm.periodic_sync_media_minutes() != 0)
        form.custom_sync_url.setText(pm.custom_sync_url())
        form.network_timeout.setValue(pm.network_timeout())

        form.check_for_updates.setChecked(pm.check_for_updates())
        form.check_for_updates.setEnabled(not aqt.is_portable())
        qconnect(form.check_for_updates.stateChanged, pm.set_update_check)

        form.check_for_addon_updates.setChecked(pm.check_for_addon_updates())
        qconnect(
            form.check_for_addon_updates.stateChanged, pm.set_check_for_addon_updates
        )

        self.update_login_status()
        qconnect(form.syncLogout.clicked, self.sync_logout)
        qconnect(form.syncLogin.clicked, self.sync_login)
        qconnect(form.syncAnkiHubLogout.clicked, self.ankihub_sync_logout)
        qconnect(form.syncAnkiHubLogin.clicked, self.ankihub_sync_login)

    def update_login_status(self) -> None:
        assert self.prof is not None
        form = self.form

        logged_in = bool(self.prof.get("syncKey"))
        form.syncUser.setText(
            self.prof.get("syncUser", "")
            if logged_in
            else tr.preferences_ankiweb_intro()
        )
        form.syncLogin.setVisible(not logged_in)
        form.syncLogout.setVisible(logged_in)

        logged_in = bool(self.mw.pm.ankihub_token())
        form.syncAnkiHubUser.setText(
            self.mw.pm.ankihub_username()
            if logged_in
            else tr.preferences_ankihub_intro()
        )
        form.syncAnkiHubLogin.setVisible(not logged_in)
        form.syncAnkiHubLogout.setVisible(logged_in)

    def on_media_log(self) -> None:
        self.mw.media_syncer.show_sync_log()

    def sync_login(self) -> None:
        def on_success():
            assert self.prof is not None
            if self.prof.get("syncKey"):
                self.update_login_status()
                self.confirm_sync_after_login()

        self.update_network()
        sync_login(self.mw, on_success)

    def sync_logout(self) -> None:
        if self.mw.media_syncer.is_syncing():
            showWarning("Can't log out while sync in progress.")
            return
        assert self.prof is not None
        self.prof["syncKey"] = None
        self.mw.col.media.force_resync()
        self.update_login_status()

    def ankihub_sync_login(self) -> None:
        def on_success():
            if self.mw.pm.ankihub_token():
                self.update_login_status()

        ankihub_login(self.mw, on_success)

    def ankihub_sync_logout(self) -> None:
        ankihub_token = self.mw.pm.ankihub_token()
        if ankihub_token is None:
            return
        ankihub_logout(self.mw, self.update_login_status, ankihub_token)

    def confirm_sync_after_login(self) -> None:
        from aqt import mw

        if askUser(tr.preferences_login_successful_sync_now(), parent=mw):
            self.accept_with_callback(self.mw.on_sync_button_clicked)

    def update_network(self) -> None:
        assert self.prof is not None
        form = self.form
        pm = self.mw.pm
        self.prof["autoSync"] = form.syncOnProgramOpen.isChecked()
        self.prof["syncMedia"] = form.syncMedia.isChecked()
        pm.set_periodic_sync_media_minutes(15 if form.autoSyncMedia.isChecked() else 0)
        if form.fullSync.isChecked():
            self.mw.col.mod_schema(check=False)
        pm.set_custom_sync_url(form.custom_sync_url.text())
        pm.set_network_timeout(form.network_timeout.value())

    # Global preferences
    ######################################################################

    def setup_global(self) -> None:
        "Setup options global to all profiles."
        form = self.form
        pm = self.mw.pm

        form.reduce_motion.setChecked(pm.reduce_motion())
        qconnect(form.reduce_motion.stateChanged, pm.set_reduce_motion)

        form.minimalist_mode.setChecked(pm.minimalist_mode())
        qconnect(form.minimalist_mode.stateChanged, pm.set_minimalist_mode)

        form.spacebar_rates_card.setChecked(pm.spacebar_rates_card())
        qconnect(form.spacebar_rates_card.stateChanged, pm.set_spacebar_rates_card)

        hide_choices = [tr.preferences_full_screen_only(), tr.preferences_always()]

        form.hide_top_bar.setChecked(pm.hide_top_bar())
        qconnect(form.hide_top_bar.stateChanged, pm.set_hide_top_bar)
        qconnect(form.hide_top_bar.stateChanged, form.topBarComboBox.setVisible)
        form.topBarComboBox.addItems(hide_choices)
        form.topBarComboBox.setCurrentIndex(pm.top_bar_hide_mode())
        form.topBarComboBox.setVisible(form.hide_top_bar.isChecked())
        qconnect(form.topBarComboBox.currentIndexChanged, pm.set_top_bar_hide_mode)

        form.hide_bottom_bar.setChecked(pm.hide_bottom_bar())
        qconnect(form.hide_bottom_bar.stateChanged, pm.set_hide_bottom_bar)
        qconnect(form.hide_bottom_bar.stateChanged, form.bottomBarComboBox.setVisible)
        form.bottomBarComboBox.addItems(hide_choices)
        form.bottomBarComboBox.setCurrentIndex(pm.bottom_bar_hide_mode())
        form.bottomBarComboBox.setVisible(form.hide_bottom_bar.isChecked())
        qconnect(
            form.bottomBarComboBox.currentIndexChanged, pm.set_bottom_bar_hide_mode
        )

        form.uiScale.setValue(int(pm.uiScale() * 100))
        themes = [
            tr.preferences_theme_follow_system(),
            tr.preferences_theme_light(),
            tr.preferences_theme_dark(),
        ]
        form.theme.addItems(themes)
        form.theme.setCurrentIndex(pm.theme().value)
        qconnect(form.theme.currentIndexChanged, self.on_theme_changed)

        form.styleComboBox.addItems(["Anki"] + (["Native"] if not is_win else []))
        form.styleComboBox.setCurrentIndex(pm.get_widget_style())
        qconnect(form.styleComboBox.currentIndexChanged, pm.set_widget_style)
        form.styleLabel.setVisible(not is_win)
        form.styleComboBox.setVisible(not is_win)
        qconnect(form.resetWindowSizes.clicked, self.on_reset_window_sizes)

        self.setup_language()
        self.setup_video_driver()
        self.setup_ankiconnect()

        self.setupOptions()

    def update_global(self) -> None:
        restart_required = self.update_video_driver()

        newScale = self.form.uiScale.value() / 100
        if newScale != self.mw.pm.uiScale():
            self.mw.pm.setUiScale(newScale)
            restart_required = True

        col = self.mw.col
        # This notification is disabled in safe mode to prevent it from triggering due to col._experiments always being empty.
        if not self.mw.safeMode and col._get_experiments_dirty() != col._experiments:
            restart_required = True

        if restart_required:
            showInfo(tr.preferences_changes_will_take_effect_when_you())

        if self.ankiconnect_tab is not None:
            self.ankiconnect_tab.save()
        self.updateOptions()

    def on_theme_changed(self, index: int) -> None:
        self.mw.set_theme(Theme(index))

    def on_reset_window_sizes(self) -> None:
        assert self.prof is not None
        regexp = re.compile(r"(Geom(etry)?|State|Splitter|Header)(\d+.\d+)?$")
        for key in list(self.prof.keys()):
            if regexp.search(key):
                del self.prof[key]
        showInfo(tr.preferences_reset_window_sizes_complete())

    # Global: AnkiConnect
    ######################################################################

    def setup_ankiconnect(self) -> None:
        """The AnkiConnect tab, after Review Heatmap (spec
        ankiconnect.settings). Its settings are global, like the add-on's.
        The tab is made when it is first shown; until then there is nothing
        to save."""
        from aqt.ankiconnect_prefs import AnkiConnectPreferences

        self.ankiconnect_tab: AnkiConnectPreferences | None = None

        def build() -> QWidget:
            self.ankiconnect_tab = AnkiConnectPreferences(self.mw)
            return self.ankiconnect_tab

        self._ankiconnect_page = _TabBuiltWhenShown(build)
        self.form.tabWidget.insertTab(
            self.form.tabWidget.indexOf(self.heatmap_tab) + 1,
            self._ankiconnect_page,
            tr.preferences_ankiconnect_tab(),
        )

    # Collection: UI split
    ######################################################################

    def setup_ui_split(self) -> None:
        """The UI split tab, after AnkiConnect (spec ui.split-configurable).
        It is not an item of the split, so it is always there. Its changes
        are stored as they are made. The tab is made when it is first
        shown."""
        from aqt.ui_split_prefs import UiSplitPreferences

        self.ui_split_tab: UiSplitPreferences | None = None

        def build() -> QWidget:
            self.ui_split_tab = UiSplitPreferences(self.mw)
            return self.ui_split_tab

        self._ui_split_page = _TabBuiltWhenShown(build)
        self.form.tabWidget.insertTab(
            self.form.tabWidget.indexOf(self._ankiconnect_page) + 1,
            self._ui_split_page,
            tr.preferences_ui_split_tab(),
        )

    # Global: local usage statistics
    ######################################################################

    def setup_usage_stats(self) -> None:
        """The Usage Stats tab, after the UI split (spec ui.usage-stats).
        Recording is off by default and stays local to this machine."""
        from aqt.usage_stats_prefs import UsageStatsPreferences

        self.usage_stats_tab: UsageStatsPreferences | None = None

        def build() -> QWidget:
            self.usage_stats_tab = UsageStatsPreferences(self.mw)
            return self.usage_stats_tab

        self.form.tabWidget.insertTab(
            self.form.tabWidget.indexOf(self._ui_split_page) + 1,
            _TabBuiltWhenShown(build),
            tr.preferences_usage_stats_tab(),
        )

    # legacy - one of Henrik's add-ons is currently wrapping them

    def setupOptions(self) -> None:
        pass

    def updateOptions(self) -> None:
        pass

    # Global: language
    ######################################################################

    def setup_language(self) -> None:
        f = self.form
        f.lang.addItems([x[0] for x in anki.lang.langs])
        f.lang.setCurrentIndex(self.current_lang_index())
        qconnect(f.lang.currentIndexChanged, self.on_language_index_changed)

    def current_lang_index(self) -> int:
        codes = [x[1] for x in anki.lang.langs]
        lang = anki.lang.current_lang
        lang = anki.lang.compatMap.get(lang, lang.replace("-", "_"))
        try:
            return codes.index(lang)
        except Exception:
            return codes.index("en_US")

    def on_language_index_changed(self, idx: int) -> None:
        code = anki.lang.langs[idx][1]
        self.mw.pm.setLang(code)
        showInfo(tr.preferences_please_restart_anki_to_complete_language(), parent=self)

    # Global: video driver
    ######################################################################

    def setup_video_driver(self) -> None:
        self.video_drivers = VideoDriver.all_for_platform()
        names = [video_driver_name_for_platform(d) for d in self.video_drivers]
        self.form.video_driver.addItems(names)
        self.form.video_driver.setCurrentIndex(
            self.video_drivers.index(self.mw.pm.video_driver())
        )

    def update_video_driver(self) -> bool:
        """Returns True if the video driver was changed."""
        new_driver = self.video_drivers[self.form.video_driver.currentIndex()]
        if new_driver != self.mw.pm.video_driver():
            self.mw.pm.set_video_driver(new_driver)
            return True
        return False


def video_driver_name_for_platform(driver: VideoDriver) -> str:
    if qtmajor < 6:
        if driver == VideoDriver.ANGLE:
            return tr.preferences_video_driver_angle()
        if driver == VideoDriver.Software:
            if is_mac:
                return tr.preferences_video_driver_software_mac()
            return tr.preferences_video_driver_software_other()
        if driver == VideoDriver.OpenGL:
            if is_mac:
                return tr.preferences_video_driver_opengl_mac()
            return tr.preferences_video_driver_opengl_other()

    label = driver.name
    if driver == VideoDriver.default_for_platform():
        label += f" ({tr.preferences_video_driver_default()})"

    return label
