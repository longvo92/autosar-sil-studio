"""The bottom tabs: assumptions, output of the engine, problems and recorded results."""
from pathlib import Path
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QSyntaxHighlighter, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QHeaderView, QLabel, QPlainTextEdit, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from sil_scenarios import group_assumptions
from studio import theme
from studio.session import ARXML_PROBLEM, BUILD_ERROR
from studio.verdict import COMPARED, PLOT_ONLY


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
            font.setWeight(theme.STRONG)
            top.setFont(0, font)
            for line in lines:
                QTreeWidgetItem(top, [line]).setToolTip(0, line)
            top.setExpanded(group in RISKY or len(lines) <= SHORT_GROUP)
        self.hint.setText(f'The verdict holds only with these {len(run.assumptions)} assumptions:'
                          if run.assumptions else 'This run assumes nothing that the scenario did not set.')


class ProblemsPanel(QWidget):
    """What went wrong: errors of the build and of the simulation apart from the tests that failed."""

    # A line was activated: its data, as given to set_problems.
    activated = Signal(object)
    TITLES = ('Build and simulation errors', 'Test failures', 'Run history files')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = QLabel()
        self.list = QTreeWidget()
        self.list.setHeaderHidden(True)
        self.list.setUniformRowHeights(True)
        self.list.setAccessibleName('Problems')
        self.list.itemActivated.connect(self._activate)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.addWidget(self.hint)
        layout.addWidget(self.list)
        self.count = 0
        self.set_problems((), ())

    def set_problems(self, errors, failures, files=(), note=''):
        """errors, failures and files are (text, data); note says what is left out, and is not counted."""
        self.list.clear()
        self.count = len(errors) + len(failures) + len(files)
        for title, lines in zip(self.TITLES, (errors, failures, files)):
            if not lines:
                continue
            top = QTreeWidgetItem(self.list, [f'{title} ({len(lines)})'])
            font = top.font(0)
            font.setWeight(theme.STRONG)
            top.setFont(0, font)
            for text, data in lines:
                item = QTreeWidgetItem(top, [text])
                item.setToolTip(0, text)
                item.setData(0, Qt.ItemDataRole.UserRole, data)
            top.setExpanded(True)
        said = 'Double-click or press Enter to go to a line.' if self.count else \
            '' if note else 'No problem is known.'
        self.hint.setText(' '.join(filter(None, (note, said))))

    def lines(self, title):
        """The texts of one group."""
        for index in range(self.list.topLevelItemCount()):
            top = self.list.topLevelItem(index)
            if top.text(0).startswith(title):
                return [top.child(row).text(0) for row in range(top.childCount())]
        return []

    def _activate(self, item, _):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data is not None:
            self.activated.emit(data)


class HistoryPanel(QWidget):
    """The recorded results of a project, to be opened again."""

    opened = Signal(object)
    # A folder of tests keeps its results in its own list; they are not recorded here.
    SCOPE_NOTE = 'Single runs only: results of a whole test folder are in Tests and its report.'

    def __init__(self, parent=None):
        super().__init__(parent)
        self.hint = QLabel()
        self.hint.setWordWrap(True)
        self.list = QTreeWidget()
        self.list.setRootIsDecorated(False)
        self.list.setHeaderLabels(['Recorded', 'Scenario', 'Verdict', 'SHA-256'])
        self.list.setUniformRowHeights(True)
        self.list.setAccessibleName('Run history')
        self.list.header().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemActivated.connect(
            lambda item, _: self.opened.emit(item.data(0, Qt.ItemDataRole.UserRole)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.addWidget(self.hint)
        layout.addWidget(self.list)
        self.set_entries([])

    def set_entries(self, entries, problems=(), plot_only=False):
        """problems say what of the recorded results cannot be used."""
        self.list.clear()
        for entry in entries:
            verdict = PLOT_ONLY if plot_only and entry['verdict'] in COMPARED else entry['verdict']
            item = QTreeWidgetItem(self.list, [entry['time'], Path(entry['scenario']).name, verdict,
                                               entry['sha256'][:12]])
            item.setData(0, Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(1, entry['scenario'])
            item.setToolTip(3, entry['sha256'])
        usual = 'Double-click or press Enter to open a recorded result; nothing is run again.' if entries \
            else 'Nothing is recorded yet.' if not problems else ''
        more = f'\n{len(problems) - 3} more in Problems.' if len(problems) > 3 else ''
        self.hint.setText('\n'.join(problems[:3]) + more if problems else f'{usual} {self.SCOPE_NOTE}')
        theme.set_tone(self.hint, 'bad' if problems else '')


class ErrorColors(QSyntaxHighlighter):
    """Mark the lines that name a problem."""

    # Plot only, a display mode: no line is marked as a success. The text stays as the engine wrote it.
    plot_only = False

    def highlightBlock(self, text):
        style = QTextCharFormat()
        if (BUILD_ERROR.search(text) or ARXML_PROBLEM.search(text)
                or text.startswith(('FAIL', 'ERROR', 'CHANGED')) or re.search(r'\bFAIL\b expect|ms FAIL ', text)):
            style.setForeground(theme.qcolor('bad'))
            style.setFontWeight(QFont.Weight.DemiBold)
        elif not self.plot_only and (text in ('PASS', 'UNCHANGED') or text.startswith('UNCHANGED:')):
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
        self.setFont(theme.code_font())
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
