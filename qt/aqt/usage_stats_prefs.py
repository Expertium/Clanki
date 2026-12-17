# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from aqt import usage_stats
from aqt.qt import *
from aqt.utils import askUser, showWarning, tr

if TYPE_CHECKING:
    from aqt.main import AnkiQt


def format_snapshot(snapshot: dict[str, Any]) -> str:
    counts = snapshot.get("counts") or {}
    durations = snapshot.get("durations") or {}
    if not counts and not durations:
        return tr.preferences_usage_stats_empty()

    lines: list[str] = []
    if counts:
        lines.append(tr.preferences_usage_stats_actions())
        for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
            lines.append(f"  {name}: {count}")

    if durations:
        if lines:
            lines.append("")
        lines.append(tr.preferences_usage_stats_latency())
        for name, buckets in sorted(durations.items()):
            lines.append(f"  {name}:")
            for label in usage_stats.BUCKET_LABELS:
                if count := buckets.get(label):
                    lines.append(f"    {label}: {count}")
    return "\n".join(lines)


class UsageStatsPreferences(QWidget):
    def __init__(self, mw: AnkiQt) -> None:
        super().__init__()
        self.mw = mw

        layout = QVBoxLayout(self)
        explanation = QLabel(tr.preferences_usage_stats_explanation())
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        self.enabled = QCheckBox(tr.preferences_usage_stats_enable())
        self.enabled.setChecked(self.mw.pm.usage_stats_enabled())
        qconnect(self.enabled.toggled, self._on_enabled_toggled)
        layout.addWidget(self.enabled)

        buttons = QHBoxLayout()
        view_button = QPushButton(tr.preferences_usage_stats_view())
        qconnect(view_button.clicked, self._on_view)
        buttons.addWidget(view_button)

        reset_button = QPushButton(tr.preferences_usage_stats_reset())
        qconnect(reset_button.clicked, self._on_reset)
        buttons.addWidget(reset_button)
        buttons.addStretch()
        layout.addLayout(buttons)
        layout.addStretch()

    def _on_enabled_toggled(self, checked: bool) -> None:
        self.mw.pm.set_usage_stats_enabled(checked)
        if not checked:
            usage_stats.flush()

    def _on_view(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle(tr.preferences_usage_stats_view_title())
        layout = QVBoxLayout(dialog)
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText(format_snapshot(usage_stats.snapshot()))
        text.setMinimumSize(520, 360)
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        qconnect(buttons.rejected, dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def _on_reset(self) -> None:
        if askUser(tr.preferences_usage_stats_reset_confirm(), parent=self):
            if not usage_stats.reset():
                showWarning(tr.preferences_usage_stats_reset_failed(), parent=self)
