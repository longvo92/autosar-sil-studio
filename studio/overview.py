"""The overview of a result: what was run, what it was compared with, whether it still fits its files and what differs.

It only repeats what the result file and the window already know; it judges nothing.
"""
from datetime import datetime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QLabel, QScrollArea, QVBoxLayout, QWidget

from studio import theme
from studio.model import CHANGE, MISMATCH
from studio.values import fill, table
from studio.verdict import STYLES

KINDS = {MISMATCH: 'differs from expected', CHANGE: 'differs from baseline'}
# The facts of a result, two in a row.
FACTS = ('Scenario', 'Run at', 'Compared with', 'Files', 'Components', 'Signals', 'Duration', 'Time step', 'Assumptions',
         'Test folder')
DASH = '\u2014'


def compared_with(run, folder=None):
    """What the shown result itself was judged by, whatever is chosen for the next run."""
    if run.plot_only:
        return 'Hidden (plot-only display mode)'
    has_expected = run.metadata.get('expected_verdict') in ('PASS', 'FAIL') and run.judged_columns()
    parts = ['expected values'] if has_expected else []
    if run.baseline_info and run.baseline_info['verdict'] in ('CHANGED', 'UNCHANGED'):
        parts.append(f'baseline {run.baseline_info["name"]}' + (f' in {folder}' if folder else ''))
    return ' and '.join(parts) or 'nothing'


def summary(run, count):
    """The line above the differences. An empty list alone would read as a success."""
    if run is not None and run.plot_only:
        return 'Comparison hidden: plot-only display mode'
    if count:
        return f'{count} signal{" differs" if count == 1 else "s differ"}; choose one to see it'
    if run is not None and run.verdict in ('PASS', 'UNCHANGED'):
        return 'No signal differs from what it was compared with'
    if run is None or run.verdict == 'NOT CHECKED':
        return 'Nothing was compared'
    return 'No differing tick is recorded; the verdict bar says why'


def local_time(text):
    """The time of a result file as the user's clock shows it."""
    try:
        return datetime.fromisoformat(text).astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return DASH


class Overview(QScrollArea):
    # A difference was chosen: column key, kind and tick.
    opened = Signal(str, str, int)
    # It came into view, so that the window fills it.
    shown = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        body = QWidget()
        self.setWidget(body)
        # Qt makes the content of a scroll area paint the background of the window; here it lies on a panel.
        body.setAutoFillBackground(False)
        layout = QVBoxLayout(body)
        layout.setContentsMargins(theme.WIDE, theme.SPACE, theme.WIDE, theme.SPACE)
        layout.setSpacing(theme.SPACE)
        self.verdict = QLabel()
        font = self.verdict.font()
        font.setPointSize(theme.HERO)
        font.setWeight(theme.STRONG)
        self.verdict.setFont(font)
        layout.addWidget(self.verdict)
        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.SPACE)
        grid.setVerticalSpacing(theme.TIGHT)
        self.facts = {}
        for index, name in enumerate(FACTS):
            caption, value = QLabel(name), QLabel(DASH)
            theme.set_tone(caption, 'soft')
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row, place = divmod(index, 2)
            grid.addWidget(caption, row, 2 * place, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(value, row, 2 * place + 1)
            grid.setColumnStretch(2 * place + 1, 1)
            self.facts[name] = value
        layout.addLayout(grid)
        self.heading = QLabel()
        layout.addWidget(self.heading)
        self.differences = table(('Signal', 'What', 'First at'), stretch=1)
        self.differences.cellClicked.connect(lambda row, _: self._open(row))
        self.differences.cellActivated.connect(lambda row, _: self._open(row))
        layout.addWidget(self.differences, 1)
        layout.addStretch(0)
        self._rows = []

    def showEvent(self, event):
        super().showEvent(event)
        self.shown.emit()

    def show_result(self, run, state, facts):
        """state is what the verdict bar says; facts holds the texts that only the window knows."""
        self.verdict.setText(state)
        theme.set_tone(self.verdict, STYLES[state][0], bold=True)
        self._rows = [(column.key, kind, tick) for tick, column, kind in run.differences()] if run else []
        if run is not None:
            signals = sum(column.kind == 'signal' for column in run.columns)
            facts = {'Scenario': run.metadata['scenario']['name'], 'Run at': local_time(run.metadata.get('created')),
                     'Components': str(len(run.composition['components'])), 'Signals': str(signals),
                     'Duration': f'{run.duration_ms} ms ({run.ticks} ticks)', 'Time step': f'{run.tick_ms} ms',
                     'Assumptions': str(len(run.assumptions)), **facts}
        for name, label in self.facts.items():
            label.setText(facts.get(name) or DASH)
        self.heading.setText(summary(run, len(self._rows)))
        self.differences.setVisible(bool(self._rows))
        self.differences.setRowCount(len(self._rows))
        for row, (key, kind, tick) in enumerate(self._rows):
            for column, text in enumerate((run.by_key[key].label, KINDS[kind], f'{run.time_ms(tick)} ms')):
                fill(self.differences, row, column, text)

    def _open(self, row):
        if 0 <= row < len(self._rows):
            self.opened.emit(*self._rows[row])
