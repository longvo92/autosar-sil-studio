"""Signal watch: chosen signals with their value at the cursor beside what was wanted of them.

A dash stands for every value that the result does not have, so that nothing missing looks like a value that was
checked.
"""
import json

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QLabel, QTableWidget, QToolButton, QVBoxLayout, QWidget

from studio import theme
from studio.model import CHANGE, MISMATCH
from studio.scope import KEYS_MIME
from studio.values import PAD, converted, enum_text, fill, table


HEADERS = ('Signal', 'Actual', 'Expected', 'Baseline', 'Unit')
ACTUAL, EXPECTED, BASELINE, UNIT = range(1, len(HEADERS))
MISSING = '\u2014'


class WatchTable(QTableWidget):
    """Delete removes the selected signal."""

    removed = Signal(int)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.currentRow() >= 0:
            self.removed.emit(self.currentRow())
        else:
            super().keyPressEvent(event)


class Watch(QWidget):
    # A row was chosen: its column key.
    selected = Signal(str)
    # The actions of a signal are asked for: its column key and the global position.
    menu_wanted = Signal(str, QPoint)
    # The signals or the collapsed state changed.
    changed = Signal()
    detach_wanted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.pins, self.run_data, self.tick, self.physical = [], None, 0, True
        self.detach_button, self.collapse_button = QToolButton(), QToolButton()
        self.collapse_button.clicked.connect(lambda: self.set_collapsed(not self.collapsed))
        self.detach_button.clicked.connect(self.detach_wanted.emit)
        self.table = table(HEADERS, kind=WatchTable)
        # What the widths are for, and the widest of every column so far: the columns stand still while the cursor moves.
        self._listed, self._widest = None, {}
        for column in range(1, len(HEADERS)):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        self.table.setAcceptDrops(False)
        self.table.viewport().setAcceptDrops(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._menu)
        self.table.cellClicked.connect(lambda row, _: self._choose(row))
        self.table.removed.connect(lambda row: self.remove(self.pins[row]))
        self.table.setAccessibleName('Signal watch')
        self.hint = QLabel(f'Drag signals here, or use Add to Watch. Delete removes one. {MISSING} means no value.')
        self.hint.setWordWrap(True)
        theme.set_tone(self.hint, 'soft')
        head = QHBoxLayout()
        head.addStretch(1)
        head.addWidget(self.detach_button)
        head.addWidget(self.collapse_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.TIGHT, theme.GAP, theme.TIGHT)
        layout.setSpacing(theme.TIGHT)
        layout.addLayout(head)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.hint)
        layout.addStretch(0)
        self.collapsed = False
        self.setAcceptDrops(True)
        self.set_floating(False)
        self.set_collapsed(False)
        self._fill()

    # -- the signals ------------------------------------------------------------------

    def set_pins(self, keys):
        self.pins = list(dict.fromkeys(keys))
        self._fill()
        self.changed.emit()

    def add(self, key):
        self.set_collapsed(False)
        if key not in self.pins:
            self.set_pins([*self.pins, key])

    def remove(self, key):
        if key in self.pins:
            self.set_pins([other for other in self.pins if other != key])

    def set_collapsed(self, collapsed):
        changed = collapsed != self.collapsed
        self.collapsed = collapsed
        self.collapse_button.setText('Expand' if collapsed else 'Collapse')
        self.collapse_button.setToolTip('Show the signals' if collapsed else 'Keep the title only')
        self.table.setVisible(not collapsed)
        self.hint.setVisible(not collapsed and not self.pins)
        # A collapsed watch gives its height to the inspector.
        self.layout().activate()
        self.setMaximumHeight(self.layout().sizeHint().height() if collapsed else 16777215)
        if changed:
            self.changed.emit()

    def set_floating(self, floating):
        self.detach_button.setText('Dock' if floating else 'Detach')
        self.detach_button.setToolTip('Put the watch back into the window' if floating
                                      else 'Move the watch into a window of its own, also onto another screen')

    # -- values -----------------------------------------------------------------------

    def show_run(self, run, tick=0, physical=True):
        self.run_data, self.tick, self.physical = run, tick, physical
        self._fill()

    def _fill(self):
        run = self.run_data
        self.table.setRowCount(len(self.pins))
        baseline = False
        for row, key in enumerate(self.pins):
            column = run.by_key.get(key) if run is not None else None
            cells = {ACTUAL: MISSING, EXPECTED: MISSING, BASELINE: MISSING, UNIT: ''}
            name = column.label if column is not None else key.partition(':')[2]
            tone, tooltip = None, 'No result is shown' if run is None else 'Not in the shown result'
            if column is not None:
                tick = min(self.tick, run.ticks - 1)
                sample = run.sample(column, tick)
                tooltip = column.name
                if column.kind == 'logged':
                    value = converted(column, sample.logged, self.physical)
                else:
                    value = sample.physical if self.physical else sample.raw
                cells[ACTUAL] = sample.text or enum_text(column, value) or MISSING
                wanted = enum_text(column, converted(column, sample.expected, self.physical))
                cells[EXPECTED] = run.wanted_text(column, tick, wanted, self.physical) or MISSING
                before = run.baseline(column)
                baseline |= before is not None
                cells[BASELINE] = enum_text(column, converted(column, sample.baseline, self.physical)) or MISSING
                cells[UNIT] = column.unit if self.physical else ''
                tone = 'bad' if tick in run.marked_ticks(column, MISMATCH) else \
                    'change' if tick in run.marked_ticks(column, CHANGE) else None
                if tone:
                    tooltip += '\nDiffers from ' + ('its expected value' if tone == 'bad' else 'the baseline')
            fill(self.table, row, 0, name, tooltip=tooltip)
            for index, text in cells.items():
                fill(self.table, row, index, text, align_right=index != UNIT,
                     foreground=tone if index == ACTUAL else None)
        self.table.setColumnHidden(BASELINE, not baseline)
        self._fit_columns()
        self.hint.setVisible(not self.collapsed and not self.pins)

    def _fit_columns(self):
        """Columns get wider for a longer value, but narrower only for other signals or another result."""
        listed = id(self.run_data), self.physical, tuple(self.pins)
        if listed != self._listed:
            self._listed, self._widest = listed, {}
        metrics, header = self.table.fontMetrics(), self.table.horizontalHeader()
        for column in range(1, len(HEADERS)):
            width = max([header.sectionSizeHint(column), self._widest.get(column, 0),
                         *(metrics.horizontalAdvance(self.table.item(row, column).text()) + 2 * PAD + 1
                           for row in range(self.table.rowCount()))])
            if width != self._widest.get(column):
                self._widest[column] = width
                header.resizeSection(column, width)

    # -- choosing and dropping --------------------------------------------------------

    def _choose(self, row):
        if 0 <= row < len(self.pins):
            self.selected.emit(self.pins[row])

    def _menu(self, position):
        row = self.table.rowAt(position.y())
        if 0 <= row < len(self.pins):
            self.menu_wanted.emit(self.pins[row], self.table.viewport().mapToGlobal(position))

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(KEYS_MIME):
            event.acceptProposedAction()
        else:
            event.ignore()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event):
        self.drop(event.mimeData())
        event.acceptProposedAction()

    def drop(self, data):
        if data.hasFormat(KEYS_MIME):
            self.set_collapsed(False)
            self.set_pins([*self.pins, *json.loads(bytes(data.data(KEYS_MIME)).decode())])
