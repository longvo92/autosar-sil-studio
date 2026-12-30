"""One neighborhood of the composition: what feeds a component on the left, who reads from it on the right."""
from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QFont, QFontMetrics, QPainter, QPainterPath, QPainterPathStroker, QPen, QPixmap
from PySide6.QtWidgets import (QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QLabel, QMenu, QSizePolicy, QToolButton,
                               QVBoxLayout, QWidget)

from studio import theme
from studio.icons import set_icon
from studio.model import CHANGE, IRVS, MISMATCH, UNREAD, column_key, number_text
from studio.values import converted, enum_text


ROW, HEADER, FOOT = 26, 34, 6
# The radius of the corners of a line.
CORNER = 8
# How far one step of the wheel moves the drawing, and how much of it stays in view, in pixels.
WHEEL_STEP, KEPT_IN_VIEW = 60, 80
# How far the zoom goes, and what one step of it does.
LEAST_SCALE, MOST_SCALE, SCALE_STEP = 0.25, 3.0, 1.25
# The space that a line takes between a neighbor and the center.
# The widest space for the links; a narrow view has less of it.
GAP = 64
BOX_SPACE = 12
CENTER_HEIGHT = 64
EXTERNAL_INPUTS, EXTERNAL_OUTPUTS = 'External inputs', 'External outputs'


class Box(QGraphicsRectItem):
    """A component with its title; a click on a neighbor makes it the center."""

    def __init__(self, rect, title, subtitle, click, selected=False):
        super().__init__(rect)
        self.click, self.selected = click, selected
        self.setPen(QPen(theme.qcolor('box_mark' if selected else 'line'), 2 if selected else 1))
        self.setBrush(QBrush(theme.qcolor('box_center' if selected else 'box')))
        if click:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        font = QFont()
        font.setWeight(theme.STRONG)
        for text, style, offset in ((title, font, 9), (subtitle, QFont(), 32)):
            if not text or offset + 14 > rect.height():
                continue
            label = QGraphicsSimpleTextItem(QFontMetrics(style).elidedText(text, Qt.TextElideMode.ElideMiddle,
                                                                          int(rect.width()) - 24), self)
            label.setFont(style)
            label.setBrush(QBrush(theme.qcolor('soft' if offset > 9 else 'accent' if click else 'text')))
            label.setPos(rect.left() + 12, rect.top() + offset)
        self.setToolTip(title + (f'\nClick to make {title} the center' if click else ''))

    def show_state(self, tone):
        """tone is that of a difference in a signal that this component writes, or None."""
        self.setPen(QPen(theme.qcolor(tone or ('box_mark' if self.selected else 'line')),
                         2 if tone or self.selected else 1))

    def paint(self, painter, *_):
        painter.setPen(self.pen())
        painter.setBrush(self.brush())
        painter.drawRoundedRect(self.rect(), 8, 8)

    def mousePressEvent(self, event):
        if self.click and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.click()
        else:
            event.ignore()


def route(start, end):
    """A line from left to right that only goes across and down, with round corners; it turns half way."""
    path = QPainterPath(start)
    middle = (start.x() + end.x()) / 2
    down = end.y() - start.y()
    bend = min(CORNER, abs(down) / 2, abs(end.x() - start.x()) / 2)
    if bend >= 1:
        way = bend if down > 0 else -bend
        path.lineTo(middle - bend, start.y())
        path.quadTo(middle, start.y(), middle, start.y() + way)
        path.lineTo(middle, end.y() - way)
        path.quadTo(middle, end.y(), middle + bend, end.y())
    path.lineTo(end)
    return path


class Link(QGraphicsPathItem):
    """The line of one signal; a click on it or on its text adds the signal to the scope."""

    def __init__(self, start, end, click, selected):
        super().__init__(route(start, end))
        # Points where the signal arrives, so that its direction is seen.
        self.head = QGraphicsPathItem(self)
        arrow = QPainterPath(end)
        arrow.lineTo(end + QPointF(-7, -4))
        arrow.lineTo(end + QPointF(-7, 4))
        arrow.closeSubpath()
        self.head.setPath(arrow)
        self.head.setPen(QPen(Qt.PenStyle.NoPen))
        self.click, self.selected = click, selected
        self.show_state(None)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def show_state(self, tone):
        """tone is that of a difference at the shown time, or None."""
        color = theme.qcolor(tone or ('accent' if self.selected else 'box_line'))
        self.setPen(QPen(color, 3 if tone else 2.4 if self.selected else 1.3))
        self.head.setBrush(QBrush(color))

    def shape(self):
        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        return stroker.createStroke(self.path())

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.click()
        else:
            event.ignore()


class LinkText(QGraphicsSimpleTextItem):
    """The name of a signal, with its value at the right edge of the same row."""

    def __init__(self, click, bold):
        super().__init__()
        self.click = click
        # The widest value so far, so that the name is not cut anew with every value.
        self.room = 0
        font = theme.code_font(strong=bold)
        self.setFont(font)
        self.setZValue(2)
        self.value = QGraphicsSimpleTextItem(self)
        self.value.setFont(font)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.show_state(None)

    def show_state(self, tone):
        # A text of the scene is black unless it is told otherwise, which nobody can read on a dark box.
        self.setBrush(QBrush(theme.qcolor(tone or 'text')))
        self.value.setBrush(QBrush(theme.qcolor(tone or 'soft')))

    def show(self, name, shown, place):
        metrics = QFontMetrics(self.font())
        shown = metrics.elidedText(shown, Qt.TextElideMode.ElideRight, int(place.width() * 0.6))
        room = metrics.horizontalAdvance(shown)
        self.room = max(self.room, room)
        self.setText(metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, int(place.width()) - self.room - 14))
        self.setPos(place.topLeft())
        self.value.setText(shown)
        self.value.setPos(place.width() - room, 0)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.click()
        else:
            event.ignore()


class Connections(QWidget):
    # A line was clicked: the key of its column.
    picked = Signal(str)
    # A component was clicked: its name, or None for the external inputs.
    component_picked = Signal(object)
    # Back (-1) or Forward (1) was clicked.
    travel = Signal(int)
    # A signal was double-clicked: the key of its column, to be looked at in the curves.
    opened = Signal(str)
    # The actions of a signal are asked for: the key of its column and the global position.
    menu_wanted = Signal(str, QPoint)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.tick, self.physical = None, 0, True
        # ('signal', name) or ('component', instance or None for the external inputs).
        self.current = None
        # The clickable items of the shown neighborhood, by component title and by column key.
        self.boxes, self.links, self.texts = {}, {}, []
        self.center_title = ''
        self.back = QToolButton()
        self.back.setText('Back')
        set_icon(self.back, 'left', 'text')
        self.back.setAutoRaise(True)
        self.back.setToolTip('Back to what was shown before')
        self.back.clicked.connect(lambda: self.travel.emit(-1))
        self.forward = QToolButton()
        self.forward.setText('Forward')
        set_icon(self.forward, 'right', 'text')
        self.forward.setAutoRaise(True)
        self.forward.setToolTip('Forward again')
        self.forward.clicked.connect(lambda: self.travel.emit(1))
        self.title = QLabel()
        # A long name must not make the window wider.
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        # What the last press hit. A click draws anew, so that a double click cannot be left to the items.
        self._clicked = None
        # What the room around the drawing was made for (see _make_room), or None.
        self._room = None
        self.view.viewport().installEventFilter(self)
        bar = QHBoxLayout()
        bar.addWidget(self.back)
        bar.addWidget(self.forward)
        bar.addWidget(self.title, 1)
        for text, tip, slot in (('\u2212', 'Zoom out', lambda: self.zoom(1 / SCALE_STEP)),
                                ('+', 'Zoom in', lambda: self.zoom(SCALE_STEP)),
                                ('Fit', 'Show the whole drawing', self.fit)):
            button = QToolButton()
            button.setText(text)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.setAutoRaise(True)
            button.clicked.connect(lambda _=False, chosen=slot: chosen())
            bar.addWidget(button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, theme.GAP)
        layout.setSpacing(theme.TIGHT)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)
        self.set_run(None)

    def set_run(self, run):
        self.run_data = run
        self.current = None
        # The zoom is kept while the same result is looked at.
        self.view.resetTransform()
        self.set_travel(False, False)
        self._draw()

    # -- clicks -----------------------------------------------------------------------

    def signal_at(self, position):
        """The key of the signal drawn at a place of the view, or None."""
        item = self.view.itemAt(position)
        key = next((column.key for column, text, link, _ in self.texts
                    if item is not None and item in (text, text.value, link, link.head)), None)
        if key is None and self.run_data is not None and self.current is not None and self.current[0] == 'signal':
            # The box in the middle stands for the selected signal.
            center = self.boxes.get(self.center_title)
            if item is not None and center is not None and (item is center or item.parentItem() is center):
                key = column_key('signal', self.current[1])
                key = key if key in self.run_data.by_key else None
        return key

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.ContextMenu:
            key = self.signal_at(event.pos())
            if key is not None:
                self.menu_wanted.emit(key, event.globalPos())
                return True
        if event.type() == QEvent.Type.Wheel and self.boxes:
            self._wheel(event)
            return True
        if event.type() == QEvent.Type.MouseButtonPress:
            self._clicked = None
        elif event.type() == QEvent.Type.MouseButtonDblClick and self._clicked:
            (kind, name), self._clicked = self._clicked, None
            if kind == 'signal':
                self.opened.emit(name)
            else:
                self._open_component(name, event.globalPosition().toPoint())
            return True
        return super().eventFilter(watched, event)

    def _wheel(self, event):
        """The wheel as in most drawing tools: up and down, with Shift to the sides, with Ctrl the zoom at the mouse. It
        moves a drawing that fits into the view as well."""
        turn, pixels = event.angleDelta(), event.pixelDelta()
        event.accept()
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            at = event.position()
            place = self.view.viewportTransform().inverted()[0].map(at)
            self.zoom(SCALE_STEP ** ((turn.y() or turn.x()) / 120))
            self._make_room()
            self._scroll(at - self.view.viewportTransform().map(place))
            return
        # With Alt, and on a touchpad, Qt gives the way to the sides itself.
        way = QPointF(pixels) if not pixels.isNull() else QPointF(turn) * WHEEL_STEP / 120
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            way = QPointF(way.x() or way.y(), 0)
        self._make_room()
        self._scroll(way)

    def _scroll(self, way):
        """Move the drawing by a distance in pixels of the view."""
        for bar, distance in ((self.view.horizontalScrollBar(), way.x()), (self.view.verticalScrollBar(), way.y())):
            if round(distance):
                bar.setValue(bar.value() - round(distance))

    def _make_room(self):
        """Let the view go beyond the drawing, of which a part stays in it. Nothing moves by that, and nothing is done
        while there is room already: a pixel of rounding at every step of the wheel would add up."""
        view = self.view
        needed = view.transform().m11(), view.viewport().size(), self.scene.sceneRect()
        if needed == self._room:
            return
        corner = needed[2].topLeft()
        before = view.viewportTransform().map(corner)
        scale, size, area = needed
        wide, high = (max(length - KEPT_IN_VIEW, 0) / scale for length in (size.width(), size.height()))
        # Only the view gets room around the drawing: Fit and the export still take the drawing itself.
        view.setSceneRect(area.adjusted(-wide, -high, wide, high))
        self._scroll(before - view.viewportTransform().map(corner))
        # The scroll bars that appear with the room make the view smaller; that is no reason to make it again.
        self._room = scale, view.viewport().size(), area

    def _click_signal(self, key):
        self._clicked = ('signal', key)
        self.picked.emit(key)

    def _click_component(self, instance):
        self._clicked = ('component', instance)
        self.component_picked.emit(instance)

    def outputs(self, instance):
        """The signals that a component writes, or for None the external inputs."""
        return [column for column in self.run_data.columns if column.kind == 'signal' and column.writer == instance]

    def _open_component(self, instance, position):
        """One signal is opened at once; of several the user chooses, so that none is plotted unasked."""
        outputs = self.outputs(instance)
        if len(outputs) == 1:
            self.opened.emit(outputs[0].key)
        elif outputs:
            self.menu = QMenu(self)
            for column in outputs:
                self.menu.addAction(f'Show {column.label} in Scope', lambda key=column.key: self.opened.emit(key))
            self.menu.popup(position)

    # -- navigation -------------------------------------------------------------------

    def show_column(self, key):
        """Show the neighborhood of a signal, or of the component that a call or variable belongs to."""
        column = self.run_data.by_key.get(key) if self.run_data else None
        if column is None or column.kind == 'logged':
            return
        if column.kind == 'signal':
            self.show_signal(column.signal)
        else:
            # A stub response belongs to no component; the one that reads it is shown.
            self.show_component(column.writer or column.readers[0])

    def show_signal(self, name):
        self._go(('signal', name))

    def show_component(self, instance):
        self._go(('component', instance))

    def _go(self, target):
        if target != self.current:
            self.current = target
            self._draw()

    def set_travel(self, back, forward):
        self.back.setEnabled(back)
        self.forward.setEnabled(forward)

    def renew(self):
        self._draw()

    # -- drawing ----------------------------------------------------------------------

    def zoom(self, factor):
        scale = self.view.transform().m11()
        wanted = min(max(scale * factor, LEAST_SCALE), MOST_SCALE)
        self.view.scale(wanted / scale, wanted / scale)

    def fit(self):
        """The whole drawing; a small one is not blown up."""
        self.view.resetTransform()
        self.view.setSceneRect(QRectF())
        self._room = None
        area = self.scene.sceneRect()
        if area.width() > self.view.viewport().width() or area.height() > self.view.viewport().height():
            self.view.fitInView(area, Qt.AspectRatioMode.KeepAspectRatio)

    def hidden_neighbors(self, instance, shown):
        """How many other components are connected to one and are not in the drawing."""
        run = self.run_data
        connected = {*run.feeders(instance), *run.consumers(instance)} & set(run.composition['components'])
        return len(connected - shown - {instance})

    def neighborhood(self):
        """Return (center title, subtitle, {source title: columns}, {reader title: columns}, selected signal)."""
        run = self.run_data
        kind, name = self.current
        if kind == 'signal':
            writer = run.writer(name)
            right = run.downstream(name)
            selected = name
            if writer is None:
                return name, 'external input', {}, right, selected
            left = run.feeders(writer)
            return writer, f'writes {name}', left, right, selected
        if name is None:
            return EXTERNAL_INPUTS, '', {}, run.consumers(None), None
        return name, 'component', run.feeders(name), run.consumers(name), None

    def _canvas(self):
        """A dotted background, as of a drawing board."""
        tile = QPixmap(16, 16)
        tile.fill(theme.qcolor('canvas'))
        painter = QPainter(tile)
        painter.fillRect(7, 7, 2, 2, theme.qcolor('dots'))
        painter.end()
        return QBrush(tile)

    def _draw(self):
        self.view.setBackgroundBrush(self._canvas())
        self.scene.clear()
        self.boxes, self.links, self.texts = {}, {}, []
        # Component -> the columns that it writes and that are drawn, whose difference marks its box.
        self.written, self.delta = {}, None
        self.center_title = ''
        if self.run_data is None or self.current is None:
            self.title.setText('Select a signal to see who writes and who reads it.')
            return
        title, subtitle, left, right, selected = self.neighborhood()
        self.center_title = title
        kind, name = self.current
        if kind == 'signal':
            writer = self.run_data.writer(name)
            self.title.setText(f'{name}: written by {writer}' if writer else f'{name}: external input, no writer')
        else:
            unread = len(self.run_data.unread(name))
            self.title.setText(f'{title}: what it reads and who reads from it'
                               + (f' ({unread} more connected, not read)' if unread else ''))

        # The neighborhood fills the width of the view, so that no scrolling to the side is needed.
        # Room for the vertical scroll bar is kept, whether it is there yet or not.
        width = max(self.view.width() - self.view.verticalScrollBar().sizeHint().width() - 16, 400)
        center_width = min(max(width * 0.22, 130), 220)
        gap = min(GAP, width * 0.09)
        side_width = min(max((width - center_width - 2 * gap) / 2, 100), 320)

        def side_height(groups):
            return sum(HEADER + len(columns) * ROW + FOOT + BOX_SPACE for columns in groups.values()) - BOX_SPACE

        # In the middle of its neighbors, but in view when there are more of them than fit.
        height = min(max(side_height(left), side_height(right), CENTER_HEIGHT), max(self.view.height() - 16, CENTER_HEIGHT))
        center = QRectF(-center_width / 2, (height - CENTER_HEIGHT) / 2, center_width, CENTER_HEIGHT)
        self.boxes[title] = Box(center, title, subtitle, None, selected=True)
        self.scene.addItem(self.boxes[title])
        self.delta = QGraphicsSimpleTextItem()
        self.delta.setFont(theme.code_font(strong=True))
        self.delta.setPos(center.left() + 12, center.bottom() + 4)
        self.scene.addItem(self.delta)
        shown = {title, *left, *right}
        if left:
            self._port(QPointF(center.left(), center.center().y()))
        if right:
            self._port(QPointF(center.right(), center.center().y()))
        for groups, side in ((left, -1), (right, 1)):
            top = 0
            inner = side * (center_width / 2 + gap)
            x = inner - side_width if side < 0 else inner
            # The box that holds the selected signal comes first.
            for source, columns in sorted(groups.items(), key=lambda item: all(c.signal != selected for c in item[1])):
                box_height = HEADER + len(columns) * ROW + FOOT
                box = self._neighbor(source, side, QRectF(x, top, side_width, box_height))
                if source in self.run_data.composition['components']:
                    self._more(box, self.hidden_neighbors(source, shown))
                if side < 0:
                    self.written[box] = columns
                for row, column in enumerate(columns):
                    y = top + HEADER + row * ROW + ROW / 2
                    middle = center.center().y()
                    start = QPointF(inner, y) if side < 0 else QPointF(center_width / 2, middle)
                    end = QPointF(-center_width / 2, middle) if side < 0 else QPointF(inner, y)
                    self._link(column, start, end, QRectF(x + 12, y - 9, side_width - 24, 18),
                               column.signal == selected)
                    self._port(QPointF(inner, y))
                    if side > 0:
                        self.written.setdefault(self.boxes[title], []).append(column)
                top += box_height + BOX_SPACE
        self.refresh(self.tick, self.physical)
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-4, -4, 4, 4))
        # Whatever is drawn anew starts at its place, without the room that the wheel made.
        self.view.setSceneRect(QRectF())
        self._room = None
        self.view.verticalScrollBar().setValue(0)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout().activate()
        self._draw()

    def showEvent(self, event):
        super().showEvent(event)
        self.layout().activate()
        self._draw()

    def _neighbor(self, source, side, rect):
        click = None
        if source is None:
            title = EXTERNAL_INPUTS if side < 0 else EXTERNAL_OUTPUTS
            if side < 0:
                click = lambda: self._click_component(None)  # noqa: E731
        elif source == IRVS:
            title = 'Own IRVs'
        elif source == UNREAD:
            title = 'Not read by any component'
        elif source.startswith('service '):
            title = source.removeprefix('service ')
        else:
            title = source
            click = lambda instance=source: self._click_component(instance)  # noqa: E731
        key = title if title not in self.boxes else f'{title} (reader)'
        self.boxes[key] = Box(rect, title, '', click)
        self.scene.addItem(self.boxes[key])
        return self.boxes[key]

    def _port(self, place):
        port = self.scene.addEllipse(place.x() - 3, place.y() - 3, 6, 6, QPen(theme.qcolor('box_line')),
                                     QBrush(theme.qcolor('base')))
        port.setZValue(1)

    def _more(self, box, count):
        """Said in the title row of a neighbor; a click on the box shows them."""
        if not count:
            return
        label = QGraphicsSimpleTextItem(f'+{count} more', box)
        label.setBrush(QBrush(theme.qcolor('soft')))
        rect = box.rect()
        label.setPos(rect.right() - label.boundingRect().width() - 10, rect.top() + 9)
        box.setToolTip(f'{box.toolTip()}\n{count} more connected component{"" if count == 1 else "s"}')

    def _link(self, column, start, end, place, selected):
        click = lambda key=column.key: self._click_signal(key)  # noqa: E731
        link = Link(start, end, click, selected)
        text = LinkText(click, selected)
        self.scene.addItem(link)
        self.scene.addItem(text)
        self.links[column.key] = link
        # A signal with several readers has a link to each of them.
        self.texts.append((column, text, link, place))

    def refresh(self, tick, physical=True):
        """Show the values at a tick next to the signals; a hidden drawing does that when it is shown."""
        self.tick, self.physical = tick, physical
        run = self.run_data
        if run is None or not self.isVisible():
            return
        for column, text, link, place in self.texts:
            tick = min(tick, run.ticks - 1)
            sample = run.sample(column, tick)
            value = sample.physical if physical else sample.raw
            shown = 'no value' if value is None else enum_text(column, value)
            if column.unit and physical and value is not None:
                shown += f' {column.unit}'
            tone = self._tone(column, tick)
            text.show(column.label, shown, place)
            for item in (text, link):
                item.show_state(tone)
            text.setToolTip(f'{column.name} = {shown}\nClick to add it to the scope, double click to open it there')
        self._mark_boxes(min(tick, run.ticks - 1) if self.texts else min(self.tick, run.ticks - 1))

    def _tone(self, column, tick):
        run = self.run_data
        return 'bad' if tick in run.marked_ticks(column, MISMATCH) else \
            'change' if tick in run.marked_ticks(column, CHANGE) else None

    def _mark_boxes(self, tick):
        """A component whose drawn output differs at this tick has a border of that color, and the selected signal says
        by how much."""
        for box, columns in self.written.items():
            tones = [self._tone(column, tick) for column in columns]
            box.show_state('bad' if 'bad' in tones else 'change' if 'change' in tones else None)
        if self.delta is None:
            return
        kind, name = self.current
        column = self.run_data.by_key.get(column_key('signal', name)) if kind == 'signal' else None
        tone = column and self._tone(column, tick)
        text = ''
        if tone:
            sample = self.run_data.sample(column, tick)
            value = sample.physical if self.physical else sample.raw
            if tone == 'bad':
                # The marker may come from a limit rather than the equality at this tick.
                other = None if self.run_data.limit_text(column, tick) else converted(
                    column, sample.expected, self.physical)
            else:
                other = sample.baseline
                if other is not None and not self.physical:
                    other = self.run_data.baseline(column, physical=False)[tick]
            if value is not None and other is not None and not column.enum:
                unit = f' {column.unit}' if column.unit and self.physical else ''
                text = f'\u0394 {"+" if value > other else ""}{number_text(value - other, 6)}{unit}'
        self.delta.setText(text)
        self.delta.setBrush(QBrush(theme.qcolor(tone or 'soft')))
