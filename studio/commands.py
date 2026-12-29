"""Every action of the window by its name, for a person who does not know in which menu it is, and the tests and
signals by theirs (Ctrl+K)."""
from typing import NamedTuple

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QBrush, QKeySequence
from PySide6.QtWidgets import (QDialog, QHeaderView, QLineEdit, QPushButton, QSizePolicy, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from studio import theme
from studio.icons import set_icon

ROWS = 16
LIST_WIDTH = 640
# Behind this word the tooltip of an action says why it cannot run now.
WHY = 'Not available: '
WORDS_ROLE, ACTION_ROLE, SEARCH_ROLE = (Qt.ItemDataRole.UserRole + number for number in range(3))


class Found(NamedTuple):
    """Something else than an action that a search finds; go brings it up."""
    text: str
    # Behind the name, such as a verdict or the component that writes a signal.
    note: str
    # What finds it besides its name.
    words: str
    icon: object
    go: object


class CommandBox(QWidget):
    """The free part of the toolbar, with a box in the middle of the window from which the list of commands opens."""

    # As wide as the field of the list, which opens exactly over it.
    MOST = LIST_WIDTH - 2 * theme.SPACE
    # Narrower than this the box leaves the middle of the window rather than shrink further.
    LEAST = 220

    def __init__(self, tip, pressed):
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(105)
        self.button = QPushButton(self)
        self.button.setProperty('commandbox', True)
        self.button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.button.setToolTip(tip)
        self.button.setAccessibleName('Commands')
        set_icon(self.button, 'search', 'header_soft')
        self.button.clicked.connect(lambda: pressed())

    def place(self):
        """Put the box in the middle of the window, as far as the buttons beside it leave room."""
        room, middle = self.width(), self.mapFrom(self.window(), self.window().rect().center()).x()
        width = 2 * min(middle, room - middle)
        if width < self.LEAST:
            width = min(self.LEAST, room)
        width = min(width, self.MOST)
        left = min(max(middle - width // 2, 0), room - width)
        height = self.button.sizeHint().height()
        self.button.setText('Search or run   Ctrl+K' if width >= self.LEAST else 'Commands')
        self.button.setGeometry(left, (self.height() - height) // 2, width, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.place()


class Commands(QDialog):
    """A field and the actions, tests and signals that hold its words; Enter runs the marked one."""

    def __init__(self, groups, parent=None, found=()):
        """groups are (title, [action, ...]), found are (title, [Found, ...]), which only a search lists."""
        super().__init__(parent, Qt.WindowType.Popup)
        self.setProperty('popup', True)
        self.targets = []
        self.field = QLineEdit()
        self.field.setPlaceholderText('Search commands, tests and signals')
        self.field.setClearButtonEnabled(True)
        self.list = QTreeWidget()
        # Before it measures its lines, whose height comes from the style.
        self.list.ensurePolished()
        self.list.setColumnCount(2)
        self.list.setHeaderHidden(True)
        self.list.setRootIsDecorated(False)
        self.list.setIndentation(0)
        self.list.setUniformRowHeights(True)
        self.list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.list.header().setStretchLastSection(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.list.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.SPACE, theme.SPACE, theme.SPACE)
        layout.setSpacing(theme.GAP)
        layout.addWidget(self.field)
        layout.addWidget(self.list)
        # (line with the title of a group, the lines below it)
        self.groups = []
        for title, actions in groups:
            self._head(title)
            for action in actions:
                text, tip = action.text().replace('&', ''), action.toolTip()
                ready = action.isEnabled()
                # What cannot run now stays in the list and says why.
                item = self._line(text, action.shortcut().toString(
                    QKeySequence.SequenceFormat.NativeText) if ready else tip.rpartition(WHY)[2].rstrip('.')
                    if WHY in tip else '', action.icon(), tip, f'{text} {tip}', action)
                item.setDisabled(not ready)
                # A choice of the look, such as a theme or a hidden panel, is listed for a search only.
                item.setData(0, SEARCH_ROLE, action.isCheckable())
        for title, entries in found:
            self._head(title)
            for entry in entries:
                item = self._line(entry.text, entry.note, entry.icon, entry.text, f'{entry.text} {entry.words}', entry)
                item.setData(0, SEARCH_ROLE, True)
        self.field.textChanged.connect(lambda _: self.filter())
        self.field.returnPressed.connect(self.run)
        self.field.installEventFilter(self)
        self.list.itemClicked.connect(lambda item, _: self.run(item))
        self.filter()
        self.resize(LIST_WIDTH, 72 + ROWS * max(self.list.sizeHintForRow(0), 18))

    def _head(self, title):
        head = QTreeWidgetItem(self.list, [title])
        head.setFlags(Qt.ItemFlag.NoItemFlags)
        font = head.font(0)
        font.setWeight(theme.STRONG)
        head.setFont(0, font)
        head.setForeground(0, QBrush(theme.qcolor('soft')))
        self.groups.append((head, []))

    def _line(self, text, note, picture, tip, words, target):
        item = QTreeWidgetItem(self.list, [text, note])
        item.setIcon(0, picture)
        item.setToolTip(0, tip)
        item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        item.setForeground(1, QBrush(theme.qcolor('soft')))
        item.setData(0, WORDS_ROLE, words.casefold())
        item.setData(0, ACTION_ROLE, len(self.targets))
        self.targets.append(target)
        self.groups[-1][1].append(item)
        return item

    def open_over(self, box):
        """Show the list with its field where the box is, inside the screen; at the top of the window without a box."""
        self.layout().activate()
        window = self.parentWidget()
        place = box or window
        corner = place.mapToGlobal(place.rect().topLeft())
        x = corner.x() + (place.width() - self.width()) // 2
        y = corner.y() + ((box.height() - self.field.height()) // 2 - self.field.y() if box else theme.GAP)
        area = place.screen().availableGeometry()
        self.setGeometry(max(min(x, area.right() + 1 - self.width()), area.left()),
                         max(min(y, area.bottom() + 1 - self.height()), area.top()), self.width(), self.height())
        self.show()
        self.field.setFocus()

    def _items(self):
        """The lines that can be chosen, without the titles between them."""
        return [item for _, items in self.groups for item in items]

    def names(self):
        """The commands that are shown now."""
        return [item.text(0) for item in self._items() if not item.isHidden()]

    def filter(self):
        words = self.field.text().casefold().split()
        for item in self._items():
            # Without a word only what can run now is listed; a search finds the others too, with the reason.
            item.setHidden(not all(word in item.data(0, WORDS_ROLE) for word in words) if words else
                           item.isDisabled() or item.data(0, SEARCH_ROLE))
        for head, items in self.groups:
            head.setHidden(all(item.isHidden() for item in items))
        # A hit in the name counts more than one in the description.
        ready = [item for item in self._items() if not item.isHidden() and not item.isDisabled()]
        named = [item for item in ready if all(word in item.text(0).casefold() for word in words)]
        self.list.setCurrentItem(next(iter(named or ready), None))

    def step(self, delta):
        ready = [item for item in self._items() if not item.isHidden() and not item.isDisabled()]
        if ready:
            current = self.list.currentItem()
            self.list.setCurrentItem(ready[(ready.index(current) + delta) % len(ready) if current in ready else 0])

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self.step(-1 if event.key() == Qt.Key.Key_Up else 1)
            return True
        return super().eventFilter(watched, event)

    def run(self, item=None):
        item = item or self.list.currentItem()
        if item is None or item.isDisabled() or item.data(0, ACTION_ROLE) is None:
            return
        target = self.targets[item.data(0, ACTION_ROLE)]
        self.close()
        # After the click is over: a command may open a dialog, whose event loop deletes this window, and Qt would go on
        # with the click in a list that is gone.
        if isinstance(target, Found):
            QTimer.singleShot(0, self.parentWidget(), target.go)
        else:
            QTimer.singleShot(0, target, target.trigger)
