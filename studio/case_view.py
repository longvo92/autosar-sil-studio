"""A test case to read: a line per value that is set or expected, in words, with a search."""
from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialogButtonBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
                               QTableView)

from sil_casetable import EXPECT, SET, case_lines, head_lines
from studio import theme
from studio.dialogs import Dialog


HEADERS = ('Time, ms', '', 'Signal', 'Value', 'Before / when', 'Comment')
TIME, KIND, NAME, VALUE, WHEN, COMMENT = range(len(HEADERS))
WORDS = {SET: 'Set', EXPECT: 'Expect', '': ''}


class CaseLines(QAbstractTableModel):
    """The lines that a search leaves; the time and the comment stand in the first line of a step only."""

    def __init__(self, spec, parent=None):
        super().__init__(parent)
        self.every = case_lines(spec)
        self.lines = self.every

    def search(self, text, part=None):
        words = text.lower().split()
        self.beginResetModel()
        self.lines = [line for line in self.every if part in (None, line[2])
                      and all(word in f'{line[3]} {line[4]} {line[6]}'.lower() for word in words)]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.lines)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return HEADERS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, column = index.row(), index.column()
        number, time, part, name, value, when, comment = self.lines[row]
        first = row == 0 or self.lines[row - 1][0] != number
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            if role == Qt.ItemDataRole.ToolTipRole and column == TIME:
                return f'Step {number}'
            return (str(time) if first else '', WORDS[part], name, value, when, comment if first else '')[column]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            return (Qt.AlignmentFlag.AlignRight if column in (TIME, VALUE) else Qt.AlignmentFlag.AlignLeft) \
                | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole:
            return theme.qcolor(part) if column == KIND and part else theme.qcolor('soft') if column == WHEN else None
        if role == Qt.ItemDataRole.BackgroundRole and number % 2 == 0:
            return theme.qcolor('cell_set')
        return None


class CaseView(Dialog):
    """It changes nothing and stays open beside the main window."""

    export_wanted = Signal()

    def __init__(self, name, spec, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle(f'{name} - Test case')
        self.resize(980, 640)
        self.lines = CaseLines(spec, self)
        layout = self.body(name)
        head = head_lines(spec)
        self.head = QLabel('\n'.join(head))
        self.head.setTextFormat(Qt.TextFormat.PlainText)
        self.head.setWordWrap(True)
        self.head.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.head.setVisible(bool(head))
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search signals, values and comments')
        self.search.setClearButtonEnabled(True)
        self.kind = QComboBox()
        for text, part in (('Set and expect', None), ('Set only', SET), ('Expect only', EXPECT)):
            self.kind.addItem(text, part)
        self.count = QLabel()
        theme.set_tone(self.count, 'soft')
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        row.addWidget(self.search, 1)
        row.addWidget(self.kind)
        row.addWidget(self.count)
        self.view = QTableView()
        self.view.setModel(self.lines)
        self.view.setFont(theme.code_font())
        self.view.setAccessibleName('Steps of the test case')
        self.view.setWordWrap(False)
        self.view.setShowGrid(False)
        self.view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.view.verticalHeader().hide()
        self.view.verticalHeader().setDefaultSectionSize(self.view.fontMetrics().height() + 9)
        header = self.view.horizontalHeader()
        header.setFont(self.font())
        metrics = self.view.fontMetrics()
        for column, (least, most) in {TIME: (80, 120), KIND: (70, 90), NAME: (160, 380), VALUE: (90, 220),
                                      WHEN: (120, 340)}.items():
            # Of a converted log the first lines have to do.
            longest = max((metrics.horizontalAdvance(self.lines.index(line, column).data() or '')
                           for line in range(min(self.lines.rowCount(), 500))), default=0)
            self.view.setColumnWidth(column, min(max(longest + 24, least), most))
        header.setSectionResizeMode(COMMENT, QHeaderView.ResizeMode.Stretch)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.export_button = buttons.addButton('Export...', QDialogButtonBox.ButtonRole.ActionRole)
        self.export_button.clicked.connect(self.export_wanted.emit)
        for button in buttons.buttons():
            button.setAutoDefault(False)
        buttons.rejected.connect(self.close)
        layout.addWidget(self.head)
        layout.addLayout(row)
        layout.addWidget(self.view, 1)
        layout.addWidget(buttons)
        self.search.textChanged.connect(self._search)
        self.kind.currentIndexChanged.connect(self._search)
        self._search()
        self.search.setFocus()

    def _search(self, *_):
        self.lines.search(self.search.text(), self.kind.currentData())
        steps = len({line[0] for line in self.lines.lines})
        self.count.setText(f'{steps} step{"" if steps == 1 else "s"}, {self.lines.rowCount()} lines')
