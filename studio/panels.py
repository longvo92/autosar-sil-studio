"""The bottom tabs for the assumptions and the output of the engine."""
import re

from PySide6.QtGui import QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QHeaderView, QLabel, QPlainTextEdit, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from sil_scenarios import group_assumptions
from studio import theme
from studio.session import ARXML_PROBLEM, BUILD_ERROR


# Groups of assumptions that are open from the start; the others are open while they are short.
RISKY = ('connector', 'no data', 'altered', 'other')
SHORT_GROUP = 12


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
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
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
