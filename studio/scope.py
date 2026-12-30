"""The scope: one lane per signal with its own value axis, one time axis and two cursors, drawn with pyqtgraph."""
from contextlib import contextmanager
import json
import math

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QDrag, QFontMetrics, QKeySequence, QPainterPath, QPolygonF, QShortcut
from PySide6.QtWidgets import (QApplication, QButtonGroup, QComboBox, QHBoxLayout, QLabel, QMenu, QScrollArea, QSizePolicy, QSplitter,
                               QToolButton, QToolTip, QVBoxLayout, QWidget)

from studio import theme
from studio.connections import Connections
from studio.execution import Execution
from studio.overview import Overview
from studio.playback import Playback
from studio.model import CHANGE, MISMATCH, decimate, merge_spans, number_text, spans
from studio.trace import Trace
from studio.tracing import TraceView
from studio.values import converted, enum_text
from studio.verdict import ElidedLabel


KEYS_MIME = 'application/x-aswsil-keys'
LANE_MIME = 'application/x-aswsil-lane'
# What the middle of the window shows: the curves, the way of a difference, the neighbors of a component, or those
# above the execution trace.
SCOPE, TRACE, CONNECTIONS, OVERVIEW, EXECUTION = 'scope', 'trace', 'connections', 'overview', 'execution'
# The other views show the values of a dragged cursor in this interval.
FOLLOW_MS = 40
# A second cursor is set by a click with one of these.
SECOND_CURSOR = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier
# The part of the height that the system takes above the curves, in percent.
SYSTEM_SHARE = 54
AXIS_WIDTH = 96
RIGHT_MARGIN = 22
MIN_LANE_HEIGHT = 62
# A signal with two values needs less, and gets a smaller share of the free height.
MIN_FLAG_HEIGHT = 46
FLAG_SHARE, LANE_SHARE = 2, 5
# Widths of the curves and of the cursors in pixels of the screen. Whole numbers only: a line of 1.7 pixels is drawn with
# one pixel or with two, depending on where it lies, so that equal lines look different.
WIDTHS = (1, 2, 3, 4)
DEFAULT_WIDTH = 2
# Pixel distance within which a drag takes hold of a cursor.
GRAB = 6


class Spans(pg.GraphicsObject):
    """Ranges of time painted over the whole height of a lane, or as a strip, lift pixels above its bottom."""

    def __init__(self, brush, strip=0, lift=0):
        super().__init__()
        self.brush, self.strip, self.lift = brush, strip, lift
        self.pairs = np.empty((0, 2))

    def set_spans(self, pairs):
        self.pairs = np.asarray(pairs, dtype=float).reshape(-1, 2)
        self.update()

    def viewRangeChanged(self):
        self.prepareGeometryChange()
        self.update()

    def boundingRect(self):
        return self.viewRect() or QRectF()

    def paint(self, painter, *_):
        view = self.viewRect()
        if view is None or not len(self.pairs):
            return
        inside = self.pairs[(self.pairs[:, 1] > view.left()) & (self.pairs[:, 0] < view.right())]
        transform = painter.worldTransform()
        pixel = 1 / abs(transform.m11()) if transform.m11() else 0
        painter.save()
        painter.resetTransform()
        for start, end in merge_spans(inside, pixel):
            start, end = max(start, view.left()), min(end, view.right())
            area = transform.mapRect(QRectF(start, view.top(), end - start, view.height()))
            # A range shorter than a pixel stays visible.
            area.setWidth(max(area.width(), 1.5))
            if self.strip:
                area.moveBottom(area.bottom() - self.lift)
                area.setTop(area.bottom() - self.strip)
            painter.fillRect(area, self.brush)
        painter.restore()


class Between(pg.GraphicsObject):
    """The area between a value and the one that was wanted, so that the eye finds how far they are apart."""

    # With more points than this the lines cross each other so often that the area tells nothing. Filling it took longer
    # than all the rest of the scope.
    MOST = 1000

    def __init__(self, brush):
        super().__init__()
        self.brush, self.path = brush, QPainterPath()

    def set_lines(self, times, first, second):
        self.prepareGeometryChange()
        self.path = QPainterPath()
        both = np.flatnonzero(np.isfinite(first) & np.isfinite(second))
        for start, end in spans(both) if len(both) <= self.MOST else ():
            points = [*zip(times[start:end].tolist(), first[start:end].tolist()),
                      *zip(times[start:end][::-1].tolist(), second[start:end][::-1].tolist())]
            self.path.addPolygon(QPolygonF([QPointF(*point) for point in points]))
        self.path.setFillRule(Qt.FillRule.WindingFill)
        self.update()

    def boundingRect(self):
        return self.path.boundingRect()

    def paint(self, painter, *_):
        painter.fillPath(self.path, self.brush)


def only(data, chosen):
    """The values of the chosen ticks and NaN in the others; None if there is none of them."""
    chosen = chosen & np.isfinite(data)
    return np.where(chosen, data, np.nan) if chosen.any() else None


def alone(data):
    """The ticks whose value has none beside it: a line through it would be too short to be seen in a long run."""
    valid = np.isfinite(data)
    beside = np.zeros(len(valid), dtype=bool)
    beside[1:] |= valid[:-1]
    beside[:-1] |= valid[1:]
    return np.flatnonzero(valid & ~beside)


class TimeAxis(pg.AxisItem):
    def __init__(self):
        super().__init__('bottom')
        self.enableAutoSIPrefix(False)
        # The labels of the first and last tick may reach over the ends of the axis.
        self.setStyle(hideOverlappingLabels=24, tickFont=theme.code_font())

    def tickStrings(self, values, scale, spacing):
        return [f'{value:.10g}' for value in values]


class LaneAxis(pg.AxisItem):
    """The value axis of one lane: numbers, or the texts of an enumeration. Dragging it moves the lane."""

    def __init__(self, scope):
        super().__init__('left')
        self.scope, self.enum, self.index = scope, None, 0
        self.integers = False
        self.enableAutoSIPrefix(False)
        self.setWidth(AXIS_WIDTH)
        self.setStyle(tickTextOffset=4, hideOverlappingLabels=True, maxTickLevel=1, tickFont=theme.code_font())

    def tickValues(self, low, high, size):
        if not self.enum:
            levels = super().tickValues(low, high, size)
            return [(spacing, ticks) for spacing, ticks in levels if spacing >= 1] or levels if self.integers \
                else levels
        per_unit = size / (high - low) if high > low else 0
        chosen = []
        for value in sorted(self.enum):
            if low <= value <= high and (not chosen or (value - chosen[-1]) * per_unit >= 13):
                chosen.append(value)
        return [(1.0, chosen)]

    def tickStrings(self, values, scale, spacing):
        if not self.enum:
            return [f'{value:.10g}' if abs(value) < 1e7 else f'{value:.4g}' for value in values]
        metrics = QFontMetrics(theme.code_font())
        return [metrics.elidedText(self.enum.get(int(value), f'{value:g}'), Qt.TextElideMode.ElideRight,
                                   AXIS_WIDTH - 12) for value in values]

    def mouseDragEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not event.isStart():
            event.ignore()
            return
        event.accept()
        # Later, because the drop deletes the lanes, and with them the item that is handling this event.
        QTimer.singleShot(0, self.scope.view, lambda view=self.scope.view, index=self.index: view.drag_lane(index))

    def mouseClickEvent(self, event):
        # A place on the axis has no time, so a click there leaves the cursor alone; the menu is that of the lane.
        event.accept()
        view = self.linkedView()
        if event.button() == Qt.MouseButton.RightButton and view is not None:
            view.mouseClickEvent(event)

    def wheelEvent(self, event):
        # The wheel over the axis scrolls the lanes; over the plot it zooms.
        event.ignore()


class LaneViewBox(pg.ViewBox):
    """Mouse handling of one lane; the scope owns the time range and the cursors."""

    def __init__(self, scope):
        super().__init__(enableMenu=False)
        self.scope, self.lane, self._drag = scope, None, None
        self.setMouseEnabled(x=False, y=False)
        self.disableAutoRange()

    def _time(self, position):
        return self.mapSceneToView(position).x()

    def mouseClickEvent(self, event):
        event.accept()
        if self.lane is None:
            # The lane was replaced while the button was down.
            return
        if event.button() == Qt.MouseButton.LeftButton:
            second = event.modifiers() & SECOND_CURSOR
            self.scope.drag_cursor('b' if second else 'a', self._time(event.scenePos()))
        elif event.button() == Qt.MouseButton.RightButton:
            self.scope.lane_menu(self.lane, event.screenPos().toPoint())

    def mouseDragEvent(self, event, axis=None):
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        event.accept()
        scope = self.scope
        if self.lane is None:
            return
        if event.isStart():
            start = self._time(event.buttonDownScenePos())
            if scope.zoom_box.isChecked() or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._drag = 'box'
            else:
                self._drag = scope.cursor_near(start, self.viewPixelSize()[0] * GRAB) or 'pan'
        if self._drag == 'box':
            if event.isFinish():
                self.rbScaleBox.hide()
                first = self.mapSceneToView(event.buttonDownScenePos())
                last = self.mapSceneToView(event.scenePos())
                scope.zoom_box_to(self.lane, sorted((first.x(), last.x())), sorted((first.y(), last.y())))
            else:
                self.updateScaleBox(event.buttonDownPos(), event.pos())
        elif self._drag == 'pan':
            shift = self._time(event.lastScenePos()) - self._time(event.scenePos())
            scope.set_x_range(scope.x_range[0] + shift, scope.x_range[1] + shift)
        else:
            # Beyond the edge the cursor would leave the view, and with it the reach of the mouse.
            low, high = scope.x_range
            scope.drag_cursor(self._drag, min(max(self._time(event.scenePos()), low), high), moving=not event.isFinish())

    def hoverEvent(self, event):
        near = None if event.isExit() or self.lane is None else \
            self.scope.cursor_near(self._time(event.scenePos()), self.viewPixelSize()[0] * GRAB)
        # Only on the line of a cursor, which can be dragged.
        self.setCursor(Qt.CursorShape.SizeHorCursor if near else Qt.CursorShape.ArrowCursor)

    def wheelEvent(self, event, axis=None):
        event.accept()
        self.scope.zoom_at(self._time(event.scenePos()), 0.8 ** (event.delta() / 120))


def is_flag(column):
    return column.type == 'boolean' or bool(column.enum) and set(column.enum) <= {0, 1}


class Fixed(tuple):
    """A value range that the user has set for a lane: neither Fit nor the zoom box changes it."""


class ScopeView(pg.GraphicsLayoutWidget):
    """The lanes; signals from the list and lanes can be dropped onto them."""

    def __init__(self, scope):
        super().__init__()
        self.scope = scope
        self.setAcceptDrops(True)
        self.ci.setContentsMargins(0, 0, RIGHT_MARGIN, 0)
        self.ci.setSpacing(6)

    def viewportEvent(self, event):
        if event.type() != QEvent.Type.ToolTip:
            return super().viewportEvent(event)
        text = self.scope.value_text(self.mapToScene(event.pos()))
        if text:
            # The text belongs to this place only; a few pixels further there may be another value.
            QToolTip.showText(event.globalPos(), text, self.viewport(),
                              QRect(event.pos() - QPoint(2, 2), event.pos() + QPoint(2, 2)))
        else:
            QToolTip.hideText()
        return True

    def dragEnterEvent(self, event):
        # A lane is known by its position, which means nothing in another window.
        if event.mimeData().hasFormat(KEYS_MIME) or (event.mimeData().hasFormat(LANE_MIME)
                                                     and event.source() is self):
            event.acceptProposedAction()
        else:
            event.ignore()

    dragMoveEvent = dragEnterEvent

    def drag_lane(self, index):
        if QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            data = QMimeData()
            data.setData(LANE_MIME, str(index).encode())
            drag = QDrag(self)
            drag.setMimeData(data)
            drag.exec(Qt.DropAction.MoveAction)
        self.forget_buttons()

    def forget_buttons(self):
        """The drop takes the release of the button away from the scene, which would take the next click for the end of
        the drag and swallow it."""
        scene = self.scene()
        scene.dragButtons, scene.clickEvents = [], []
        scene.dragItem = scene.lastDrag = None

    def lane_at(self, position):
        point = self.mapToScene(position)
        return next((index for index, lane in enumerate(self.scope.lanes)
                     if lane.plot.sceneBoundingRect().contains(point)), None)

    def dropEvent(self, event):
        self.scope.drop(event.mimeData(), self.lane_at(event.position().toPoint()))
        event.acceptProposedAction()


class Lane:
    def __init__(self, scope, index, columns, y_range=None):
        self.columns = columns
        # A range chosen with the zoom box or Fit values, or a Fixed one; None fits the whole run.
        self.y_range = y_range
        self.axis = LaneAxis(scope)
        self.axis.index = index
        self.box = LaneViewBox(scope)
        self.box.lane = self
        bottom = pg.AxisItem('bottom')
        bottom.setStyle(showValues=False, tickLength=0)
        bottom.setHeight(1)
        self.plot = pg.PlotItem(viewBox=self.box, axisItems={'left': self.axis, 'bottom': bottom})
        self.plot.hideButtons()
        self.box.setBackgroundColor(theme.qcolor('field'))
        self.plot.showGrid(x=True, y=True, alpha=0.28)
        for axis in (self.axis, bottom):
            axis.setPen(theme.color('frame'))
            axis.setTextPen(theme.color('axis'))
        # The axes draw the grid; below the view box it stays behind the lines.
        self.axis.setZValue(-200)
        bottom.setZValue(-200)
        self.plot.setContentsMargins(0, 0, 0, 0)
        self.curves = []
        # The areas between actual and wanted values, with both of them.
        self.between = []
        self.scatters = []
        # Points of values that exist in single ticks only, such as the arguments of a call.
        self.dots = []
        self.cursors = []
        # What the lines stand for, and whether all signals are flags.
        self.keys, self.colors = [], {}
        self.flag = all(is_flag(column) for column in columns)
        self.legend, self.legend_text, self.notes, self.is_preview = None, '', [], False
        # The strips that tell where the values were compared and what came out.
        self.judged = {}

    @property
    def least_height(self):
        return MIN_FLAG_HEIGHT if self.flag else MIN_LANE_HEIGHT


class Scope(QWidget):
    GRAB = GRAB
    cursor_changed = Signal()
    # The user clicked one of the view buttons: its name.
    view_chosen = Signal(str)
    lanes_changed = Signal()
    column_picked = Signal(str)
    # Another range of time is shown.
    range_changed = Signal()
    # Another view is shown, however it was asked for: its name.
    view_shown = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data = None
        self.lanes = []
        # The signal that was only clicked: it has a lane of its own, the last one, until the next click or until it
        # is pinned. None if there is none.
        self.preview = None
        self.x_range = (0.0, 1.0)
        self.cursor, self.second = 0, None
        # While a cursor is dragged its line follows the mouse, and the other views follow in this interval.
        self._moving, self._untold = False, False
        self._telling = QTimer(self)
        self._telling.setSingleShot(True)
        self._telling.setInterval(FOLLOW_MS)
        self._telling.timeout.connect(self._tell_late)
        self.physical = True
        # The key of the selected signal, whose changes the buttons look for, or None.
        self.current = None
        # The open menu of a lane, or None.
        self._menu = None
        self.view = ScopeView(self)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.view)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        # Without lanes the plot area says how to get one; it still takes drops.
        self.empty = QLabel('No signal is plotted.\nCheck signals in the list on the left, or drag one here.',
                            self.scroll)
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        theme.set_tone(self.empty, 'soft')
        font = self.empty.font()
        font.setPointSize(theme.HEADING)
        self.empty.setFont(font)
        self.empty.hide()

        self.ruler = pg.PlotWidget(axisItems={'bottom': TimeAxis()}, enableMenu=False)
        self.ruler.setFixedHeight(34)
        self.ruler.setMouseEnabled(x=False, y=False)
        self.ruler.hideButtons()
        item = self.ruler.getPlotItem()
        item.setContentsMargins(0, 0, 0, 0)
        left = item.getAxis('left')
        left.setWidth(AXIS_WIDTH)
        left.setStyle(showValues=False, tickLength=0)
        left.setPen(pg.mkPen(None))
        item.getViewBox().setMaximumHeight(1)
        item.getViewBox().disableAutoRange()
        self.ruler_label = pg.TextItem('time, ms', color=theme.color('soft'), anchor=(0, 0))
        self.ruler_label.setParentItem(item)
        self.ruler_label.setPos(8, 10)
        # The time of the cursor, once for all lanes.
        self.time_label = pg.TextItem(anchor=(0.5, 0))
        self.time_label.setParentItem(item)
        self.time_label.setZValue(20)
        self.time_label.hide()

        self.fit_button = self._button('Fit', 'Show the whole run (F)', self.fit)
        self.fit_cursors_button = self._button('Fit cursors', 'Show the range between the cursors (C)',
                                               self.fit_cursors)
        # In a menu, because the bar has to leave room for the times of both cursors.
        menu = QMenu(self.fit_button)
        menu.setToolTipsVisible(True)
        for text, tip, action in (('Fit time', 'Show the whole time and keep the value ranges (T)', self.fit_time),
                                  ('Fit values', 'Fit the values to the shown time (V)', self.fit_values),
                                  ('Zoom box', 'Drag a rectangle to zoom (Z); Shift+drag does the same',
                                   lambda: self.zoom_box.toggle())):
            menu.addAction(text, action).setToolTip(tip)
        self.fit_button.setMenu(menu)
        self.fit_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.previous_button, self.next_button = (
            self._button(text, f'{text} of the selected signal ({keys})', lambda way=way: self.go_to_change(way))
            for text, keys, way in (('Previous change', 'Ctrl+Left', -1), ('Next change', 'Ctrl+Right', 1)))
        for button, arrow in ((self.previous_button, Qt.ArrowType.LeftArrow),
                              (self.next_button, Qt.ArrowType.RightArrow)):
            button.setArrowType(arrow)
        self.zoom_box = self._button('Zoom box', 'Drag a rectangle to zoom (Z); Shift+drag does the same', None, True)
        self.second_button = self._button('Cursor B', 'Second cursor for differences (B); Shift+click or Ctrl+click '
                                          'sets it', None, True)
        # What lies between the cursors, A minus B.
        self.measure = ElidedLabel()
        theme.set_tone(self.measure, 'soft')
        self.second_button.toggled.connect(self._toggle_second)
        # They are there only while they have something to do.
        self.zoom_box.toggled.connect(lambda _: self._offer_tools())
        self.units = QComboBox()
        self.units.addItems(['Physical', 'Raw'])
        self.units.setToolTip('Values in physical units or as the raw numbers of the code')
        self.units.currentIndexChanged.connect(lambda index: self.set_physical(index == 0))
        self.readout = QLabel()
        self.readout.setTextFormat(Qt.TextFormat.PlainText)
        self.readout.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        # Room for two lines, so that the second cursor moves nothing below.
        self.readout.setMinimumHeight(2 * self.readout.fontMetrics().lineSpacing())
        self.readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.difference_button = self._button('Go to difference', 'Show where the selected signal differs, in time and in '
                                              'value (D)', self.fit_difference)
        self.view_buttons, group = {}, QButtonGroup(self)
        switch = QHBoxLayout()
        switch.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, 0)
        switch.setSpacing(2)
        for name, text, tip in ((OVERVIEW, 'Overview', 'What was run, whether it still fits its files and what differs'),
                                (CONNECTIONS, 'System', 'Who writes the selected signal and who reads it, above the '
                                 'curves (Ctrl+2)'),
                                (SCOPE, 'Scope', 'The curves of the signals alone'),
                                (TRACE, 'Fault trace', 'Show the components from the start of the difference to the '
                                 'selected signal (G)'),
                                (EXECUTION, 'Execution', 'The system above the runnables and samples of every tick')):
            button = self.view_buttons[name] = self._button(text, tip, lambda name=name: self.show_view(name), True)
            button.setAutoRaise(False)
            button.setProperty('segment', True)
            button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            button.clicked.connect(lambda _=False, name=name: self.view_chosen.emit(name))
            group.addButton(button)
            switch.addWidget(button)
        self.trace_button = self.view_buttons[TRACE]
        self.view_buttons[SCOPE].setChecked(True)
        switch.addWidget(self.readout, 1)
        switch.addSpacing(theme.GAP)
        switch.addWidget(self.units)
        self.tools = QWidget()
        bar = QHBoxLayout(self.tools)
        bar.setContentsMargins(theme.GAP, theme.TIGHT, theme.GAP, theme.TIGHT)
        bar.setSpacing(2)
        for widget in (self.fit_button, self.difference_button, self.previous_button, self.next_button,
                       self.fit_cursors_button, self.zoom_box, self.second_button):
            # The width of this row is what the panels at the sides have to give way to.
            widget.setProperty('compact', True)
            bar.addWidget(widget)
        bar.addSpacing(theme.GAP)
        bar.addWidget(self.measure, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, theme.TIGHT)
        layout.setSpacing(0)
        layout.addLayout(switch)
        # The system above the curves. The tools belong to the curves and move with them.
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.connections = Connections()
        self.connections.hide()
        self.plots = QWidget()
        inside = QVBoxLayout(self.plots)
        inside.setContentsMargins(0, 0, 0, 0)
        inside.setSpacing(0)
        inside.addWidget(self.tools)
        inside.addWidget(self.scroll, 1)
        inside.addWidget(self.ruler)
        # Below the system stand the curves or the execution trace.
        lower = QWidget()
        below = QVBoxLayout(lower)
        below.setContentsMargins(0, 0, 0, 0)
        below.setSpacing(0)
        below.addWidget(self.plots)
        self.execution = Execution()
        self.execution.picked.connect(lambda tick: self.set_cursor(tick, follow=True))
        self.execution.hide()
        below.addWidget(self.execution)
        # The signals of the watch, which the execution trace lists; those of the scope while it is empty.
        self.watched = []
        self.splitter.addWidget(self.connections)
        self.splitter.addWidget(lower)
        self.splitter.setStretchFactor(0, SYSTEM_SHARE)
        self.splitter.setStretchFactor(1, 100 - SYSTEM_SHARE)
        self.splitter.setSizes([SYSTEM_SHARE * 10, (100 - SYSTEM_SHARE) * 10])
        layout.addWidget(self.splitter, 1)
        # The span of time that is shaded in every lane, or None.
        self.band = None
        self.line_width = self.cursor_width = DEFAULT_WIDTH
        self.second = None
        self._offer_tools()
        self.trace_view = TraceView(self)
        self.trace_view.hide()
        layout.addWidget(self.trace_view, 1)
        self.overview = Overview()
        self.overview.hide()
        layout.addWidget(self.overview, 1)
        self.playback = Playback()
        self.playback.seek.connect(lambda tick: self.set_cursor(tick, follow=True))
        self.playback.hide()
        layout.addWidget(self.playback)
        # The view that was shown last, because a clicked button is checked before show_view is called.
        self._view_before = SCOPE
        self.setProperty('panel', True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for keys, action in (('F', self.fit), ('C', self.fit_cursors), ('Z', self.zoom_box.toggle),
                             ('T', self.fit_time), ('V', self.fit_values), ('D', self.fit_difference), ('G', lambda: self.show_trace(not self.tracing)),
                             ('Ctrl+Left', lambda: self.go_to_change(-1)),
                             ('Ctrl+Right', lambda: self.go_to_change(1)),
                             ('B', self.second_button.toggle), ('Left', lambda: self.step(-1)),
                             ('Right', lambda: self.step(1)), ('Shift+Left', lambda: self.step(-10)),
                             ('Shift+Right', lambda: self.step(10))):
            shortcut = QShortcut(QKeySequence(keys), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(action)
            # Only the steps of the cursor go on while a key is held; a toggle would flicker.
            shortcut.setAutoRepeat('Left' in keys or 'Right' in keys)
        self.view.ci.geometryChanged.connect(self.update_curves)
        self.view.setFocusPolicy(Qt.FocusPolicy.ClickFocus)

    def _button(self, text, tip, action, checkable=False):
        button = QToolButton()
        button.setText(text)
        button.setToolTip(tip)
        button.setCheckable(checkable)
        button.setAutoRaise(True)
        if action:
            button.clicked.connect(lambda: action())
        return button

    # -- lanes ------------------------------------------------------------------------

    def set_run(self, run, lanes, x_range=None, cursor=0, ranges=None):
        """Show a result with lanes given as lists of column keys; unknown keys are left out.

        ranges holds the fixed value range of every lane, or None for one without.
        """
        self.run_data = run
        differs = bool(run and run.differences())
        self.trace_button.setEnabled(differs)
        if not differs and self.tracing:
            self.show_view(SCOPE)
        self.trace_view.set_trace(None)
        self.lanes = []
        self.preview = None
        self.cursor = int(min(max(cursor, 0), run.ticks - 1)) if run else 0
        self.playback.set_run(run)
        self.playback.show_tick(self.cursor)
        self.playback.setVisible(run is not None and self.shown_view != OVERVIEW)
        self.second = None
        self.second_button.blockSignals(True)
        self.second_button.setChecked(False)
        self.second_button.blockSignals(False)
        if run:
            low, high = x_range or (0, run.duration_ms)
            if not (0 <= low < high <= run.duration_ms):
                low, high = 0, run.duration_ms
            self.x_range = (float(low), float(high))
        if not run or not ranges or len(ranges) != len(lanes):
            ranges = [None] * len(lanes)
        self._rebuild([[run.by_key[key] for key in lane if key in run.by_key] for lane in lanes] if run else [],
                      [Fixed(item) if item else None for item in ranges])

    def clear(self):
        self.set_run(None, [])

    def lane_keys(self):
        return [[column.key for column in lane.columns] for lane in self.lanes]

    def fixed_ranges(self):
        """The fixed value range of every lane, or None for one without."""
        return [list(lane.y_range) if isinstance(lane.y_range, Fixed) else None for lane in self.lanes]

    def set_band(self, start=None, end=None):
        """Shade a span of time in ms, such as that of a step of a test case; without a start none."""
        self.band = None if start is None else (start, end)
        for lane in self.lanes:
            lane.band.set_spans([self.band] if self.band else [])

    # -- the views ----------------------------------------------------------------------

    @property
    def shown_view(self):
        return next(name for name, button in self.view_buttons.items() if button.isChecked())

    @property
    def tracing(self):
        return self.shown_view == TRACE

    def show_view(self, name):
        """Show the curves, the way of a difference or the connections; all of them share the time and the cursor."""
        if not self.view_buttons[name].isEnabled():
            return
        if name != self._view_before:
            self.playback.pause()
            self._view_before = name
        self.view_buttons[name].setChecked(True)
        self.playback.setVisible(self.run_data is not None and name != OVERVIEW)
        # The trace has an axis of its own and takes the whole place.
        self.splitter.setVisible(name in (SCOPE, CONNECTIONS, EXECUTION))
        self.connections.setVisible(name in (CONNECTIONS, EXECUTION))
        self.plots.setVisible(name != EXECUTION)
        self.execution.setVisible(name == EXECUTION)
        self.trace_view.setVisible(name == TRACE)
        self.overview.setVisible(name == OVERVIEW)
        self.ruler.setVisible(self.run_data is not None and bool(self.lanes))
        self._offer_tools()
        self._show_trace()
        self.show_execution()
        self.view_shown.emit(name)

    def show_execution(self):
        """List the runnables and samples; a hidden trace is filled when it comes into view."""
        run = self.run_data
        if self.shown_view != EXECUTION or run is None:
            if run is None:
                self.execution.show_run(None, [], None, True, 0)
            return
        columns = [run.by_key[key] for key in self.watched if key in run.by_key] or self.shown_columns()
        self.execution.show_run(run, columns, run.by_key.get(self.current), self.physical, self.cursor)

    def _offer_tools(self):
        self.zoom_box.setVisible(self.zoom_box.isChecked() and self.shown_view in (SCOPE, CONNECTIONS))
        self.fit_cursors_button.setVisible(self.second is not None)

    def show_trace(self, shown):
        """Show the way of the difference, or the curves again."""
        self.show_view(TRACE if shown else SCOPE)

    def _show_trace(self):
        """Follow the selection: to another trace only if the shown one does not hold the signal."""
        run = self.run_data
        if not self.tracing or run is None:
            return
        column, view = run.by_key.get(self.current), self.trace_view
        if view.trace is None or view.trace.run is not run or (
                column is not None and run.marks(column) and not view.holds(column.key)):
            if column is None or not run.marks(column):
                found = run.first(MISMATCH) or run.first(CHANGE)
                column = found and found[1]
            view.set_trace(Trace(run, column) if column is not None else None, is_flag)
        view.board.update()

    def set_current(self, key):
        """The selected signal, to whose changes the cursor can go."""
        changed = key != self.current
        self.current = key
        self._show_trace()
        self._offer_changes()
        self._show_measure()
        if changed:
            self.show_execution()

    def _show_measure(self):
        """A minus B: the time, and the value of the selected signal."""
        run = self.run_data
        if run is None or self.second is None:
            self.measure.set_text('')
            return
        text = f'\u0394t A \u2212 B: {run.time_ms(self.cursor - self.second)} ms'
        column = run.by_key.get(self.current)
        if column is not None:
            first, other = (self._plain_value(column, tick) for tick in (self.cursor, self.second))
            unit = f' {column.unit}' if column.unit and self.physical else ''
            if first is None or other is None:
                difference = '\u2014'
            elif column.enum:
                difference = f'{enum_text(column, first)} / {enum_text(column, other)}'
            else:
                difference = f'{"+" if first > other else ""}{number_text(first - other, 6)}{unit}'
            text += f'   {column.label} A \u2212 B: {difference}'
        self.measure.set_text(text)

    def _plain_value(self, column, tick):
        sample = self.run_data.sample(column, tick)
        if column.kind == 'logged':
            return converted(column, sample.logged, self.physical)
        return sample.physical if self.physical else sample.raw

    def restore_preview(self, key):
        """Show exactly this preview, or none."""
        if self.preview is not None and self.preview != key:
            self.remove_column(self.preview)
        if key:
            self.show_preview(key)

    def _changes(self):
        """(last change before the cursor, first one after it) of the selected signal; None where there is none."""
        run = self.run_data
        column = run.by_key.get(self.current) if run else None
        if column is None:
            return None, None
        ticks = run.change_ticks(column)
        before = int(np.searchsorted(ticks, self.cursor, side='left')) - 1
        after = int(np.searchsorted(ticks, self.cursor, side='right'))
        return (int(ticks[before]) if before >= 0 else None), (int(ticks[after]) if after < len(ticks) else None)

    def _offer_changes(self):
        for button, tick in zip((self.previous_button, self.next_button), self._changes()):
            button.setEnabled(tick is not None)
        column = self.run_data.by_key.get(self.current) if self.run_data else None
        self.difference_button.setEnabled(column is not None and bool(self.run_data.marks(column)))

    def go_to_change(self, way):
        """Move the cursor to the change of the selected signal before (-1) or after (1) it."""
        tick = self._changes()[0 if way < 0 else 1]
        if tick is not None:
            self.set_cursor(tick, follow=True)

    def value_text(self, position):
        """The time and the values under a place of the scene, or an empty text beside the curves."""
        run = self.run_data
        lane = next((lane for lane in self.lanes if lane.box.sceneBoundingRect().contains(position)), None)
        if run is None or lane is None:
            return ''
        tick = run.tick_at(lane.box.mapSceneToView(position).x())
        lines = [f'{run.time_ms(tick)} ms']
        for column in lane.columns:
            sample = run.sample(column, tick)
            unit = f' {column.unit}' if column.unit and self.physical else ''
            if column.kind == 'logged':
                value = converted(column, sample.logged, self.physical)
            else:
                value = sample.physical if self.physical else sample.raw
            text = f'{column.label}: ' + ('no value' if value is None else enum_text(column, value) + unit)
            if sample.expected is not None:
                wanted = enum_text(column, converted(column, sample.expected, self.physical))
                text += f', expected {run.with_tolerance(column, tick, wanted, self.physical, unit)}'
            limits = run.limit_text(column, tick, self.physical)
            if limits:
                text += f', expected {run.with_tolerance(column, tick, limits, self.physical, unit, limits=True)}'
            lines.append(text)
        return '\n'.join(lines)

    def shown_columns(self):
        return [column for lane in self.lanes for column in lane.columns]

    def lane_of(self, key):
        return next((index for index, lane in enumerate(self.lanes)
                     if any(column.key == key for column in lane.columns)), None)

    def add_column(self, key, lane=None, at_top=False):
        """Pin one column: as its own lane, or into the lane with the given position."""
        if key == self.preview and lane is None:
            self.pin()
            return
        if self.run_data is None or key not in self.run_data.by_key or self.lane_of(key) is not None:
            return
        column = self.run_data.by_key[key]
        content = [list(item.columns) for item in self.lanes]
        ranges = [item.y_range for item in self.lanes]
        if lane is None:
            # Before the preview, which stays the last lane.
            position = 0 if at_top else len(content) - (self.preview is not None)
            content.insert(position, [column])
            ranges.insert(position, None)
        else:
            self._pin_if_held(lane)
            content[lane].append(column)
            ranges[lane] = ranges[lane] if isinstance(ranges[lane], Fixed) else None
        self._rebuild(content, ranges)

    def show_preview(self, key):
        """Plot a column for a look: in the one preview lane, which the next call replaces."""
        if self.run_data is None or key not in self.run_data.by_key or self.lane_of(key) is not None:
            return
        self._close_menu()
        previous, self.preview = self.preview, key
        # The other lanes stay as they are; only the last one is exchanged.
        if previous is not None:
            lane = self.lanes.pop()
            lane.box.lane = None
            self.view.ci.removeItem(lane.plot)
            lane.plot.deleteLater()
        self._add_lane([self.run_data.by_key[key]], None)
        self._arrange()

    def pin(self):
        """Keep the preview."""
        if self.preview is not None:
            self.preview = None
            self._rebuild([list(lane.columns) for lane in self.lanes], [lane.y_range for lane in self.lanes])

    def _pin_if_held(self, *positions):
        """Changing a lane that holds the preview keeps it."""
        if any(column.key == self.preview for position in positions if 0 <= position < len(self.lanes)
               for column in self.lanes[position].columns):
            self.preview = None

    def remove_column(self, key):
        if key == self.preview:
            self.preview = None
        content = [[column for column in lane.columns if column.key != key] for lane in self.lanes]
        self._rebuild(content, [lane.y_range for lane in self.lanes])

    def remove_lane(self, index):
        self._pin_if_held(index)
        content = [list(lane.columns) for lane in self.lanes]
        ranges = [lane.y_range for lane in self.lanes]
        del content[index], ranges[index]
        self._rebuild(content, ranges)

    def merge(self, source, target):
        """Put the signals of one lane into another one."""
        if source == target or source is None or target is None:
            return
        self._pin_if_held(source, target)
        content = [list(lane.columns) for lane in self.lanes]
        ranges = [lane.y_range for lane in self.lanes]
        content[target] += content[source]
        ranges[target] = ranges[target] if isinstance(ranges[target], Fixed) else None
        content[source] = []
        self._rebuild(content, ranges)

    def split(self, index):
        content = [list(lane.columns) for lane in self.lanes]
        ranges = [lane.y_range for lane in self.lanes]
        columns = content[index]
        content[index:index + 1] = [[column] for column in columns]
        ranges[index:index + 1] = [None] * len(columns)
        self._rebuild(content, ranges)

    def move_lane(self, index, delta):
        target = index + delta
        if not 0 <= target < len(self.lanes):
            return
        # Moving the preview, or a lane below it, would leave it elsewhere than at the end.
        self._pin_if_held(index, target)
        content = [list(lane.columns) for lane in self.lanes]
        ranges = [lane.y_range for lane in self.lanes]
        content.insert(target, content.pop(index))
        ranges.insert(target, ranges.pop(index))
        self._rebuild(content, ranges)

    def drop(self, data, target):
        """A drop of signals from the list, or of a lane, onto a lane or the empty area."""
        if data.hasFormat(LANE_MIME):
            source = int(bytes(data.data(LANE_MIME)).decode())
            if source >= len(self.lanes):
                # A run that ended during the drag has replaced the lanes.
                return
            if target is None:
                self.move_lane(source, len(self.lanes) - 1 - source)
            else:
                self.merge(source, target)
        elif data.hasFormat(KEYS_MIME):
            for key in json.loads(bytes(data.data(KEYS_MIME)).decode()):
                # Dragging the preview onto the scope keeps it.
                if key == self.preview:
                    self.pin()
                current = self.lane_of(key)
                if current is not None:
                    if target is None or current == target:
                        continue
                    lanes = len(self.lanes)
                    self.remove_column(key)
                    if current < target and len(self.lanes) < lanes:
                        target -= 1
                lane = target if target is not None and target < len(self.lanes) else None
                self.add_column(key, lane)

    def lane_menu(self, lane, position):
        self._close_menu()
        index = self.lanes.index(lane)
        self._menu = menu = QMenu(self)
        if any(column.key == self.preview for column in lane.columns):
            menu.addAction('Keep in the scope', self.pin)
        menu.addAction('Move up', lambda: self.move_lane(index, -1)).setEnabled(index > 0)
        menu.addAction('Move down', lambda: self.move_lane(index, 1)).setEnabled(index < len(self.lanes) - 1)
        menu.addAction('Merge into the lane above', lambda: self.merge(index, index - 1)).setEnabled(index > 0)
        menu.addAction('Separate the signals', lambda: self.split(index)).setEnabled(len(lane.columns) > 1)
        menu.addAction('Fixed value range...', lambda: self.ask_range(lane))
        menu.addAction('Automatic value range', lambda: self.set_range(lane, None)) \
            .setEnabled(lane.y_range is not None)
        for column in lane.columns:
            menu.addAction(f'Connections of {column.label}', lambda key=column.key: self.column_picked.emit(key))
        menu.addSeparator()
        for column in lane.columns:
            menu.addAction(f'Remove {column.label}', lambda key=column.key: self.remove_column(key))
        menu.popup(position)

    def ask_range(self, lane):
        from studio.dialogs import ValueRangeDialog

        units = {column.unit for column in lane.columns}
        dialog = ValueRangeDialog(*lane.box.viewRange()[1],
                                  units.pop() if len(units) == 1 and self.physical else '', self)
        physical = self.physical
        if dialog.exec() and physical == self.physical:
            self.set_range(lane, Fixed(dialog.values))
        dialog.deleteLater()

    def set_range(self, lane, values):
        # A run that ended while the dialog was open has replaced the lanes.
        if lane in self.lanes:
            lane.y_range = values
            self.update_curves()

    def _close_menu(self):
        """The entries of the menu mean the lanes as they were when it was opened."""
        menu, self._menu = self._menu, None
        if menu is not None:
            menu.close()
            menu.deleteLater()

    def _rebuild(self, content, ranges=None):
        self._close_menu()
        ranges = ranges or [None] * len(content)
        self.view.ci.clear()
        # Removed lanes are deleted by Qt now; left to the garbage collector, their items crash at shutdown.
        for lane in self.lanes:
            lane.box.lane = None
            lane.plot.deleteLater()
        self.lanes = []
        for columns, y_range in zip(content, ranges):
            if columns:
                self._add_lane(columns, y_range)
        self._arrange()

    def _add_lane(self, columns, y_range):
        lane = Lane(self, len(self.lanes), columns, y_range)
        self.view.ci.addItem(lane.plot, row=len(self.lanes), col=0)
        self.lanes.append(lane)
        self._fill(lane)

    def _arrange(self):
        """Size the view for its lanes and draw them."""
        run = self.run_data
        self.view.setMinimumHeight(sum(lane.least_height for lane in self.lanes))
        for row in range(self.view.ci.layout.rowCount()):
            lane = self.lanes[row] if row < len(self.lanes) else None
            self.view.ci.layout.setRowStretchFactor(row, 0 if lane is None else FLAG_SHARE if lane.flag else LANE_SHARE)
            self.view.ci.layout.setRowMinimumHeight(row, 0 if lane is None else lane.least_height - 4)
        # The whole widget is hidden without lanes: a hidden axis would give up its width and lose the alignment.
        self.ruler.setVisible(run is not None and bool(self.lanes))
        self.empty.setGeometry(self.scroll.rect())
        self.empty.setVisible(run is not None and not self.lanes)
        self._apply_range()
        self.view.ci.layout.activate()
        self.update_curves()
        self._update_cursors()
        self.lanes_changed.emit()

    def _limit(self, side):
        def source(column, physical):
            found = self.run_data.limits(column, physical)
            return None if found is None or np.isnan(found[side]).all() else found[side]
        return source

    def _band(self, side):
        def source(column, physical):
            found = self.run_data.bands(column, physical)
            return None if found is None else found[side]
        return source

    def _judged(self, columns):
        """Three masks of ticks: compared and right, wrong, and changed since the baseline; the worst one of a tick.
        Right are only the ticks in which every signal of the lane was compared."""
        run = self.run_data
        right = np.full(run.ticks, bool(columns))
        wrong, changed = (np.zeros(run.ticks, dtype=bool) for _ in range(2))
        warm = np.arange(run.ticks) * run.tick_ms >= run.warmup_ms
        for column in columns:
            compared = np.zeros(run.ticks, dtype=bool)
            for data in (run.expected(column), run.baseline(column), *(run.limits(column) or ())):
                if data is not None:
                    compared |= np.isfinite(data) & warm
            right &= compared
            wrong[run.marked_ticks(column, MISMATCH)] = True
            changed[run.marked_ticks(column, CHANGE)] = True
        return right & ~wrong & ~changed, wrong, changed & ~wrong

    def _differing(self, source, kind):
        """The values of a source where they are not those of the run: the only place where a second line tells more."""
        def found(column, physical):
            data = source(column, physical)
            actual = self.run_data.series(column, physical)
            if data is None or actual is None:
                return None
            differs = data != actual
            if kind == CHANGE:
                # What the comparison policy lets pass is no change.
                differs &= self._marked(column, CHANGE)
            return only(data, differs)
        return found

    def _marked(self, column, kind):
        marked = np.zeros(self.run_data.ticks, dtype=bool)
        marked[self.run_data.marked_ticks(column, kind)] = True
        return marked

    def _wrong(self, kind):
        def found(column, physical):
            actual = self.run_data.series(column, physical)
            return None if actual is None else only(actual, self._marked(column, kind))
        return found

    def _fill(self, lane):
        """Create the items of one lane; update_curves gives them their points."""
        run, plot = self.run_data, lane.plot
        warmup = Spans(QBrush(theme.qcolor('shade_warmup', 110), Qt.BrushStyle.BDiagPattern))
        warmup.set_spans([(0, min(run.warmup_ms, run.duration_ms))] if run.warmup_ms else [])
        items = [(warmup, -30)]
        held = [span for column in lane.columns for span in run.held(column)]
        strip = Spans(QBrush(theme.qcolor('shade_held', 200)), strip=4, lift=5)
        strip.set_spans(sorted(held))
        items.append((strip, -20))
        for kind, color in ((CHANGE, theme.qcolor('shade_change', 26)), (MISMATCH, theme.qcolor('shade_bad', 26))):
            ticks = [run.marked_ticks(column, kind) for column in lane.columns]
            shade = Spans(QBrush(color))
            shade.set_spans(spans(np.unique(np.concatenate(ticks))) * run.tick_ms)
            items.append((shade, -25))
        lane.band = Spans(QBrush(theme.qcolor('shade_step', 34)))
        lane.band.set_spans([self.band] if self.band else [])
        items.append((lane.band, -29))
        # When an expected value may come true.
        windows = Spans(QBrush(theme.qcolor('shade_window', 38)))
        windows.set_spans(sorted(span for column in lane.columns for span in run.time_windows(column)))
        items.append((windows, -28))
        # A single NaN or infinity is a gap that no pixel of a long run shows.
        invalid = [run.invalid_ticks(column) for column in lane.columns]
        bad = Spans(QBrush(theme.qcolor('shade_invalid', 230)), strip=8)
        bad.set_spans(spans(np.unique(np.concatenate(invalid))) * run.tick_ms)
        items.append((bad, -15))
        # Whether a value was compared at all: without this line below it, a curve that looks right was never judged.
        right, wrong, changed = self._judged(lane.columns)
        for ticks, role in ((right, 'checked'), (changed, 'changed'), (wrong, 'wrong')):
            judged = Spans(QBrush(theme.qcolor(role)), strip=4)
            judged.set_spans(spans(np.flatnonzero(ticks)) * run.tick_ms)
            lane.judged[role] = judged
            items.append((judged, -16))
        lane.shades = {'warmup': warmup, 'held': strip, CHANGE: items[2][0], MISMATCH: items[3][0], 'invalid': bad,
                       'window': windows}
        for item, z in items:
            item.setZValue(z)
            plot.addItem(item, ignoreBounds=True)

        lane.curves, lane.between, lane.scatters, lane.dots, lane.colors = [], [], [], [], {}
        units = {column.unit for column in lane.columns if column.unit}
        for column in lane.columns:
            alone_in_lane = len(lane.columns) == 1
            # The color of a signal is that of its place in the run, so that it keeps it in every lane and after every
            # rearrangement. Red and orange are not among these colors; they stand for differences alone.
            # Two signals of one lane whose places are a whole round of colors apart still differ.
            index, taken = run.columns.index(column), set(lane.colors.values())
            while theme.lane_color(index) in taken and len(taken) < theme.LANES:
                index += 1
            role_of = theme.lane_color(index)
            lane.colors[column.key] = role_of
            column_color = theme.qcolor(role_of)

            def pen_of(name, width=1, alpha=255, dash=False):
                name = role_of if name == 'trace' or not alone_in_lane and name != 'baseline' else name
                style = Qt.PenStyle.DashLine if dash else Qt.PenStyle.SolidLine
                return pg.mkPen(theme.qcolor(name, alpha), width=width, style=style)

            beside = self.thin_width
            # (role, values, pen, z). What was wanted lies as a thin dashed line on the wrong value, so that both colors
            # are seen even where they are next to each other. A lane with several signals keeps their colors, and the
            # strip below says where a value is wrong.
            styles = (('expected', self._differing(run.expected, MISMATCH), pen_of('wanted', beside, dash=True), 7),
                      ('baseline', self._differing(run.baseline, CHANGE), pen_of('baseline', beside, dash=True), 7),
                      ('band', self._band(0), pen_of('wanted', 1, 150), 2), ('band', self._band(1), pen_of('wanted', 1, 150), 2),
                      ('low', self._limit(0), pen_of('wanted', 1, 200), 2), ('high', self._limit(1), pen_of('wanted', 1, 200), 2),
                      ('actual', run.series, pen_of('trace', self.line_width), 3),
                      ('changed', self._wrong(CHANGE), pen_of('changed', self.line_width), 5),
                      ('wrong', self._wrong(MISMATCH), pen_of('wrong', self.line_width), 6))
            drawn = {}
            for role, source, pen, z in styles:
                if role in ('changed', 'wrong') and not alone_in_lane:
                    continue
                data = source(column, self.physical)
                if data is None:
                    continue
                drawn[role] = data
                curve = pg.PlotCurveItem(pen=pen, connect='finite')
                curve.setZValue(z)
                plot.addItem(curve, ignoreBounds=True)
                lane.curves.append((role, column, data, curve))
                # A signal that exists in some ticks only, such as an argument of a call, has a point in each of them.
                ticks = alone(data) if role != 'actual' else \
                    np.flatnonzero(np.isfinite(data)) if np.isnan(data).any() else ()
                if len(ticks):
                    symbol, size = {'low': ('t1', 9), 'high': ('t', 9), 'actual': ('o', 4)}.get(role, ('o', 6))
                    dots = pg.ScatterPlotItem(symbol=symbol, size=size, pen=pg.mkPen(pen.color()),
                                              brush=pg.mkBrush(pen.color()), pxMode=True)
                    dots.setZValue(z)
                    plot.addItem(dots, ignoreBounds=True)
                    lane.dots.append((ticks * run.tick_ms, data[ticks], dots))
            for role, other in (('wrong', 'expected'), ('changed', 'baseline')):
                if role in drawn and other in drawn:
                    area = Between(QBrush(theme.qcolor(role, 80)))
                    area.setZValue(1)
                    plot.addItem(area, ignoreBounds=True)
                    lane.between.append((drawn[role], drawn[other], area))
            logged = run.logged(column, self.physical)
            if logged is not None:
                scatter = pg.ScatterPlotItem(size=6, pen=pg.mkPen(column_color), brush=pg.mkBrush(theme.color('field')),
                                             pxMode=True)
                scatter.setZValue(8)
                plot.addItem(scatter, ignoreBounds=True)
                lane.scatters.append((column, logged, scatter))
        roles = {role for role, *_ in lane.curves}
        alone_in_lane = len(lane.columns) == 1
        keys = [(role, name, f'dashed: {name}')
                for role, name in (('wanted', 'expected'), ('baseline', 'baseline')) if name in roles]
        if 'band' in roles:
            keys.append(('wanted', 'tolerance', 'thin pair: tolerance'))
        if any(run.time_windows(column) for column in lane.columns):
            keys.append(('busy', 'time tolerance', 'blue area: time tolerance'))
        if roles & {'low', 'high'}:
            keys.append(('wanted', 'limits', 'limits'))
        if lane.scatters:
            keys.append(('soft', 'logged', 'points: logged'))
        if right.any():
            keys.append(('ok', 'compared', 'green below: compared, matches'))
        lane.keys = [name for _, name, _ in keys]
        # Said once, in the first lane that has such a line.
        above = {key for other in self.lanes[:lane.axis.index] for key in other.keys}
        # What every result has is in the help and not repeated in the picture.
        known = above | {'compared'} | ({'expected', 'baseline'} if alone_in_lane else set())
        lane.notes = [f'<span style="color:{theme.color(role)}">{text}</span>' for role, name, text in keys
                      if name not in known]
        if any(column.key == self.preview for column in lane.columns):
            # The word comes first, so that a long name cannot push it out of the lane.
            lane.notes.insert(0, f'<span style="color:{theme.color("change")};font-weight:600">preview</span>')
            lane.notes.append(f'<span style="color:{theme.color("change")}">check its box to keep it</span>')
        lane.is_preview = any(column.key == self.preview for column in lane.columns)
        lane.legend = pg.TextItem(fill=pg.mkBrush(theme.qcolor('base', 215)))
        lane.legend.textItem.document().setDocumentMargin(1)
        self._show_values(lane)
        lane.legend.setParentItem(lane.box)
        lane.legend.setPos(3, 0)
        lane.legend.setZValue(20)
        lane.units = units

        lane.axis.integers = all(not column.is_float and not (column.scaled and self.physical)
                                 for column in lane.columns)
        enums = [column.enum for column in lane.columns]
        lane.axis.enum = enums[0] if enums[0] and all(enum == enums[0] for enum in enums) \
            and not any(column.scaled for column in lane.columns) else None

        lane.cursors = []
        for style, color in ((Qt.PenStyle.SolidLine, theme.color('cursor')), (Qt.PenStyle.DashLine, theme.color('cursor_b'))):
            line = pg.InfiniteLine(angle=90, movable=False, pen=pg.mkPen(color, width=self.cursor_width, style=style))
            line.setZValue(10)
            plot.addItem(line, ignoreBounds=True)
            lane.cursors.append(line)

    def _show_values(self, lane):
        """The names of a lane with their values at the cursor."""
        run, parts = self.run_data, []
        code = f'font-family:{theme.CODE_FAMILIES};font-size:{theme.CODE}pt'
        for column in lane.columns:
            sample = run.sample(column, self.cursor)
            if column.kind == 'logged':
                value = converted(column, sample.logged, self.physical)
            else:
                value = sample.physical if self.physical else sample.raw
            unit = f' {column.unit}' if column.unit and self.physical else ''
            shown = 'no value' if value is None else enum_text(column, value) + unit
            tone = 'bad' if self.cursor in run.marked_ticks(column, MISMATCH) else \
                'change' if self.cursor in run.marked_ticks(column, CHANGE) else 'soft'
            square = '' if len(lane.columns) == 1 else \
                f'<span style="color:{theme.color(lane.colors[column.key])}">&#9632; </span>'
            text = (f'{square}<span style="{code};color:{theme.color("text")};font-weight:600">{escape(column.label)}</span>'
                    f' &nbsp;<span style="{code};color:{theme.color(tone)};font-weight:{600 if tone != "soft" else 400}">'
                    f'{escape(shown)}</span>')
            for kind, other, name, role in (('bad', sample.expected, 'expected', 'wanted'),
                                            ('change', sample.baseline, 'baseline', 'baseline')):
                if tone == kind:
                    other = enum_text(column, converted(column, other, self.physical))
                    other = run.wanted_text(column, self.cursor, other, self.physical, unit, tolerance=False) \
                        if kind == 'bad' else other and other + unit
                    if other:
                        text += (f' &nbsp;<span style="color:{theme.color(role)}">{name} '
                                 f'<span style="{code}">{escape(other)}</span></span>')
            parts.append(text)
        if lane.is_preview:
            parts = [lane.notes[0], *parts, *lane.notes[1:]]
        else:
            parts += lane.notes
        text = ' &nbsp; '.join(parts)
        if text != lane.legend_text:
            lane.legend_text = text
            lane.legend.setHtml(f'<div>{text}</div>')

    def lane_extent(self, lane, shown=False):
        """The smallest and largest value that a lane shows anywhere in the run, or in the shown time."""
        low, high = math.inf, -math.inf
        arrays = [data for _, _, data, _ in lane.curves] + [logged[1] for _, logged, _ in lane.scatters]
        if shown:
            # The value of the tick before the left edge reaches into the view.
            first, last = (int(time // self.run_data.tick_ms) for time in self.x_range)
            arrays = [data[first:last + 1] for _, _, data, _ in lane.curves] + [
                values[(times >= self.x_range[0]) & (times <= self.x_range[1])]
                for _, (times, values), _ in lane.scatters]
        for data in arrays:
            finite = data[np.isfinite(data)]
            if len(finite):
                low, high = min(low, float(finite.min())), max(high, float(finite.max()))
        return (low, high) if low <= high else (0.0, 1.0)

    def _y_range(self, lane):
        return lane.y_range or self._around(lane, *self.lane_extent(lane))

    def _around(self, lane, low, high):
        """A value range with some room around the values and for the legend."""
        height = max(lane.box.height(), lane.least_height - 8)
        if lane.axis.enum:
            if set(lane.axis.enum) <= {0, 1}:
                low, high = min(low, 0), max(high, 1)
            low, high = low - 0.35, high + 0.35
        elif low == high:
            margin = max(abs(low) * 0.1, 1.0)
            low, high = low - margin, high + margin
        else:
            margin = (high - low) * 0.08
            low, high = low - margin, high + margin
        # Room for the legend above the highest value.
        fraction = min((lane.legend.boundingRect().height() + 3) / height, 0.45)
        return low, high + (high - low) * fraction / (1 - fraction)

    # -- time range -------------------------------------------------------------------

    def set_x_range(self, low, high):
        if self.run_data is None:
            return
        duration, tick = self.run_data.duration_ms, self.run_data.tick_ms
        width = min(max(high - low, 4 * tick), duration)
        low = min(max(low, 0), duration - width)
        self.x_range = (float(low), float(low + width))
        self._apply_range()
        self.update_curves()
        self.trace_view.board.update()
        self.range_changed.emit()

    def _apply_range(self):
        for lane in self.lanes:
            lane.box.setXRange(*self.x_range, padding=0)
        if self.run_data is not None:
            self.ruler.getPlotItem().getViewBox().setXRange(*self.x_range, padding=0)
        bar = self.scroll.verticalScrollBar()
        extra = bar.sizeHint().width() if bar.maximum() > 0 else 0
        self.ruler.getPlotItem().setContentsMargins(0, 0, RIGHT_MARGIN + extra, 0)

    def zoom_at(self, time, factor):
        low, high = self.x_range
        width = high - low
        duration, tick = self.run_data.duration_ms, self.run_data.tick_ms
        new = min(max(width * factor, 4 * tick), duration)
        share = (time - low) / width if width else 0.5
        self.set_x_range(time - share * new, time - share * new + new)

    def zoom_box_to(self, lane, times, values):
        if values[1] > values[0] and not isinstance(lane.y_range, Fixed):
            lane.y_range = tuple(values)
        self.set_x_range(*times)

    def fit(self):
        if self.run_data is None:
            return
        for lane in self.lanes:
            if not isinstance(lane.y_range, Fixed):
                lane.y_range = None
        self.fit_time()

    def fit_time(self):
        if self.run_data is not None:
            self.set_x_range(0, self.run_data.duration_ms)

    def fit_values(self):
        """Fit every lane without a fixed range to the values of the shown time."""
        if self.run_data is None:
            return
        whole = self.x_range == (0, self.run_data.duration_ms)
        for lane in self.lanes:
            if not isinstance(lane.y_range, Fixed):
                lane.y_range = None if whole else self._around(lane, *self.lane_extent(lane, True))
        self.update_curves()

    def fit_difference(self):
        """Show the span at the cursor, or else the next one, in which the selected signal differs."""
        run = self.run_data
        column = run.by_key.get(self.current) if run else None
        if column is None:
            return
        found = spans(np.union1d(run.marked_ticks(column, MISMATCH), run.marked_ticks(column, CHANGE)).astype(np.int64))
        if not len(found):
            return
        start, end = next((pair for pair in found if pair[1] > self.cursor), found[0])
        margin = max((end - start) * 0.35, 10)
        self.set_x_range((start - margin) * run.tick_ms, (end + margin) * run.tick_ms)
        # The values too: a difference of one unit cannot be seen in a lane that shows the range of the whole run.
        index = self.lane_of(column.key)
        if index is not None and not isinstance(self.lanes[index].y_range, Fixed):
            lane = self.lanes[index]
            lane.y_range = self._around(lane, *self.lane_extent(lane, True))
            self.update_curves()
        if not start <= self.cursor < end:
            self.set_cursor(int(start))

    def fit_cursors(self):
        if self.run_data is None or self.second is None or self.second == self.cursor:
            return
        low, high = sorted((self.cursor, self.second))
        self.set_x_range(self.run_data.time_ms(low), self.run_data.time_ms(high))

    def center_on(self, tick):
        """Bring a tick into view with its surroundings."""
        run = self.run_data
        width = self.x_range[1] - self.x_range[0]
        width = min(width, 200 * run.tick_ms)
        self.set_x_range(run.time_ms(tick) - width / 2, run.time_ms(tick) + width / 2)

    def update_curves(self):
        run = self.run_data
        if run is None:
            return
        self._place_time_label()
        low, high = self.x_range
        start = max(int(low // run.tick_ms) - 1, 0)
        stop = min(int(math.ceil(high / run.tick_ms)) + 1, run.ticks)
        # The drawn ticks reach past both ends of the view. A bin must not be wider than a screen pixel, or the
        # columns of a dense line would leave gaps.
        share = (stop - start) * run.tick_ms / (high - low)
        for lane in self.lanes:
            pixels = lane.box.width() * max(self.view.devicePixelRatioF(), 1)
            bins = int(math.ceil(pixels * share)) + 2 if pixels else 1000
            # The transform is updated now and not only during the next paint, which would leave the items out of it.
            lane.box.setYRange(*self._y_range(lane), padding=0)
            lane.box.updateMatrix()
            for _, _, data, curve in lane.curves:
                ticks, values = decimate(data, start, stop, bins)
                curve.setData(ticks * run.tick_ms, values, connect='finite')
            for first, second, area in lane.between:
                ticks, values = decimate(first, start, stop, bins)
                area.set_lines(ticks * run.tick_ms, values, decimate(second, start, stop, bins)[1])
            for _, (times, values), scatter in lane.scatters:
                scatter.setData(*thin_points(times, values, low, high, bins))
            for times, values, dots in lane.dots:
                dots.setData(*thin_points(times, values, low, high, bins))

    def set_physical(self, physical):
        if physical == self.physical:
            return
        self.physical = physical
        self.units.blockSignals(True)
        self.units.setCurrentIndex(0 if physical else 1)
        self.units.blockSignals(False)
        if self.run_data is not None:
            self._rebuild([list(lane.columns) for lane in self.lanes])
        self._show_measure()
        self.show_execution()
        self.cursor_changed.emit()

    # -- cursors ----------------------------------------------------------------------

    def set_cursor(self, tick, follow=False):
        if self.run_data is None:
            return
        self.cursor = int(min(max(tick, 0), self.run_data.ticks - 1))
        time = self.run_data.time_ms(self.cursor)
        if follow and not self.x_range[0] <= time <= self.x_range[1]:
            width = self.x_range[1] - self.x_range[0]
            self.set_x_range(time - width / 2, time + width / 2)
        self._update_cursors()
        self._tell()

    def set_second(self, tick):
        if self.run_data is None:
            return
        self.second = None if tick is None else int(min(max(tick, 0), self.run_data.ticks - 1))
        self.second_button.blockSignals(True)
        self.second_button.setChecked(self.second is not None)
        self.second_button.blockSignals(False)
        self._update_cursors()
        self._tell()

    def _tell(self):
        """Let the other views know the cursors: at once, but during a drag not more often than they can follow."""
        if self._moving and self._telling.isActive():
            self._untold = True
            return
        self._untold = False
        self.cursor_changed.emit()
        if self._moving:
            self._telling.start()
        else:
            self._telling.stop()

    def _tell_late(self):
        if self._untold:
            self._untold = False
            self.cursor_changed.emit()
            self._telling.start()

    def _toggle_second(self, checked):
        if self.run_data is None:
            return
        # A new second cursor starts a tenth of the visible range after the first one.
        offset = max(int((self.x_range[1] - self.x_range[0]) / 10 / self.run_data.tick_ms), 1)
        self.set_second(self.cursor + offset if checked else None)

    def step(self, ticks):
        self.set_cursor(self.cursor + ticks, follow=True)

    def drag_cursor(self, name, time, moving=False):
        """Put cursor 'a' or 'b' at a time in ms; moving while the mouse button is still held."""
        tick = self.run_data.tick_at(time)
        if moving and tick == (self.cursor if name == 'a' else self.second):
            return
        self._moving = moving
        try:
            (self.set_cursor if name == 'a' else self.set_second)(tick)
        finally:
            # The timer that is still running tells the last place of a drag that stands still.
            self._moving = False

    def cursor_near(self, time, distance):
        for name, tick in (('b', self.second), ('a', self.cursor)):
            if tick is not None and abs(self.run_data.time_ms(tick) - time) <= distance:
                return name
        return None

    def _place_time_label(self):
        run = self.run_data
        time = run.time_ms(self.cursor) if run else None
        shown = run is not None and self.x_range[0] <= time <= self.x_range[1]
        self.time_label.setVisible(shown)
        if not shown:
            return
        box = self.ruler.getPlotItem().getViewBox()
        place = self.ruler.getPlotItem().mapFromScene(box.mapViewToScene(QPointF(time, 0)))
        self.time_label.fill = pg.mkBrush(theme.color('cursor'))
        self.time_label.setColor(theme.color('base'))
        self.time_label.setText(f'{time} ms')
        half = self.time_label.boundingRect().width() / 2
        self.time_label.setPos(min(max(place.x(), half), self.ruler.width() - half), 8)

    def _update_cursors(self):
        run = self.run_data
        if run is None:
            self.readout.setText('')
            self._show_measure()
            self._place_time_label()
            return
        self._offer_changes()
        self._offer_tools()
        self._show_measure()
        self.playback.show_tick(self.cursor)
        if self.shown_view == EXECUTION:
            self.execution.sync(self.cursor)
        for lane in self.lanes:
            self._show_values(lane)
            lane.cursors[0].setPos(run.time_ms(self.cursor))
            lane.cursors[1].setVisible(self.second is not None)
            if self.second is not None:
                lane.cursors[1].setPos(run.time_ms(self.second))
        self._place_time_label()
        self._show_readout()
        self.trace_view.board.update()

    def _show_readout(self):
        """The times of the cursors, as much of them as fits; a clipped number would be read as another one."""
        run = self.run_data
        if run is None:
            return
        first = run.time_ms(self.cursor)
        texts = [f'A: {first} ms (tick {self.cursor})', f'A: {first} ms']
        if self.second is not None:
            second, difference = run.time_ms(self.second), f'A - B: {run.time_ms(self.cursor - self.second)} ms'
            texts = [f'{texts[0]}    B: {second} ms (tick {self.second})    {difference}',
                     f'A: {first}    B: {second}    {difference}', f'A: {first}  B: {second}\n{difference}', difference]
        advance, width = self.readout.fontMetrics().horizontalAdvance, self.readout.width()
        self.readout.setText(next((text for text in texts if max(map(advance, text.split('\n'))) <= width),
                                  texts[-1]))
        self.readout.setToolTip(texts[0])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout().activate()
        self.empty.setGeometry(self.scroll.rect())
        self._apply_range()
        self.update_curves()
        self._show_readout()

    @property
    def thin_width(self):
        """The width of what was wanted, on which the wrong value has to stay visible."""
        return (self.line_width + 1) // 2

    def set_widths(self, line=None, cursor=None):
        """The widths of the curves and of the cursors, in pixels; None keeps one."""
        line, cursor = line or self.line_width, cursor or self.cursor_width
        if (line, cursor) != (self.line_width, self.cursor_width):
            self.line_width, self.cursor_width = line, cursor
            self.renew()
            self.trace_view.board.update()

    def renew(self):
        """Draw everything again in the colors of the theme."""
        self.view.setBackground(theme.color('base'))
        self.ruler.setBackground(theme.color('base'))
        axis = self.ruler.getPlotItem().getAxis('bottom')
        axis.setPen(theme.color('axis'))
        axis.setTextPen(theme.color('axis'))
        self.ruler_label.setColor(theme.color('soft'))
        if self.run_data is not None:
            self._rebuild([list(lane.columns) for lane in self.lanes], [lane.y_range for lane in self.lanes])
        self.show_execution()

    def paper_image(self):
        """The picture of grab_image in the light look, which also reads well in a document."""
        if theme.current() == 'light':
            return self.grab_image()
        with theme.using('light'), light_foreground():
            self.renew()
            image = self.grab_image()
        self.renew()
        return image

    def grab_image(self):
        """The scope with its time axis, including lanes outside the visible part."""
        from PySide6.QtGui import QPainter, QPixmap

        lanes, ruler = self.view.grab(), self.ruler.grab()
        width = max(lanes.width(), ruler.width())
        image = QPixmap(width, lanes.height() + ruler.height())
        image.fill(theme.qcolor('base'))
        painter = QPainter(image)
        painter.drawPixmap(QPoint(0, 0), lanes)
        painter.drawPixmap(QPoint(0, lanes.height()), ruler)
        painter.end()
        return image


@contextmanager
def light_foreground():
    """What pyqtgraph gives to new axes, taken from the theme that is used now."""
    names = {'background': 'base', 'foreground': 'axis'}
    previous = {name: pg.getConfigOption(name) for name in names}
    pg.setConfigOptions(**{name: theme.color(role) for name, role in names.items()})
    try:
        yield
    finally:
        pg.setConfigOptions(**previous)


def escape(text):
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def thin_points(times, values, low, high, bins):
    """The logged samples in a range; many of them keep the smallest and largest of every pixel."""
    inside = (times >= low) & (times <= high)
    times, values = times[inside], values[inside]
    if len(times) <= 2 * bins or high <= low:
        return times, values
    pixel = ((times - low) * bins / (high - low)).astype(np.int64)
    order = np.lexsort((values, pixel))
    edges = np.flatnonzero(np.diff(pixel[order])) + 1
    chosen = np.unique(np.concatenate((order[np.concatenate(([0], edges))],
                                       order[np.concatenate((edges - 1, [len(order) - 1]))])))
    return times[chosen], values[chosen]
