"""Values at the cursor for the signals of the scope, and the runnables and calls of that tick."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from studio.model import CHANGE, MISMATCH, number_text


HEADERS = ('Signal', 'Raw', 'Physical', 'Text', 'Expected', 'Baseline', 'Logged', 'At B', 'B - A')
SIGNAL, RAW, PHYSICAL, TEXT, EXPECTED, BASELINE, LOGGED, AT_B, DELTA = range(len(HEADERS))
# The least width of the signal names; with many value columns the table scrolls instead of cutting them away.
NAME_WIDTH = 110
MISMATCH_COLOR, CHANGE_COLOR = QColor('#fbdcd7'), QColor('#fdeccb')


def table(headers, stretch=0):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().setVisible(False)
    widget.verticalHeader().setDefaultSectionSize(21)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setWordWrap(False)
    header = widget.horizontalHeader()
    header.setMinimumSectionSize(34)
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    header.setHighlightSections(False)
    return widget


def fill(widget, row, column, text, *, align_right=False, color=None, tooltip=None, foreground=None):
    """Set one cell, reusing its item so that moving the cursor stays fast."""
    item = widget.item(row, column)
    if item is None:
        item = QTableWidgetItem()
        widget.setItem(row, column, item)
    item.setText(text)
    item.setTextAlignment((Qt.AlignmentFlag.AlignRight if align_right else Qt.AlignmentFlag.AlignLeft)
                          | Qt.AlignmentFlag.AlignVCenter)
    item.setBackground(QBrush(color) if color else QBrush())
    item.setForeground(QBrush(QColor(foreground)) if foreground else QBrush())
    item.setToolTip(text if tooltip is None else tooltip)
    return item


class ValuesPanel(QWidget):
    picked = Signal(str)
    # A row of the runnables was clicked: instance and runnable.
    runnable_picked = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.values = table(HEADERS)
        self.title = QLabel('Values at the cursor')
        self.runnables = table(('Order', 'Component', 'Runnable', 'ms'), stretch=2)
        self.calls = table(('Call', 'Count', 'Status', 'Arguments'), stretch=0)
        self.run_title = QLabel('Runnables of this tick, in order')
        self.call_title = QLabel('Calls of this tick')
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self.values)
        for label, widget in ((self.run_title, self.runnables), (self.call_title, self.calls)):
            box = QWidget()
            layout = QVBoxLayout(box)
            layout.setContentsMargins(0, 4, 0, 0)
            layout.setSpacing(2)
            layout.addWidget(label)
            layout.addWidget(widget)
            splitter.addWidget(box)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 1)
        splitter.setSizes([260, 150, 90])
        splitter.setChildrenCollapsible(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(3)
        layout.addWidget(self.title)
        layout.addWidget(splitter, 1)
        self.keys = []
        self.values.cellClicked.connect(lambda row, _: self.picked.emit(self.keys[row]))
        self.runnables.cellClicked.connect(
            lambda row, _: self.runnable_picked.emit(*(self.runnables.item(row, column).text() for column in (1, 2))))
        self.clear()

    def _size_names(self):
        header = self.values.horizontalHeader()
        others = 0
        for column in range(1, len(HEADERS)):
            if not self.values.isColumnHidden(column):
                others += max(self.values.sizeHintForColumn(column), header.sectionSizeHint(column))
        if self.values.viewport().width() - others >= NAME_WIDTH:
            header.setSectionResizeMode(SIGNAL, QHeaderView.ResizeMode.Stretch)
        else:
            header.setSectionResizeMode(SIGNAL, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(SIGNAL, NAME_WIDTH)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._size_names()

    def clear(self):
        self.keys = []
        for widget in (self.values, self.runnables, self.calls):
            widget.setRowCount(0)
        for column in (TEXT, EXPECTED, BASELINE, LOGGED, AT_B, DELTA):
            self.values.setColumnHidden(column, True)
        self.title.setText('Values at the cursor')
        self.run_title.setText('Runnables of this tick, in order')
        self.call_title.setText('Calls of this tick')

    def update_values(self, scope):
        run = scope.run_data
        if run is None:
            self.clear()
            return
        columns = scope.shown_columns()
        colors = {key: color for lane in scope.lanes for key, color in lane.colors.items()}
        self.keys = [column.key for column in columns]
        tick, other = scope.cursor, scope.second
        unit = 'physical' if scope.physical else 'raw'
        self.title.setText(f'Values at {run.time_ms(tick)} ms; expected, baseline and logged are {unit}')
        self.values.setRowCount(len(columns))
        shown = {TEXT: False, EXPECTED: False, BASELINE: False, LOGGED: False,
                 AT_B: other is not None, DELTA: other is not None}
        for row, column in enumerate(columns):
            sample = run.sample(column, tick)

            def converted(value):
                if value is None or scope.physical or not column.scaled:
                    return value
                n0, n1, d0 = map(float, column.scaling)
                return (value * d0 - n0) / n1

            def actual(sample_):
                return sample_.physical if scope.physical else sample_.raw

            name = column.label + (f' [{column.unit}]' if column.unit else '')
            fill(self.values, row, SIGNAL, name, foreground=colors.get(column.key),
                 tooltip=f'{column.name}' + (f'\nwritten by {column.writer}' if column.writer else ''))
            mark = next((color for kind, color in ((MISMATCH, MISMATCH_COLOR), (CHANGE, CHANGE_COLOR))
                         if tick in run.marked_ticks(column, kind)), None)
            missing = 'no value' if sample.raw is None and column.kind != 'logged' else ''
            digits = 9 if column.is_float else 10
            fill(self.values, row, RAW, missing or number_text(sample.raw, digits), align_right=True,
                 color=mark if not scope.physical else None)
            fill(self.values, row, PHYSICAL, missing or number_text(sample.physical), align_right=True, color=mark)
            fill(self.values, row, TEXT, sample.text)
            for index, value in ((EXPECTED, converted(sample.expected)), (BASELINE, converted(sample.baseline)),
                                 (LOGGED, converted(sample.logged))):
                text = number_text(value)
                if text and column.enum and float(value).is_integer() and int(value) in column.enum:
                    text = f'{text} {column.enum[int(value)]}'
                tooltip = None
                if index == LOGGED and sample.logged_ms is not None:
                    tooltip = f'{text}, last sample at {number_text(sample.logged_ms)} ms'
                fill(self.values, row, index, text, align_right=True, tooltip=tooltip)
                shown[index] |= bool(text) or bool(
                    {EXPECTED: run.expected, BASELINE: run.baseline, LOGGED: run.logged}[index](column) is not None)
            shown[TEXT] |= bool(column.enum)
            if other is not None:
                second = run.sample(column, other)
                value = actual(second)
                fill(self.values, row, AT_B, second.text or number_text(value), align_right=True)
                first = actual(sample)
                delta = None if value is None or first is None else value - first
                fill(self.values, row, DELTA, number_text(delta), align_right=True)
        for index, visible in shown.items():
            self.values.setColumnHidden(index, not visible)
        self._size_names()

        runnables = run.runnables(tick)
        self.runnables.setRowCount(len(runnables))
        for row, (instance, name, period) in enumerate(runnables):
            fill(self.runnables, row, 0, str(row + 1), align_right=True)
            fill(self.runnables, row, 1, instance)
            fill(self.runnables, row, 2, name)
            fill(self.runnables, row, 3, 'init' if period is None else str(period), align_right=True)
        self.run_title.setText(f'Runnables of tick {tick}, in order' if runnables
                               else f'No runnable ran in tick {tick}')
        calls = run.calls(tick)
        self.calls.setRowCount(len(calls))
        for row, call in enumerate(calls):
            arguments = ', '.join(f'{name} {direction}={value}' for name, direction, value in call.arguments)
            instance, _, operation = call.endpoint.partition('.')
            fill(self.calls, row, 0, f'{instance}: {operation}', tooltip=f'{call.endpoint} -> {call.service}')
            fill(self.calls, row, 1, str(call.count), align_right=True)
            fill(self.calls, row, 2, str(call.status), align_right=True)
            fill(self.calls, row, 3, arguments)
        self.call_title.setText('Calls of this tick (last call of each)' if calls else 'No calls in this tick')
