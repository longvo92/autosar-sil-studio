"""One neighborhood of the composition: what feeds a component on the left, who reads from it on the right."""
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QFont, QFontMetrics, QPainter, QPainterPath, QPainterPathStroker, QPen
from PySide6.QtWidgets import (QGraphicsPathItem, QGraphicsRectItem, QGraphicsScene, QGraphicsSimpleTextItem,
                               QGraphicsView, QHBoxLayout, QLabel, QMenu, QToolButton, QVBoxLayout,
                               QWidget)

from studio import theme
from studio.icons import set_icon
from studio.model import CHANGE, IRVS, MISMATCH, UNREAD
from studio.values import enum_text


ROW, HEADER, FOOT = 26, 34, 6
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
        self.click = click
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


class Link(QGraphicsPathItem):
    """The line of one signal; a click on it or on its text adds the signal to the scope."""

    def __init__(self, start, end, click, selected):
        path = QPainterPath(start)
        middle = QPointF((end.x() - start.x()) / 2, 0)
        path.cubicTo(start + middle, end - middle, end)
        super().__init__(path)
        self.click, self.selected = click, selected
        self.show_state(None)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def show_state(self, tone):
        """tone is that of a difference at the shown time, or None."""
        self.setPen(QPen(theme.qcolor(tone or ('accent' if self.selected else 'box_line')),
                         3 if tone else 2.4 if self.selected else 1.3))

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
        self.setText(metrics.elidedText(name, Qt.TextElideMode.ElideMiddle, int(place.width()) - room - 14))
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
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.view.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        # What the last press hit. A click draws anew, so that a double click cannot be left to the items.
        self._clicked = None
        self.view.viewport().installEventFilter(self)
        bar = QHBoxLayout()
        bar.addWidget(self.back)
        bar.addWidget(self.forward)
        bar.addWidget(self.title, 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, theme.GAP)
        layout.setSpacing(theme.TIGHT)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)
        self.set_run(None)

    def set_run(self, run):
        self.run_data = run
        self.current = None
        self.set_travel(False, False)
        self._draw()

    # -- clicks -----------------------------------------------------------------------

    def eventFilter(self, watched, event):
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
        for groups, side in ((left, -1), (right, 1)):
            top = 0
            inner = side * (center_width / 2 + gap)
            x = inner - side_width if side < 0 else inner
            # The box that holds the selected signal comes first.
            for source, columns in sorted(groups.items(), key=lambda item: all(c.signal != selected for c in item[1])):
                box_height = HEADER + len(columns) * ROW + FOOT
                self._neighbor(source, side, QRectF(x, top, side_width, box_height))
                for row, column in enumerate(columns):
                    y = top + HEADER + row * ROW + ROW / 2
                    middle = center.center().y()
                    start = QPointF(inner, y) if side < 0 else QPointF(center_width / 2, middle)
                    end = QPointF(-center_width / 2, middle) if side < 0 else QPointF(inner, y)
                    self._link(column, start, end, QRectF(x + 12, y - 9, side_width - 24, 18),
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
            tone = 'bad' if tick in run.marked_ticks(column, MISMATCH) else \
                'change' if tick in run.marked_ticks(column, CHANGE) else None
            text.show(column.label, shown, place)
            for item in (text, link):
                item.show_state(tone)
            text.setToolTip(f'{column.name} = {shown}\nClick to add it to the scope')
