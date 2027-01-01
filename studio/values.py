"""The tables of the inspector: the values of all shown signals, and the runnables and calls of a tick."""
from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QPalette
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QHeaderView, QLabel, QLayout, QPushButton, QSizePolicy, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

from studio import theme
from studio.model import CHANGE, MISMATCH, number_text, physical_values
from studio.names import shorten


HEADERS = ('Raw', 'Physical', 'Text', 'Expected', 'Baseline', 'Logged', 'At B', 'A - B', 'Min', 'Max')
RAW, PHYSICAL, TEXT, EXPECTED, BASELINE, LOGGED, AT_B, DELTA, MIN, MAX = range(len(HEADERS))
MISMATCH_COLOR, CHANGE_COLOR = 'bad_back', 'change_back'
ROW_HEIGHT = 22
# The space on each side of the text of a cell.
PAD = 6


def table(headers, stretch=0, kind=QTableWidget):
    widget = kind(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.verticalHeader().setVisible(False)
    widget.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setWordWrap(False)
    header = widget.horizontalHeader()
    header.setMinimumSectionSize(34)
    header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
    header.setSectionResizeMode(stretch, QHeaderView.ResizeMode.Stretch)
    header.setHighlightSections(False)
    header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return widget


def fill(widget, row, column, text, *, align_right=False, color=None, tooltip=None, foreground=None):
    """Set one cell, reusing its item so that moving the cursor stays fast; the colors are names of the theme."""
    item = widget.item(row, column)
    if item is None:
        item = QTableWidgetItem()
        widget.setItem(row, column, item)
    # Every change of a cell makes the table measure and paint again, and most cells keep their value as the cursor moves.
    look = (align_right, color and theme.qcolor(color).rgba(), foreground and theme.qcolor(foreground).rgba(), tooltip)
    if item.text() == text and getattr(item, 'look', None) == look:
        return item
    item.look = look
    item.setText(text)
    item.setTextAlignment((Qt.AlignmentFlag.AlignRight if align_right else Qt.AlignmentFlag.AlignLeft)
                          | Qt.AlignmentFlag.AlignVCenter)
    item.setBackground(QBrush(theme.qcolor(color)) if color else QBrush())
    item.setForeground(QBrush(theme.qcolor(foreground)) if foreground else QBrush())
    item.setToolTip(text if tooltip is None else tooltip)
    return item


def converted(column, value, physical):
    """A physical value of the result file in the units that are shown."""
    if value is None or physical or not column.scaled:
        return value
    n0, n1, d0 = map(float, column.scaling)
    return (value * d0 - n0) / n1


def enum_text(column, value):
    """A number as it is read: with the text of its enumeration, a boolean as its text alone."""
    if value is None:
        return ''
    text = number_text(value, 9 if column.is_float else 10)
    if column.enum and float(value).is_integer() and int(value) in column.enum:
        name = column.enum[int(value)]
        return name if column.type == 'boolean' else f'{name} ({text})'
    return text


def tick_text(run, column, tick, physical):
    """The value of a column at the end of a tick as text."""
    if column.kind == 'logged':
        sample = run.sample(column, tick)
        value, text = converted(column, sample.logged, physical), sample.text
    else:
        raw = run.raw_at(column, tick)
        text = run.text(column, raw)
        value = raw if raw is None or not physical else float(physical_values(column.scaling, float(raw)))
    return 'no value' if value is None else text or number_text(value, 9 if column.is_float else 10)


class Wrapped(QStyledItemDelegate):
    """A value that is wider than its column goes on in the next line; it is never cut."""

    def paint(self, painter, option, index):
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        text, option.text = option.text, ''
        style = option.widget.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, painter, option.widget)
        selected = option.state & QStyle.StateFlag.State_Selected
        painter.save()
        painter.setFont(option.font)
        painter.setPen(option.palette.color(QPalette.ColorRole.HighlightedText if selected
                                            else QPalette.ColorRole.Text))
        painter.drawText(option.rect.adjusted(PAD, 0, -PAD, 0),
                         int(option.displayAlignment) | Qt.TextFlag.TextWrapAnywhere, text)
        painter.restore()


def capped(need, room):
    """Give every column what it needs; where that is too much, only the widest ones give way."""
    widths, left = {}, room
    for position, column in enumerate(sorted(need, key=need.get)):
        widths[column] = min(need[column], max(left // (len(need) - position), 1))
        left -= widths[column]
    return widths


def line(label):
    """A label that stays as high as its text; the height that is left belongs to the tables."""
    label.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
    return label


def keep_low(layout):
    """Make a widget no higher than its lines and rows, so that its parent gives free height to who can use it."""
    layout.setSizeConstraint(QLayout.SizeConstraint.SetMaximumSize)


class FitTable(QTableWidget):
    """A table that never scrolls sideways. The flexible columns hold names: they take what the values leave, at least
    least pixels each, and cut the names in the middle. Values that still do not fit go on in the next line.

    It is at most as high as its rows, asks for preferred of them and keeps lowest of them in view. It does not get
    lower again until other things are listed, so that the widgets around it stand still while the cursor moves.
    """

    # Enter on a row.
    entered = Signal(int)

    def __init__(self, headers, flexible=(), least=0, preferred=6, lowest=3, wrapped=(), parent=None):
        super().__init__(0, len(headers), parent)
        self.setHorizontalHeaderLabels(headers)
        self.setFont(theme.code_font())
        self.horizontalHeader().setFont(QApplication.font())
        self.flexible, self.least = tuple(flexible), least
        # Columns that are never cut, not even a name or a cell that spans the columns after it.
        self.wrapped = tuple(wrapped)
        self.preferred, self.lowest = preferred, lowest
        # {row: full name} of the rows whose first cell shows a name, shortened so that they can be told apart.
        self.names, self._shortened = {}, None
        # The widest of every column so far, so that the columns stand still while the cursor moves.
        self._widest, self._tallest, self._fitting = {}, 0, False
        self._wrapped = Wrapped(self)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
        self.verticalHeader().setMinimumSectionSize(ROW_HEIGHT)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.setWordWrap(False)
        header = self.horizontalHeader()
        header.setMinimumSectionSize(1)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setHighlightSections(False)

    def reset_widths(self):
        """Forget the widths and the height, because other things are listed now."""
        self._widest, self._tallest = {}, 0
        self.scrollToTop()

    def reserve(self, column, text):
        """Keep the width that a text will need, although no cell holds it yet."""
        width = self.fontMetrics().horizontalAdvance(text) + 2 * PAD + 1
        self._widest[column] = max(width, self._widest.get(column, 0))

    def fit(self):
        """Size the columns and rows to what they hold now."""
        if self._fitting:
            return
        self._fitting = True
        metrics, header = self.fontMetrics(), self.horizontalHeader()
        columns = [column for column in range(self.columnCount()) if not self.isColumnHidden(column)]
        need = {}
        for column in columns:
            if column in self.flexible:
                continue
            width = header.sectionSizeHint(column)
            for row in range(self.rowCount()):
                item, widget = self.item(row, column), self.cellWidget(row, column)
                if widget is not None:
                    width = max(width, widget.sizeHint().width() + 2)
                elif item is not None and self.columnSpan(row, column) == 1:
                    width = max(width, metrics.horizontalAdvance(item.text()) + 2 * PAD + 1)
            need[column] = self._widest[column] = max(width, self._widest.get(column, 0))
        available = self.viewport().width()
        flexible = [column for column in self.flexible if column in columns]
        widths = capped(need, available - self.least * len(flexible))
        rest = max(available - sum(widths.values()), 0)
        shares = flexible or list(widths)
        for position, column in enumerate(shares):
            share = rest // len(shares) + (position < rest % len(shares))
            widths[column] = widths.get(column, 0) + share
        for column, width in widths.items():
            header.resizeSection(column, width)
        self._shorten(widths, metrics)
        narrow = [column for column in need if widths[column] < need[column]]
        narrow += [column for column in self.wrapped if column not in narrow]
        for column in range(self.columnCount()):
            self.setItemDelegateForColumn(column, self._wrapped if column in narrow else None)
        for row in range(self.rowCount()):
            height = ROW_HEIGHT
            for column in narrow:
                item, span = self.item(row, column), self.columnSpan(row, column)
                if item is not None and (span == 1 or column in self.wrapped):
                    room = sum(widths.get(column + offset, 0) for offset in range(span))
                    area = QRect(0, 0, max(room - 2 * PAD, 1), 100000)
                    height = max(height, metrics.boundingRect(area, Qt.TextFlag.TextWrapAnywhere,
                                                              item.text()).height() + 4)
            self.setRowHeight(row, height)
        self._limit_height()
        self._fitting = False

    def set_names(self, names):
        self.names, self._shortened = dict(names), None

    def _shorten(self, widths, metrics):
        if not self.names:
            return
        rows = list(self.names)
        width = sum(widths.get(column, 0) for column in range(self.columnSpan(rows[0], 0))) - 2 * PAD
        if width == self._shortened:
            return
        self._shortened = width
        for row, text in zip(rows, shorten(list(self.names.values()), width, metrics.horizontalAdvance)):
            item = self.item(row, 0)
            if item is not None:
                item.setText(text)

    def _header_height(self):
        header = self.horizontalHeader()
        return 0 if header.isHidden() else header.sizeHint().height()

    def _limit_height(self):
        """No higher than the rows, so that a short table leaves no empty box."""
        content = sum(self.rowHeight(row) for row in range(self.rowCount()))
        self._tallest = max(self._tallest, content + self._header_height() + 2 * self.frameWidth())
        self.setMaximumHeight(self._tallest)
        self.setMinimumHeight(min(self._tallest, self.lowest * ROW_HEIGHT + self._header_height()))
        self.updateGeometry()

    def sizeHint(self):
        return QSize(super().sizeHint().width(),
                     min(self._tallest, self.preferred * ROW_HEIGHT + self._header_height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.currentRow() >= 0:
            self.entered.emit(self.currentRow())
        else:
            super().keyPressEvent(event)


class AllValues(QWidget):
    """The values at the cursor of every signal of the scope: a line with the name, a line with its values."""

    picked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.title = line(QLabel('Values at the cursor'))
        self.title.setWordWrap(True)
        self.table = FitTable(HEADERS)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.title)
        layout.addWidget(self.table, 1)
        keep_low(layout)
        self.keys, self._listed = [], None
        self.table.cellClicked.connect(lambda row, _: self._pick(row))
        self.table.entered.connect(self._pick)

    def _pick(self, row):
        self.picked.emit(self.keys[row // 2])

    def clear(self):
        self.keys, self._listed = [], None
        self.table.clearSpans()
        self.table.setRowCount(0)
        self.table.set_names({})
        self.table.reset_widths()

    def update_values(self, scope):
        run = scope.run_data
        if run is None:
            self.clear()
            return
        columns = scope.shown_columns()
        colors = {key: color for lane in scope.lanes for key, color in lane.colors.items()}
        tick, other = scope.cursor, scope.second
        listed = [column.key for column in columns], scope.physical, other is None
        rebuilt = listed != self._listed
        if rebuilt:
            self.clear()
            self._listed = listed
            self.table.setRowCount(2 * len(columns))
            for position in range(len(columns)):
                self.table.setSpan(2 * position, 0, 1, len(HEADERS))
        self.keys = listed[0]
        unit = 'physical' if scope.physical else 'raw'
        span = 'in the shown time' if other is None else 'between the cursors'
        self.title.setText(f'Values at {run.time_ms(tick)} ms; expected, baseline and logged are {unit}; '
                           f'min and max {span}')
        shown = {TEXT: False, EXPECTED: False, BASELINE: False, LOGGED: False,
                 AT_B: other is not None, DELTA: other is not None}
        for position, column in enumerate(columns):
            sample = run.sample(column, tick)
            if rebuilt:
                name = column.label + (f' [{column.unit}]' if column.unit else '')
                fill(self.table, 2 * position, 0, name, foreground=colors.get(column.key),
                     tooltip=f'{column.name}' + (f'\nwritten by {column.writer}' if column.writer else ''))
            row = 2 * position + 1
            mark = next((color for kind, color in ((MISMATCH, MISMATCH_COLOR), (CHANGE, CHANGE_COLOR))
                         if tick in run.marked_ticks(column, kind)), None)
            missing = 'no value' if sample.raw is None and column.kind != 'logged' else ''
            digits = 9 if column.is_float else 10
            fill(self.table, row, RAW, missing or number_text(sample.raw, digits), align_right=True,
                 color=mark if not scope.physical else None)
            fill(self.table, row, PHYSICAL, missing or number_text(sample.physical), align_right=True, color=mark)
            fill(self.table, row, TEXT, sample.text)
            for index, value, series in ((EXPECTED, sample.expected, run.expected),
                                         (BASELINE, sample.baseline, run.baseline),
                                         (LOGGED, sample.logged, run.logged)):
                value = converted(column, value, scope.physical)
                text = number_text(value)
                if value is not None and column.enum and float(value).is_integer() and int(value) in column.enum:
                    text = f'{text} {column.enum[int(value)]}'
                if index == EXPECTED:
                    text = run.wanted_text(column, tick, text, scope.physical)
                tooltip = text if index == EXPECTED else None
                if index == LOGGED and sample.logged_ms is not None:
                    tooltip = f'{text}, last sample at {number_text(sample.logged_ms)} ms'
                fill(self.table, row, index, text, align_right=True, tooltip=tooltip)
                shown[index] |= bool(text) or series(column) is not None
            shown[TEXT] |= bool(column.enum)
            if other is not None:
                second = run.sample(column, other)
                value = second.physical if scope.physical else second.raw
                fill(self.table, row, AT_B, second.text or number_text(value), align_right=True)
                first = sample.physical if scope.physical else sample.raw
                delta = None if value is None or first is None else first - value
                fill(self.table, row, DELTA, number_text(delta), align_right=True)
        for index, visible in shown.items():
            self.table.setColumnHidden(index, not visible)
        if rebuilt:
            self.table.set_names({2 * position: self.table.item(2 * position, 0).text()
                                  for position in range(len(columns))})
        self.update_extremes(scope)

    def update_extremes(self, scope):
        """The smallest and largest value of every signal between the cursors, or in the shown time."""
        run, columns = scope.run_data, scope.shown_columns()
        if run is None or [column.key for column in columns] != self.keys:
            return
        low, high = scope.x_range if scope.second is None else \
            sorted((run.time_ms(scope.cursor), run.time_ms(scope.second)))
        for position, column in enumerate(columns):
            found = run.extremes(column, low, high, scope.physical) or (None, None)
            for index, value in zip((MIN, MAX), found):
                fill(self.table, 2 * position + 1, index, number_text(value), align_right=True)
        self.table.fit()


class TickTables(QWidget):
    """The runnables that ran in the tick of the cursor, each with a button to debug it, and the calls of the tick."""

    # The name of a runnable for --debug.
    debug = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_title = line(QLabel('Runnables of this tick, in order'))
        self.reason = line(QLabel())
        self.reason.setWordWrap(True)
        theme.set_tone(self.reason, 'warn')
        self.reason.hide()
        self.runnables = FitTable(('#', 'Component', 'Runnable', 'ms', ''), flexible=(1, 2), least=70, preferred=4,
                                  lowest=2)
        self.call_title = line(QLabel('Calls of this tick'))
        # A call has a line for its name and one below, over all columns, with an argument on each line.
        self.calls = FitTable(('Call', 'Count', 'Status'), flexible=(0,), least=120, preferred=4, lowest=1,
                              wrapped=(0,))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        for widget, stretch in ((self.run_title, 0), (self.reason, 0), (self.runnables, 3), (self.call_title, 0),
                                (self.calls, 1)):
            layout.addWidget(widget, stretch)
        keep_low(layout)
        self.blocked = None

    def set_blocked(self, reason):
        """reason says why nothing can be debugged now, or is None."""
        self.blocked = reason
        self.reason.setVisible(reason is not None and self.runnables.rowCount() > 0)
        self.reason.setText(f'Debug is not available: {reason}.' if reason else '')
        for row in range(self.runnables.rowCount()):
            self._offer(self.runnables.cellWidget(row, 4))

    def _offer(self, button):
        button.setEnabled(self.blocked is None)
        button.setToolTip('Stop in VS Code at the first RTE access of this runnable' if self.blocked is None
                          else f'Not available: {self.blocked}.')

    def clear(self):
        for widget in (self.runnables, self.calls):
            widget.setRowCount(0)
            widget.reset_widths()

    def _button(self, row):
        button = QPushButton('Debug')
        button.setAutoDefault(False)
        button.clicked.connect(lambda: self.debug.emit(
            'runnable:{}.{}'.format(*(self.runnables.item(row, column).text() for column in (1, 2)))))
        self.runnables.setCellWidget(row, 4, button)

    def update_tick(self, run, tick):
        runnables = run.runnables(tick)
        self.runnables.setRowCount(len(runnables))
        for row, (instance, name, period) in enumerate(runnables):
            fill(self.runnables, row, 0, str(row + 1), align_right=True)
            fill(self.runnables, row, 1, instance)
            fill(self.runnables, row, 2, name)
            fill(self.runnables, row, 3, 'init' if period is None else str(period), align_right=True)
            if self.runnables.cellWidget(row, 4) is None:
                self._button(row)
        self.set_blocked(self.blocked)
        self.run_title.setText(f'Runnables of tick {tick}, in order' if runnables
                               else f'No runnable ran in tick {tick}')
        self.runnables.fit()
        calls = run.calls(tick)
        self.calls.clearSpans()
        self.calls.setRowCount(sum(2 if call.arguments else 1 for call in calls))
        row = 0
        for call in calls:
            instance, _, operation = call.endpoint.partition('.')
            fill(self.calls, row, 0, f'{instance}: {operation}', tooltip=f'{call.endpoint} -> {call.service}')
            fill(self.calls, row, 1, str(call.count), align_right=True)
            fill(self.calls, row, 2, str(call.status), align_right=True)
            row += 1
            if call.arguments:
                arguments = '\n'.join(f'{name} {direction}={value}' for name, direction, value in call.arguments)
                self.calls.setSpan(row, 0, 1, 3)
                fill(self.calls, row, 0, arguments, foreground='soft')
                row += 1
        self.call_title.setText('Calls of this tick (last call of each)' if calls else 'No calls in this tick')
        # Kept for a composition with services, so that it does not come and go with the cursor.
        self.calls.setVisible(any(service['clients'] for service in run.composition['services']))
        self.calls.fit()
