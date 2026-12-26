"""The bottom tabs for mismatches, assumptions and the output of the engine."""
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QHeaderView, QLabel, QPlainTextEdit, QTableWidget, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from sil_scenarios import group_assumptions
from studio import theme
from studio.model import CHANGE, MISMATCH, number_text
from studio.session import ARXML_PROBLEM, BUILD_ERROR
from studio.values import fill, table


class LineTable(QTableWidget):
    """A table whose lines are opened with Enter as well."""

    entered = Signal(int, int)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentRow() >= 0:
            self.entered.emit(self.currentRow(), 0)
        else:
            super().keyPressEvent(event)


class MismatchPanel(QWidget):
    """The differences: one line per signal that differs from its expected values or from the baseline."""

    # (column key, kind, first tick)
    opened = Signal(str, str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = QLabel()
        self.table = table(('Signal', 'Kind', 'First at', 'Ticks', 'Values at the first tick'), stretch=4,
                           kind=LineTable)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.hint)
        layout.addWidget(self.table)
        self.rows, self.has_notes = [], False
        self.table.cellDoubleClicked.connect(self._open)
        self.table.entered.connect(self._open)

    def set_run(self, run):
        self.rows = []
        notes = []
        if run is not None:
            for kind in (MISMATCH, CHANGE):
                for column in run.marked_columns(kind):
                    ticks = run.marked_ticks(column, kind)
                    self.rows.append((column, kind, int(ticks[0]), len(ticks)))
            info = run.baseline_info or {}
            result = info.get('result', {})
            if result.get('reason'):
                notes.append(f'Cannot compare with the baseline: {result["reason"]}')
            for key, label in (('only_in_baseline', 'Only in the baseline'), ('only_in_this_run', 'Only in this run'),
                               ('retyped', 'Changed type')):
                if result.get(key):
                    notes.append(f'{label}: {", ".join(result[key])}')
        self.table.setRowCount(len(self.rows))
        for row, (column, kind, tick, count) in enumerate(self.rows):
            sample = run.sample(column, tick)
            other = sample.expected if kind == MISMATCH else sample.baseline
            label = 'expected' if kind == MISMATCH else 'baseline'
            actual = 'no value' if sample.physical is None else number_text(sample.physical)
            limits = run.limit_text(column, tick) if kind == MISMATCH else ''
            wanted = limits or 'no value' if other is None else number_text(other)
            if sample.text:
                actual += f' {sample.text}'
            if other is not None and column.enum and int(other) in column.enum:
                wanted += f' {column.enum[int(other)]}'
            unit = f'  [{column.unit}]' if column.unit else ''
            wanted = run.with_tolerance(column, tick, wanted, unit=unit, limits=other is None) \
                if kind == MISMATCH else wanted + unit
            fill(self.table, row, 0, column.label, tooltip=column.name)
            fill(self.table, row, 1, kind, foreground='bad' if kind == MISMATCH else 'change')
            fill(self.table, row, 2, f'{run.time_ms(tick)} ms', align_right=True)
            fill(self.table, row, 3, str(count), align_right=True)
            fill(self.table, row, 4, f'now {actual}, {label} {wanted}')
        self.has_notes = bool(notes)
        if run is None:
            text = 'Run a scenario to see its differences.'
        elif self.rows:
            text = 'Double click a line, or press Enter on it, to go to its first tick.'
        else:
            text = 'No differences.'
        self.hint.setText('\n'.join([*notes, text]))
        self.hint.setWordWrap(True)

    def _open(self, row, _):
        column, kind, tick, _ = self.rows[row]
        self.opened.emit(column.key, kind, tick)


# Groups of assumptions that are open from the start; the others are open while they are short.
RISKY = ('connector', 'no data', 'altered', 'other')
SHORT_GROUP = 5


class AssumptionsPanel(QWidget):
    """The assumptions of a run in groups, the riskiest first."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = QLabel()
        self.list = QTreeWidget()
        self.list.setHeaderHidden(True)
        self.list.setUniformRowHeights(True)
        # Long lines are scrolled to instead of cut.
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addWidget(self.hint)
        layout.addWidget(self.list)
        self.set_run(None)

    def set_run(self, run):
        self.list.clear()
        if run is None:
            self.hint.setText('What a run assumes, such as inputs held at their initial value, is listed here.')
            return
        for group, title, lines in group_assumptions(run.assumptions):
            top = QTreeWidgetItem(self.list, [f'{title} ({len(lines)})'])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            for line in lines:
                QTreeWidgetItem(top, [line]).setToolTip(0, line)
            top.setExpanded(group in RISKY or len(lines) <= SHORT_GROUP)
        self.hint.setText(f'The verdict holds only with these {len(run.assumptions)} assumptions:'
                          if run.assumptions else 'This run assumes nothing that the scenario did not set.')


class ErrorColors(QSyntaxHighlighter):
    """Mark the lines that name a problem."""

    def highlightBlock(self, text):
        style = QTextCharFormat()
        if (BUILD_ERROR.search(text) or ARXML_PROBLEM.search(text)
                or text.startswith(('FAIL', 'ERROR', 'CHANGED')) or re.search(r'\bFAIL\b expect|ms FAIL ', text)):
            style.setForeground(theme.qcolor('bad'))
            style.setFontWeight(QFont.Weight.DemiBold)
        elif text in ('PASS', 'UNCHANGED') or text.startswith('UNCHANGED:'):
            style.setForeground(theme.qcolor('ok'))
        elif text.startswith(('NOT CHECKED', 'Assumptions for')):
            style.setForeground(theme.qcolor('change'))
        else:
            return
        self.setFormat(0, len(text), style)


class OutputPanel(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.setMaximumBlockCount(20000)
        font = QFont('Consolas')
        font.setStyleHint(QFont.StyleHint.Monospace)
        font.setPointSize(9)
        self.setFont(font)
        self.setPlaceholderText('The console output of a run appears here.')
        self.colors = ErrorColors(self.document())

    def append_output(self, text):
        bar = self.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 4
        cursor = QTextCursor(self.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)
        if at_end:
            bar.setValue(bar.maximum())

    def show_line(self, needle):
        """Scroll to the first line that holds a text."""
        found = self.document().find(needle[:200])
        if not found.isNull():
            found.clearSelection()
            self.setTextCursor(found)
            self.centerCursor()
