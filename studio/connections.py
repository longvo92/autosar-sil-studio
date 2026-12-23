"""One neighborhood of the composition: what feeds a component on the left, who reads from it on the right."""
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget)

from studio.model import IRVS, number_text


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
        self.setPen(QPen(QColor('#c4440f' if selected else '#8b8b86'), 2.2 if selected else 1.1))
        self.setBrush(QBrush(QColor('#fff6dd' if selected else '#f1f1ee' if click else '#ffffff')))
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
            label.setBrush(QBrush(QColor('#5c5c59' if offset > 3 else '#00497a' if click else '#191919')))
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
        self.setPen(QPen(QColor('#00619f' if selected else '#8b8b86'), 2.4 if selected else 1.3))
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
    # A line was clicked: the column key to add to the scope.
    picked = Signal(str)
    # Another neighborhood is shown: 'signal' or 'component', and its name (None for the external inputs).
    moved = Signal(str, object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.tick, self.physical = None, 0, True
        # ('signal', name) or ('component', instance or None for the external inputs).
        self.current = None
        self.history, self.position = [], -1
        # The clickable items of the shown neighborhood, by component title and by column key.
        self.boxes, self.links, self.texts = {}, {}, []
        self.center_title = ''
        self.back = QToolButton()
        self.back.setText('Back')
        self.back.setArrowType(Qt.ArrowType.LeftArrow)
        self.back.setToolTip('Previous neighborhood')
        self.back.clicked.connect(lambda: self._travel(-1))
        self.forward = QToolButton()
        self.forward.setText('Forward')
        self.forward.setArrowType(Qt.ArrowType.RightArrow)
        self.forward.setToolTip('Next neighborhood')
        self.forward.clicked.connect(lambda: self._travel(1))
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
        self.current, self.history, self.position = None, [], -1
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
            self.show_component(column.writer)

    def show_signal(self, name):
        self._go(('signal', name))

    def show_component(self, instance):
        self._go(('component', instance))

    def _go(self, target):
        if target == self.current:
            return
        self.history[self.position + 1:] = [target]
        self.position = len(self.history) - 1
        self.current = target
        self._draw()
        self.moved.emit(*target)

    def _travel(self, delta):
        position = self.position + delta
        if 0 <= position < len(self.history):
            self.position, self.current = position, self.history[position]
            self._draw()
            self.moved.emit(*self.current)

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
        self.back.setEnabled(self.position > 0)
        self.forward.setEnabled(0 <= self.position < len(self.history) - 1)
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
            self.title.setText(f'{title}: what it reads and who reads from it')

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
                click = lambda: self.show_component(None)  # noqa: E731
        elif source == IRVS:
            title = 'Own IRVs'
        elif source.startswith('service '):
            title = source.removeprefix('service ')
        else:
            title = source
            click = lambda instance=source: self.show_component(instance)  # noqa: E731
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
            text.setBrush(QBrush(QColor('#00497a')))
        self.scene.addItem(link)
        self.scene.addItem(text)
        self.links[column.key] = link
        self.texts.append((column, text, place))

    def refresh(self, tick, physical=True):
        """Show the values at a tick next to the signals."""
        self.tick, self.physical = tick, physical
        run = self.run_data
        if run is None:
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
