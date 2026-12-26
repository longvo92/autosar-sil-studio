"""One neighborhood of the composition: what feeds a component on the left, who reads from it on the right."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QFont, QFontMetrics, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget)

from studio import theme
from studio.model import IRVS, UNREAD, number_text


ROW, HEADER = 20, 22
# The space that a line takes between a neighbor and the center.
GAP = 46
BOX_SPACE = 8
EXTERNAL_INPUTS, EXTERNAL_OUTPUTS = 'External inputs', 'External outputs'


class Box(QGraphicsRectItem):
    """A component with its title; a click on a neighbor makes it the center."""

    def __init__(self, rect, title, subtitle, click, selected=False):
        super().__init__(rect)
        self.click = click
        self.setPen(QPen(theme.qcolor('box_mark' if selected else 'box_line'), 2.2 if selected else 1.1))
        self.setBrush(QBrush(theme.qcolor('box_center' if selected else 'box_near' if click else 'box')))
        if click:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        font = QFont()
        font.setBold(True)
        for text, style, offset in ((title, font, 3), (subtitle, QFont(), 20)):
            if not text or offset + 14 > rect.height():
                continue
            label = QGraphicsSimpleTextItem(QFontMetrics(style).elidedText(text, Qt.TextElideMode.ElideMiddle,
                                                                          int(rect.width()) - 14), self)
            label.setFont(style)
            label.setBrush(QBrush(theme.qcolor('soft' if offset > 3 else 'busy' if click else 'text')))
            label.setPos(rect.left() + 7, rect.top() + offset)
        self.setToolTip(title + (f'\nClick to make {title} the center' if click else ''))

    def mousePressEvent(self, event):
        if self.click and event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.click()
        else:
            event.ignore()


class Link(QGraphicsPathItem):
    """The line of one signal; a click on it or on its text adds the signal to the scope."""

    def __init__(self, start, end, click, selected):
        path = QPainterPath(start)
        path.lineTo(end)
        path.moveTo(end + QPointF(-7, -4))
        path.lineTo(end)
        path.lineTo(end + QPointF(-7, 4))
        super().__init__(path)
        self.click = click
        self.hit = QPainterPath(start)
        self.hit.lineTo(end)
        self.setPen(QPen(theme.qcolor('accent' if selected else 'box_line'), 2.4 if selected else 1.3))
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def shape(self):
        stroker = QPainterPathStroker()
        stroker.setWidth(10)
        return stroker.createStroke(self.hit)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.click()
        else:
            event.ignore()


class LinkText(QGraphicsSimpleTextItem):
    def __init__(self, click):
        super().__init__()
        self.click = click
        self.setCursor(Qt.CursorShape.PointingHandCursor)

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
        self.back.setArrowType(Qt.ArrowType.LeftArrow)
        self.back.setToolTip('Back to what was shown before')
        self.back.clicked.connect(lambda: self.travel.emit(-1))
        self.forward = QToolButton()
        self.forward.setText('Forward')
        self.forward.setArrowType(Qt.ArrowType.RightArrow)
        self.forward.setToolTip('Forward again')
        self.forward.clicked.connect(lambda: self.travel.emit(1))
        self.title = QLabel()
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        bar = QHBoxLayout()
        bar.addWidget(self.back)
        bar.addWidget(self.forward)
        bar.addWidget(self.title, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)
        self.set_run(None)

    def set_run(self, run):
        self.run_data = run
        self.current = None
        self.set_travel(False, False)
        self._draw()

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

    def _draw(self):
        self.scene.clear()
        self.boxes, self.links, self.texts = {}, {}, []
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
        width = max(self.view.width() - self.view.verticalScrollBar().sizeHint().width() - 16, 480)
        center_width = min(max(width * 0.22, 130), 220)
        side_width = min(max((width - center_width - 2 * GAP) / 2, 150), 320)

        def side_height(groups):
            return sum(HEADER + len(columns) * ROW + BOX_SPACE for columns in groups.values()) - BOX_SPACE

        height = max(side_height(left), side_height(right), HEADER + 2 * ROW)
        center = QRectF(-center_width / 2, 0, center_width, height)
        self.boxes[title] = Box(center, title, subtitle, None, selected=True)
        self.scene.addItem(self.boxes[title])
        for groups, side in ((left, -1), (right, 1)):
            top = 0
            inner = side * (center_width / 2 + GAP)
            x = inner - side_width if side < 0 else inner
            # The box that holds the selected signal comes first.
            for source, columns in sorted(groups.items(), key=lambda item: all(c.signal != selected for c in item[1])):
                box_height = HEADER + len(columns) * ROW
                self._neighbor(source, side, QRectF(x, top, side_width, box_height))
                for row, column in enumerate(columns):
                    y = top + HEADER + row * ROW + ROW / 2
                    start = QPointF(inner if side < 0 else center_width / 2, y)
                    end = QPointF(-center_width / 2 if side < 0 else inner, y)
                    self._link(column, start, end, QRectF(x + 6, y - 8, side_width - 12, 16),
                               column.signal == selected)
                top += box_height + BOX_SPACE
        self.refresh(self.tick, self.physical)
        self.scene.setSceneRect(self.scene.itemsBoundingRect().adjusted(-4, -4, 4, 4))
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
                click = lambda: self.component_picked.emit(None)  # noqa: E731
        elif source == IRVS:
            title = 'Own IRVs'
        elif source == UNREAD:
            title = 'Not read by any component'
        elif source.startswith('service '):
            title = source.removeprefix('service ')
        else:
            title = source
            click = lambda instance=source: self.component_picked.emit(instance)  # noqa: E731
        key = title if title not in self.boxes else f'{title} (reader)'
        self.boxes[key] = Box(rect, title, '', click)
        self.scene.addItem(self.boxes[key])

    def _link(self, column, start, end, place, selected):
        click = lambda key=column.key: self.picked.emit(key)  # noqa: E731
        link = Link(start, end, click, selected)
        text = LinkText(click)
        text.setZValue(2)
        if selected:
            font = QFont()
            font.setBold(True)
            text.setFont(font)
            text.setBrush(QBrush(theme.qcolor('busy')))
        self.scene.addItem(link)
        self.scene.addItem(text)
        self.links[column.key] = link
        self.texts.append((column, text, place))

    def refresh(self, tick, physical=True):
        """Show the values at a tick next to the signals; a hidden drawing does that when it is shown."""
        self.tick, self.physical = tick, physical
        run = self.run_data
        if run is None or not self.isVisible():
            return
        for column, text, place in self.texts:
            sample = run.sample(column, min(tick, run.ticks - 1))
            value = sample.physical if physical else sample.raw
            shown = 'no value' if value is None else sample.text or number_text(value)
            if column.unit and physical and value is not None:
                shown += f' {column.unit}'
            metrics = QFontMetrics(text.font())
            suffix = f' = {shown}'
            label = metrics.elidedText(column.label, Qt.TextElideMode.ElideMiddle,
                                       int(place.width()) - metrics.horizontalAdvance(suffix) - 4) + suffix
            text.setText(label)
            text.setToolTip(f'{column.name} = {shown}\nClick to add it to the scope')
            text.setPos(place.topLeft())
