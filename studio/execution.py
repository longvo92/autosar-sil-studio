"""The execution trace: one row per tick with the runnables that ran, in order, and the recorded samples of signals.

The rows are read from the result when they are shown, so that a long run costs no more than a short one.
"""
from PySide6.QtCore import QAbstractTableModel, Qt, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QLabel, QTableView, QVBoxLayout, QWidget

from studio import theme
from studio.model import CHANGE, MISMATCH
from studio.values import converted, enum_text


MISSING = '\u2014'
FIXED = ('Time (ms)', 'Tick', 'Runnables, in order')


class Samples(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.columns, self.current, self.physical = None, [], None, True

    def show_run(self, run, columns, current, physical):
        """current is the column whose expected value and baseline are shown beside it, or None."""
        self.beginResetModel()
        self.run_data, self.columns, self.current, self.physical = run, list(columns), current, physical
        self.wanted = []
        if run is not None and current is not None:
            if run.expected(current) is not None or run.limits(current) is not None:
                self.wanted.append('Expected')
            if run.baseline(current) is not None:
                self.wanted.append('Baseline')
        self.endResetModel()

    def rowCount(self, parent=None):
        return 0 if self.run_data is None or parent is not None and parent.isValid() else self.run_data.ticks

    def columnCount(self, parent=None):
        return len(FIXED) + len(self.columns) + len(self.wanted if self.run_data is not None else ())

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal or role != Qt.ItemDataRole.DisplayRole:
            return None
        if section < len(FIXED):
            return FIXED[section]
        index = section - len(FIXED)
        if index < len(self.columns):
            column = self.columns[index]
            unit = f' [{column.unit}]' if column.unit and self.physical else ''
            return column.label + unit
        return f'{self.wanted[index - len(self.columns)]} {self.current.label}'

    def _text(self, row, section):
        run = self.run_data
        if section == 0:
            return str(run.time_ms(row))
        if section == 1:
            return str(row)
        if section == 2:
            return ', '.join(f'{instance}.{name}' for instance, name, _ in run.runnables(row)) or MISSING
        index = section - len(FIXED)
        if index < len(self.columns):
            column = self.columns[index]
            sample = run.sample(column, row)
            if column.kind == 'logged':
                value = converted(column, sample.logged, self.physical)
            else:
                value = sample.physical if self.physical else sample.raw
            return sample.text or enum_text(column, value) or MISSING
        column = self.current
        sample = run.sample(column, row)
        if self.wanted[index - len(self.columns)] == 'Expected':
            wanted = enum_text(column, converted(column, sample.expected, self.physical))
            return run.wanted_text(column, row, wanted, self.physical) or MISSING
        return enum_text(column, converted(column, sample.baseline, self.physical)) or MISSING

    def _tone(self, row, column):
        return 'bad' if row in self.run_data.marked_ticks(column, MISMATCH) else \
            'change' if row in self.run_data.marked_ticks(column, CHANGE) else None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if self.run_data is None or not index.isValid():
            return None
        row, section = index.row(), index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self._text(row, section)
        position = section - len(FIXED)
        if 0 <= position < len(self.columns):
            if role == Qt.ItemDataRole.ForegroundRole:
                tone = self._tone(row, self.columns[position])
                return QBrush(theme.qcolor(tone)) if tone else None
            if role == Qt.ItemDataRole.BackgroundRole:
                tone = self._tone(row, self.columns[position])
                return QBrush(theme.qcolor(f'{tone}_back')) if tone else None
        if role == Qt.ItemDataRole.TextAlignmentRole and section != 2:
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        return None


class Execution(QWidget):
    # A row was chosen: its tick.
    picked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title = QLabel('Execution trace: runnables and recorded samples of every tick')
        theme.set_tone(self.title, 'soft')
        self.model = Samples(self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setFont(theme.code_font())
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(22)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setHighlightSections(False)
        self.table.setAccessibleName('Execution trace')
        self.table.selectionModel().currentRowChanged.connect(self._chosen)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.TIGHT, theme.GAP, 0)
        layout.setSpacing(theme.TIGHT)
        layout.addWidget(self.title)
        layout.addWidget(self.table, 1)
        self._syncing = False

    def show_run(self, run, columns, current, physical, tick):
        self._syncing = True
        self.model.show_run(run, columns, current, physical)
        if run is not None:
            for section, width in ((0, 80), (1, 60), (2, 240)):
                self.table.setColumnWidth(section, width)
        self._syncing = False
        self.sync(tick)

    def sync(self, tick):
        """Mark the row of the cursor."""
        if self.model.run_data is None or self.table.currentIndex().row() == tick:
            return
        self._syncing = True
        self.table.selectRow(tick)
        self.table.scrollTo(self.model.index(tick, 0), QAbstractItemView.ScrollHint.PositionAtCenter)
        self._syncing = False

    def _chosen(self, current, _previous):
        if not self._syncing and current.isValid():
            self.picked.emit(current.row())
