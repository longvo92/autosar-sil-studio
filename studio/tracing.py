"""The fault trace on the screen: one row of components per step of the way, all on one time axis with one cursor."""
import math

from PySide6.QtCore import QLineF, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QLabel, QScrollArea, QToolTip, QVBoxLayout, QWidget

import numpy as np

from studio import theme
from studio.model import CHANGE, decimate, spans
from studio.trace import CLEAN, GIVEN, LATE, LOOP, OPEN, PASSED, SEEN, STARTS
from studio.values import converted, enum_text


RIGHT = 16
# (smallest, largest, share of the width) of the names of the components and of the signals.
STAGE_WIDTH, NAME_WIDTH = (184, 220, 0.26), (130, 200, 0.24)
HEAD, ROW, FLAG_ROW, PAD = 28, 64, 46, 8
RAIL = 22
# state: (words, tone)
WORDS = {STARTS: ('Starts here', 'bad'), SEEN: ('First seen here', 'bad'), LOOP: ('Part of a loop', 'bad'),
         PASSED: ('Got a wrong value', 'bad'), CLEAN: ('Matches so far', 'ok'), OPEN: ('Not compared', 'warn'), LATE: ('Differs later', 'change'),
         GIVEN: ('Set by the scenario', 'soft')}


def nice_step(width, pixels, least=90):
    """A round distance in ms between two labels of the time axis."""
    wanted = max(width * least / max(pixels, 1), 1)
    power = 10 ** math.floor(math.log10(wanted))
    return next(factor * power for factor in (1, 2, 5, 10) if factor * power >= wanted)


class Board(QWidget):
    """Draws the stages. A click on a component or a signal selects it, one in the plot moves the cursor."""

    component_picked = Signal(object)
    picked = Signal(str)

    def __init__(self, scope, parent=None):
        super().__init__(parent)
        self.scope, self.trace, self.is_flag = scope, None, None
        # [(rectangle, stage)] and [(rectangle, column)] of what is drawn.
        self.stages, self.rows = [], []
        self._down = self._held = None
        # The name under the mouse, which a click would choose; None over the curves.
        self.pointed = None
        self.setMouseTracking(True)

    def set_trace(self, trace, is_flag):
        self.trace, self.is_flag = trace, is_flag
        self.arrange()

    def arrange(self):
        """Give every stage and row its place; free height goes to the rows."""
        self.stages, self.rows, self.pointed = [], [], None
        stages = self.trace.stages if self.trace else []
        heights = [[FLAG_ROW if self.is_flag(column) else ROW for column in stage.columns] for stage in stages]
        needed = HEAD + sum(max(sum(rows), 74) + 2 * PAD for rows in heights)
        self.setMinimumHeight(needed)
        extra = min(max((self.height() - needed) / max(sum(map(len, heights)), 1), 0), 46)
        top = float(HEAD)
        for stage, rows in zip(stages, heights):
            height = max(sum(rows) + extra * len(rows), 74) + 2 * PAD
            self.stages.append((QRectF(0, top, self.stage_width, height), stage))
            place = top + PAD
            for column, row in zip(stage.columns, rows):
                self.rows.append((QRectF(self.stage_width, place, self.width() - self.stage_width - RIGHT, row + extra), column))
                place += row + extra
            top += height
        self.update()

    def sizeHint(self):
        return QSize(500, max(self.minimumHeight(), 200))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.arrange()

    def _share(self, limits):
        low, high, share = limits
        return round(min(max(self.width() * share, low), high))

    @property
    def stage_width(self):
        return self._share(STAGE_WIDTH)

    @property
    def name_width(self):
        return self._share(NAME_WIDTH)

    # -- time ---------------------------------------------------------------------------

    @property
    def left(self):
        return self.stage_width + self.name_width

    @property
    def plot_width(self):
        return max(self.width() - self.left - RIGHT, 1)

    def x_of(self, ms):
        low, high = self.scope.x_range
        return self.left + (ms - low) / (high - low) * self.plot_width

    def time_at(self, x):
        low, high = self.scope.x_range
        return low + (x - self.left) / self.plot_width * (high - low)

    # -- drawing ------------------------------------------------------------------------

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(event.rect(), theme.qcolor('base'))
        if self.trace is None or not self.trace.stages:
            return
        run, clip = self.trace.run, QRectF(self.left, 0, self.plot_width, self.height())
        low, high = self.scope.x_range
        step = nice_step(high - low, self.plot_width)
        painter.setPen(theme.qcolor('soft'))
        painter.drawText(QRectF(RAIL + 24, 0, 100, HEAD), Qt.AlignmentFlag.AlignVCenter, 'time, ms')
        self._grid(painter, low, high, step, labels=True)
        if self.pointed is not None:
            painter.fillRect(self.pointed, theme.qcolor('hover'))
        selected = self.scope.current
        for rectangle, stage in self.stages:
            self._stage(painter, rectangle, stage)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.qcolor('field'))
        for rectangle, _ in self.rows:
            painter.drawRoundedRect(QRectF(self.left, rectangle.top() + 2, self.plot_width, rectangle.height() - 4), 5, 5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        self._grid(painter, low, high, step, labels=False)
        for rectangle, column in self.rows:
            if column.key == selected:
                painter.fillRect(QRectF(rectangle.left(), rectangle.top(), self.name_width, rectangle.height()),
                                 theme.qcolor('selected'))
            painter.save()
            painter.setClipRect(clip)
            self._curve(painter, rectangle, column)
            painter.restore()
            self._name(painter, rectangle, column)
        for tick, role in ((self.scope.cursor, 'cursor'), (self.scope.second, 'cursor_b')):
            x = None if tick is None else self.x_of(run.time_ms(tick))
            if x is not None and self.left <= x <= self.left + self.plot_width:
                pen = self.pen(role, self.scope.cursor_width)
                if role == 'cursor_b':
                    pen.setStyle(Qt.PenStyle.DashLine)
                painter.setPen(pen)
                painter.drawLine(QPointF(x, HEAD - 4), QPointF(x, self.height()))

    def _grid(self, painter, low, high, step, labels):
        """The labels of the time axis, or its lines, which the rows cover until they are drawn again."""
        for number in range(math.ceil(low / step), math.floor(high / step) + 1):
            x = self.x_of(number * step)
            if labels:
                painter.setPen(theme.qcolor('soft'))
                if x < self.width() - 40:
                    painter.drawText(QRectF(x + 3, 0, 90, HEAD), Qt.AlignmentFlag.AlignVCenter, f'{number * step:.10g}')
            else:
                painter.setPen(theme.qcolor('line'))
                painter.drawLine(QPointF(x, HEAD - 6), QPointF(x, self.height()))

    def _stage(self, painter, rectangle, stage):
        words, tone = WORDS[stage.state]
        first, last = stage is self.trace.stages[0], stage is self.trace.stages[-1]
        middle = rectangle.top() + 24
        painter.setPen(theme.qcolor('line'))
        painter.drawLine(QPointF(0, rectangle.bottom()), QPointF(self.width(), rectangle.bottom()))
        above = 'line' if stage.state != PASSED else 'bad'
        below = 'bad' if stage.state in (STARTS, SEEN, LOOP, PASSED) else 'line'
        if not first:
            painter.setPen(QPen(theme.qcolor(above), 3))
            painter.drawLine(QPointF(RAIL, rectangle.top()), QPointF(RAIL, middle))
        if not last:
            painter.setPen(QPen(theme.qcolor(below), 3))
            painter.drawLine(QPointF(RAIL, middle), QPointF(RAIL, rectangle.bottom()))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(theme.qcolor(tone), 3))
        painter.setBrush(theme.qcolor(tone if stage.state in (STARTS, SEEN, LOOP) else 'base'))
        painter.drawEllipse(QPointF(RAIL, middle), 6.5, 6.5)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        font, bold = self.font(), self.font()
        bold.setWeight(theme.STRONG)
        bold.setPointSize(font.pointSize() + 1)
        place = QRectF(RAIL + 24, middle - 12, self.stage_width - RAIL - 32, 20)
        lines = [(stage.instance or 'Scenario inputs', bold, 'text'), (words, font, tone)]
        if stage.tick is not None:
            lines.append((f'from {self.trace.run.time_ms(stage.tick)} ms', font, 'soft'))
        if stage.more:
            lines.append((f'{stage.more} more signal{"s" if stage.more > 1 else ""}', font, 'soft'))
        for text, style, color in lines:
            painter.setFont(style)
            painter.setPen(theme.qcolor(color))
            painter.drawText(place, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideMiddle, int(place.width())))
            place.translate(0, 18)
        painter.setFont(font)

    def value_font(self, text, width):
        """The font of values, or the narrower one of the window where it would cut the expected value."""
        font = theme.code_font()
        return font if QFontMetrics(font).horizontalAdvance(text) <= width else self.font()

    def _name(self, painter, rectangle, column):
        run, tick, physical = self.trace.run, self.scope.cursor, self.scope.physical
        sample = run.sample(column, tick)
        value = sample.physical if physical else sample.raw
        text = 'no value' if value is None else enum_text(column, value) + (
            f' {column.unit}' if column.unit and physical else '')
        wrong = tick in run.marked_ticks(column, self.trace.kind)
        if wrong:
            other = sample.baseline if self.trace.kind == CHANGE else sample.expected
            other = enum_text(column, converted(column, other, physical))
            if self.trace.kind != CHANGE:
                other = run.wanted_text(column, tick, other, physical, tolerance=False)
            if other:
                text += f', {"before" if self.trace.kind == CHANGE else "expected"} {other}'
        place = QRectF(rectangle.left() + 8, rectangle.top() + 2, self.name_width - 14, 18)
        font, bold = self.value_font(text, place.width()), theme.code_font(strong=True)
        for line, style, color in ((column.label, bold, 'text'), (text, font, 'bad' if wrong else 'soft')):
            painter.setFont(style)
            painter.setPen(theme.qcolor(color))
            painter.drawText(place, Qt.AlignmentFlag.AlignVCenter, painter.fontMetrics().elidedText(
                line, Qt.TextElideMode.ElideMiddle, int(place.width())))
            place.translate(0, 18)
        painter.setFont(font)

    def _curve(self, painter, rectangle, column):
        run, physical = self.trace.run, self.scope.physical
        low, high = self.scope.x_range
        area = rectangle.adjusted(0, 5, 0, -5)
        change = self.trace.kind == CHANGE
        marked = run.marked_ticks(column, self.trace.kind)
        shade = theme.qcolor('shade_change' if change else 'shade_bad', 34)
        for start, end in spans(marked) * run.tick_ms:
            if end > low and start < high:
                left, right = self.x_of(max(start, low)), self.x_of(min(end, high))
                painter.fillRect(QRectF(left, rectangle.top() + 2, max(right - left, 1.5), rectangle.height() - 4), shade)
        actual = run.series(column, physical)
        other = run.baseline(column, physical) if self.trace.kind == CHANGE else run.expected(column, physical)
        start = max(int(low // run.tick_ms) - 1, 0)
        stop = min(int(math.ceil(high / run.tick_ms)) + 1, run.ticks)
        values = [data[np.isfinite(data)] for data in (actual, other) if data is not None]
        values = np.concatenate(values) if values else np.empty(0)
        if not len(values):
            return
        bottom, top = float(values.min()), float(values.max())
        if self.is_flag(column):
            bottom, top = min(bottom, 0), max(top, 1)
        if bottom == top:
            bottom, top = bottom - 1, top + 1
        bins = int(self.plot_width * self.devicePixelRatioF() * (stop - start) * run.tick_ms / (high - low)) + 2
        # The colors of the scope: one line where nothing differs, the wrong value and the wanted one where it does.
        wrong = np.zeros(run.ticks, dtype=bool)
        wrong[marked] = True
        lines = [(actual, 'trace', self.scope.line_width)]
        if actual is not None:
            lines.append((np.where(wrong, actual, np.nan), 'changed' if change else 'wrong', self.scope.line_width))
        if other is not None:
            differs = wrong if change or actual is None else other != actual
            lines.append((np.where(differs, other, np.nan), 'baseline' if change else 'wanted', self.scope.thin_width))
        for data, role, width in lines:
            if data is None:
                continue
            ticks, points = decimate(data, start, stop, bins)
            painter.setPen(self.pen(role, width))
            x = self.left + (ticks * run.tick_ms - low) / (high - low) * self.plot_width
            y = area.bottom() - (points - bottom) / (top - bottom) * area.height()
            # A gap, such as a tick without a check, ends one line and starts the next.
            valid = np.isfinite(y)
            for first, last in spans(np.flatnonzero(valid)):
                # Single lines: Qt strokes a wide polyline of many points far too slowly.
                points = [QPointF(*point) for point in zip(x[first:last].tolist(), y[first:last].tolist())]
                painter.drawLines([QLineF(*pair) for pair in zip(points, points[1:])])

    @staticmethod
    def pen(role, width):
        """A pen whose width is in pixels of the screen, as in the scope."""
        pen = QPen(theme.qcolor(role), width)
        pen.setCosmetic(True)
        return pen

    # -- the mouse ----------------------------------------------------------------------

    def row_at(self, position):
        return next((column for rectangle, column in self.rows if rectangle.contains(position)), None)

    def target_at(self, position):
        """The area of the signal or component that a click at a position chooses, or None."""
        if position.x() >= self.left:
            return None
        for rectangle, _ in self.rows:
            if rectangle.contains(position):
                return QRectF(rectangle.left(), rectangle.top(), self.name_width, rectangle.height())
        # A line of the next stage lies on the edge.
        return next((rectangle.adjusted(0, 1, 0, -1) for rectangle, _ in self.stages if rectangle.contains(position)), None)

    def cursor_at(self, position):
        """The cursor ('a' or 'b') that a drag at a position takes hold of, or None."""
        if self.trace is None or position.x() < self.left:
            return None
        low, high = self.scope.x_range
        return self.scope.cursor_near(self.time_at(position.x()), self.scope.GRAB * (high - low) / self.plot_width)

    def _point(self, area):
        if area != self.pointed:
            self.pointed = area
            self.update()

    def leaveEvent(self, event):
        super().leaveEvent(event)
        self._point(None)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.trace is not None:
            at = event.position()
            # The cursor that a drag moves; None moves the shown time.
            self._held = self.cursor_at(at)
            self._down = at, self.scope.x_range, False

    def mouseMoveEvent(self, event):
        position = event.position()
        if self._down is None:
            self._point(self.target_at(position))
            self.setCursor(Qt.CursorShape.SizeHorCursor if self.cursor_at(position) else Qt.CursorShape.ArrowCursor)
            return
        start, (low, high), moved = self._down
        if start.x() >= self.left and (moved or abs(position.x() - start.x()) > 4):
            self._down = start, (low, high), True
            if self._held:
                # Beyond the edge the cursor would leave the view, and with it the reach of the mouse.
                self.scope.drag_cursor(self._held, min(max(self.time_at(position.x()), low), high), moving=True)
                return
            shift = (start.x() - position.x()) / self.plot_width * (high - low)
            self.scope.set_x_range(low + shift, high + shift)

    def mouseReleaseEvent(self, event):
        if self._down is None:
            return
        (start, _, moved), self._down = self._down, None
        if moved:
            if self._held and start.x() >= self.left:
                low, high = self.scope.x_range
                self.scope.drag_cursor(self._held, min(max(self.time_at(event.position().x()), low), high))
            return
        if start.x() >= self.left:
            second = event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
            self.scope.drag_cursor('b' if second else 'a', self.time_at(start.x()))
            return
        column = self.row_at(start)
        if column is not None:
            self.picked.emit(column.key)
            return
        stage = next((stage for rectangle, stage in self.stages if rectangle.contains(start)), None)
        if stage is not None:
            self.component_picked.emit(stage.instance)

    def wheelEvent(self, event):
        # As in the scope: over the names the wheel scrolls, over the curves it zooms.
        if self.trace is None or event.position().x() < self.left:
            event.ignore()
            return
        event.accept()
        self.scope.zoom_at(self.time_at(event.position().x()), 0.8 ** (event.angleDelta().y() / 120))

    def event(self, event):
        if event.type() == event.Type.ToolTip:
            column = self.row_at(QPointF(event.pos()))
            if column is not None and event.pos().x() < self.left:
                QToolTip.showText(event.globalPos(), column.name, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(event)


class TraceView(QWidget):
    def __init__(self, scope, parent=None):
        super().__init__(parent)
        self.sentence = QLabel()
        self.sentence.setWordWrap(True)
        self.sentence.setContentsMargins(12, 8, 12, 8)
        self.sentence.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.sentence.font()
        font.setPointSize(theme.HEADING)
        self.sentence.setFont(font)
        self.board = Board(scope)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.board)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.sentence)
        layout.addWidget(self.scroll, 1)

    @property
    def trace(self):
        return self.board.trace

    def set_trace(self, trace, is_flag=None):
        self.board.set_trace(trace, is_flag)
        self.sentence.setText(trace.sentence().replace('_', '_\u200b') if trace else '')

    def holds(self, key):
        """Whether a signal is drawn."""
        return any(column.key == key for _, column in self.board.rows)
