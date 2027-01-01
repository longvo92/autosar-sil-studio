"""What changed in a tick: one line per recorded value that differs from the tick before, and nothing else.

The values are those at the end of the two ticks. They are read from the result when a tick is shown.
"""
from PySide6.QtCore import QAbstractTableModel, Qt, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QTableView, QToolButton,
                               QVBoxLayout, QWidget)

from studio import theme
from studio.model import CHANGE, MISMATCH
from studio.values import tick_text
from studio.verdict import ElidedLabel, hold_width


MISSING = '\u2014'
HEADERS = ('Signal', 'Written by', 'Tick before', 'This tick')
NAME, WRITER, BEFORE, NOW = range(len(HEADERS))
# The two values stand side by side near the name, however wide the window is.
WIDTHS = (340, 190, 150, 150)
EXTERNAL = 'external input'


def in_order(run, tick, columns):
    """Inputs from outside first, then by the order in which the writing components ran, so that causes stand above
    what follows from them. Components that the schedule of the tick does not name come last."""
    ran = list(dict.fromkeys(instance for instance, _, _ in run.runnables(tick)))
    place = {None: -1, **{instance: index for index, instance in enumerate(ran)}}
    return sorted(columns, key=lambda column: place.get(column.writer, len(ran)))


class ChangedValues(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.tick, self.physical, self.columns = None, 0, True, []

    def show_columns(self, run, tick, physical, columns):
        self.beginResetModel()
        self.run_data, self.tick, self.physical, self.columns = run, tick, physical, columns
        self.endResetModel()

    def rowCount(self, parent=None):
        return 0 if parent is not None and parent.isValid() else len(self.columns)

    def columnCount(self, parent=None):
        return len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation != Qt.Orientation.Horizontal:
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole:
            side = Qt.AlignmentFlag.AlignRight if section in (BEFORE, NOW) else Qt.AlignmentFlag.AlignLeft
            return side | Qt.AlignmentFlag.AlignVCenter
        return None

    def _text(self, column, section):
        if section == NAME:
            return column.label + (f' [{column.unit}]' if column.unit and self.physical else '')
        if section == WRITER:
            return column.writer or (EXTERNAL if column.kind == 'signal' else MISSING)
        return tick_text(self.run_data, column, self.tick - (section == BEFORE), self.physical)

    @staticmethod
    def tone(run, tick, column):
        return 'bad' if tick in run.marked_ticks(column, MISMATCH) else \
            'change' if tick in run.marked_ticks(column, CHANGE) else None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        column, section = self.columns[index.row()], index.column()
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return self._text(column, section)
        if role == Qt.ItemDataRole.TextAlignmentRole and section in (BEFORE, NOW):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ForegroundRole:
            tone = 'soft' if section in (BEFORE, WRITER) else self.tone(self.run_data, self.tick, column) if section == NOW else None
            return QBrush(theme.qcolor(tone)) if tone else None
        if role == Qt.ItemDataRole.BackgroundRole and section == NOW:
            tone = self.tone(self.run_data, self.tick, column)
            return QBrush(theme.qcolor(f'{tone}_back')) if tone else None
        return None


class ChangesTable(QTableView):
    # Left and Right walk through the ticks; the lines have no cells to walk through.
    step = Signal(int)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Both values stay in sight in a narrow window.
        room = min(self.viewport().width() / sum(WIDTHS), 1)
        for section, width in enumerate(WIDTHS):
            self.setColumnWidth(section, int(width * room))

    def keyPressEvent(self, event):
        way = {Qt.Key.Key_Left: -1, Qt.Key.Key_Right: 1}.get(Qt.Key(event.key()))
        if way is None or event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            super().keyPressEvent(event)
        else:
            self.step.emit(way)


class Changes(QWidget):
    # A line was chosen, or opened with a double click: the key of its column.
    picked = Signal(str)
    opened = Signal(str)
    step = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.tick, self.physical, self.current, self.changed = None, 0, True, None, []
        self.title, self.ran = QLabel(), ElidedLabel()
        theme.set_tone(self.ran, 'soft')
        self.search = QLineEdit()
        self.search.setPlaceholderText('Filter')
        self.search.setAccessibleName('Filter the changed signals')
        self.search.setToolTip('Show only signals or components with this text')
        self.search.setClearButtonEnabled(True)
        self.search.setMaximumWidth(240)
        self.search.textChanged.connect(lambda _: self._fill())
        # What goes on inside a component is for the debugger; a wrong value inside is shown all the same.
        self.internal = QCheckBox('Internal')
        self.internal.setToolTip('Also list the values that stay inside a component (inter-runnable variables)')
        self.internal.toggled.connect(lambda _: self._fill())
        self.debug_button = QToolButton()
        self.debug_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.model = ChangedValues(self)
        self.table = ChangesTable()
        self.table.setModel(self.model)
        self.table.setFont(theme.code_font())
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setShowGrid(False)
        # Always there, so that the lines do not move when a tick has more of them than fit.
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(26)
        header = self.table.horizontalHeader()
        header.setHighlightSections(False)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setAccessibleName('Values that changed in this tick')
        self.table.setToolTip('Double click: the curve of the signal. Left and Right: one tick back or on')
        self.table.selectionModel().currentRowChanged.connect(self._chosen)
        self.table.doubleClicked.connect(lambda index: self.opened.emit(self.model.columns[index.row()].key))
        self.table.step.connect(self.step)
        # Over the table, which stays: nothing may move while the cursor goes over a tick without a change.
        self.empty = QLabel(self.table)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        place = QVBoxLayout(self.table)
        place.addWidget(self.empty)
        theme.set_tone(self.empty, 'soft')
        top = QHBoxLayout()
        top.setSpacing(theme.GAP)
        top.addWidget(self.title)
        top.addWidget(self.ran, 1)
        top.addWidget(self.internal)
        top.addWidget(self.search)
        top.addWidget(self.debug_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, 0)
        layout.setSpacing(theme.GAP)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        self._syncing = False

    def show_tick(self, run, tick, physical, current):
        """The changes from the tick before to this one; current is the key of the selected column, or None."""
        self.run_data, self.tick, self.physical, self.current = run, tick, physical, current
        self.changed = in_order(run, tick, run.changed(tick)) if run is not None else []
        if run is not None:
            ran = ', '.join(f'{instance}.{name}' for instance, name, _ in run.runnables(tick))
            self.ran.set_text(f'Ran: {ran or "nothing"}')
        self._fill()

    def _fill(self):
        wanted = self.search.text().strip().casefold()
        offered = self.changed if self.internal.isChecked() else [
            column for column in self.changed if column.kind != 'irv' or self.model.tone(self.run_data, self.tick, column)]
        if self.run_data is not None:
            last = self.run_data.time_ms(self.run_data.ticks - 1)
            hold_width(self.title, f'{last} \u2192 {last} ms: 9999 changed (+999 internal)')
            time, hidden = self.run_data.time_ms(self.tick), len(self.changed) - len(offered)
            self.title.setText(f'{self.run_data.time_ms(self.tick - 1)} \u2192 {time} ms: {len(offered)} changed'
                               + (f' (+{hidden} internal)' if hidden else '') if self.tick else f'{time} ms: first tick')
        shown = [column for column in offered
                 if wanted in column.name.casefold() or wanted in (column.writer or EXTERNAL).casefold()]
        self._syncing = True
        self.model.show_columns(self.run_data, self.tick, self.physical, shown)
        row = next((row for row, column in enumerate(shown) if column.key == self.current), None)
        if row is not None:
            self.table.selectRow(row)
        self._syncing = False
        self.empty.setText('' if self.run_data is None or shown else
                           'There is no tick before the first one' if not self.tick else
                           'No changed value fits the filter' if offered else
                           'Only values inside the components changed' if self.changed else
                           'Nothing changed in this tick')

    def _chosen(self, current, _previous):
        if not self._syncing and current.isValid():
            self.current = self.model.columns[current.row()].key
            self.picked.emit(self.current)
