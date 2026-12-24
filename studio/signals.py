"""The signal list: every signal once, under the component that writes it, with search, filters and check boxes that
pin a signal to the scope."""
from functools import lru_cache
import json

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QHBoxLayout, QLineEdit, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from studio.icons import icon
from studio.model import CHANGE, MISMATCH
from studio.names import shorten
from studio.scope import KEYS_MIME


KEY_ROLE = Qt.ItemDataRole.UserRole
TEXT_ROLE = Qt.ItemDataRole.UserRole + 1
NAME_ROLE = Qt.ItemDataRole.UserRole + 2
ALL, DIFFERENT, IN_SCOPE = 'all', 'different', 'scope'
# With more signals than this the groups start closed, except those with a difference.
LONG_LIST = 60
# The frame of a check box.
FRAME = '#7a7a76'


class Search(QLineEdit):
    """Enter shows the first hit, Escape clears the field."""

    entered = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.entered.emit()
        elif event.key() == Qt.Key.Key_Escape and self.text():
            self.clear()
        else:
            super().keyPressEvent(event)


class Boxes(QStyledItemDelegate):
    """Draws a clear frame around the check boxes; that of the style can hardly be seen on white."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        option = QStyleOptionViewItem(option)
        self.initStyleOption(option, index)
        if option.features & QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator:
            box = option.widget.style().subElementRect(QStyle.SubElement.SE_ItemViewItemCheckIndicator, option,
                                                       option.widget)
            painter.setPen(QColor(FRAME))
            painter.drawRect(box.adjusted(0, 0, -1, -1))


class Tree(QTreeWidget):
    """A click on a check box pins or unpins and does nothing else: the selection, and with it what is shown, stays."""

    resized = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boxed, self._pressed = False, False
        self.setItemDelegate(Boxes(self))

    def box_at(self, position):
        """The item whose check box is at a position, or None."""
        item = self.itemAt(position)
        if item is None or not item.data(0, KEY_ROLE):
            return None
        width = self.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth) + 6
        left = self.visualItemRect(item).left()
        return item if left <= position.x() < left + width else None

    def mousePressEvent(self, event):
        item = self.box_at(event.position().toPoint())
        self._boxed = item is not None and event.button() == Qt.MouseButton.LeftButton
        if self._boxed:
            self.setFocus()
            item.setCheckState(0, Qt.CheckState.Unchecked if item.checkState(0) == Qt.CheckState.Checked
                               else Qt.CheckState.Checked)
        else:
            self._pressed = True
            super().mousePressEvent(event)
            self._pressed = False

    def mouseDoubleClickEvent(self, event):
        # The second click of a quick pair toggles the box again.
        if self.box_at(event.position().toPoint()) is not None:
            self.mousePressEvent(event)
        else:
            super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event):
        if not self._boxed:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._boxed:
            self._boxed = False
        else:
            self._pressed = True
            super().mouseReleaseEvent(event)
            self._pressed = False

    def scrollTo(self, index, hint=QAbstractItemView.ScrollHint.EnsureVisible):
        # A row that is only partly in view must not move away from under the mouse that clicks it.
        if not self._pressed:
            super().scrollTo(index, hint)

    def mimeTypes(self):
        return [KEYS_MIME]

    def mimeData(self, items):
        keys = []
        for item in items:
            keys.extend(leaf_keys(item))
        if not keys:
            return None
        data = QMimeData()
        data.setData(KEYS_MIME, json.dumps(list(dict.fromkeys(keys))).encode())
        return data

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


def leaf_keys(item):
    key = item.data(0, KEY_ROLE)
    if key:
        return [key]
    return [key for index in range(item.childCount()) if not item.child(index).isHidden()
            for key in leaf_keys(item.child(index))]


class SignalList(QWidget):
    # A check box of a signal was changed: (column key, checked).
    toggled = Signal(str, bool)
    selected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.search = Search()
        self.search.setPlaceholderText('Search signals and components  (Ctrl+F)')
        self.search.setToolTip('Words of a signal or component name, in any order. Enter shows the first hit, Escape '
                               'clears (Ctrl+F)')
        self.search.setClearButtonEnabled(True)
        self.filters, self.buttons = QButtonGroup(self), {}
        row = QHBoxLayout()
        row.setSpacing(2)
        for name, text in ((ALL, 'All'), (DIFFERENT, 'Different'), (IN_SCOPE, 'In scope')):
            button = QToolButton()
            button.setText(text)
            button.setCheckable(True)
            self.filters.addButton(button)
            self.buttons[name] = button
            row.addWidget(button)
        row.addStretch(1)
        self.buttons[ALL].setChecked(True)
        self.buttons[ALL].setToolTip('Every signal')
        self.buttons[IN_SCOPE].setToolTip('The signals that the scope plots')
        self.tree = Tree()
        self.tree.setHeaderHidden(True)
        self.tree.setDragEnabled(True)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(14)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        # Always there, so that filtering does not change the width and with it every shortened name.
        self.tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        layout.addWidget(self.search)
        layout.addLayout(row)
        layout.addWidget(self.tree, 1)
        # Column key to its item.
        self.items = {}
        # The width of a name does not change; a rerun measures none of them again.
        self._width_of = lru_cache(maxsize=None)(self.tree.fontMetrics().horizontalAdvance)
        self._pinned, self._preview = set(), None
        # Which groups were open before a search or filter opened more of them.
        self._open = None
        self.search.textChanged.connect(lambda _: self.apply_filter())
        self.search.entered.connect(self._first_hit)
        self.filters.buttonClicked.connect(lambda _: self.apply_filter())
        self.tree.resized.connect(self._label)
        self.tree.itemChanged.connect(self._changed)
        self.tree.currentItemChanged.connect(self._current)
        # A click on the current signal selects it again after something else was selected in another view.
        self.tree.itemClicked.connect(self._current)
        self.set_run(None)

    # -- content ----------------------------------------------------------------------

    def set_run(self, run):
        expanded = {self.tree.topLevelItem(index).text(0): self.tree.topLevelItem(index).isExpanded()
                    for index in range(self.tree.topLevelItemCount())}
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items, self._open, self._labelled = {}, None, None
        self._pinned, self._preview = set(), None
        different, tree = 0, run.tree() if run else []
        opened = sum(len(columns) for _, groups in tree for _, columns in groups) <= LONG_LIST
        for title, groups in tree:
            before = different
            top = QTreeWidgetItem(self.tree, [title])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            top.setToolTip(0, title)
            for group, columns in groups:
                parent = top
                if group:
                    parent = QTreeWidgetItem(top, [group])
                for column in columns:
                    different += self._add(run, title, parent, column)
            top.setExpanded(expanded.get(title, opened) or different > before)
        self.tree.blockSignals(False)
        button = self.buttons[DIFFERENT]
        button.setText(f'Different ({different})' if different else 'Different')
        button.setEnabled(bool(different))
        button.setToolTip('Signals with a mismatch or a change' if different
                          else 'Not available: no signal differs.')
        if not different and button.isChecked():
            self.buttons[ALL].setChecked(True)
        self.apply_filter()
        self._label()

    def _add(self, run, title, parent, column):
        """Add one signal; return whether it differs."""
        marks = run.marks(column)
        item = QTreeWidgetItem(parent, [column.label])
        item.setData(0, KEY_ROLE, column.key)
        item.setData(0, NAME_ROLE, column.label)
        # An external input also belongs to the components that read it.
        components = column.writer or ' '.join(column.readers)
        item.setData(0, TEXT_ROLE, f'{column.label} {column.name} {column.signal} {components} {title}'.lower())
        item.setCheckState(0, Qt.CheckState.Unchecked)
        lines = [column.name]
        if column.writer:
            lines.append(f'written by {column.writer}')
        elif column.kind == 'signal':
            lines.append('external input')
        if column.unit:
            lines.append(f'unit {column.unit}')
        if MISMATCH in marks:
            item.setIcon(0, icon('mismatch', '#b3261e'))
            lines.append('mismatch: differs from its expected value')
        if CHANGE in marks:
            if MISMATCH not in marks:
                item.setIcon(0, icon('change', '#b86b00'))
            lines.append('changed: differs from the baseline')
        item.setData(0, Qt.ItemDataRole.ToolTipRole, '\n'.join(lines))
        self.items[column.key] = item
        if marks:
            node = parent
            while node is not None:
                node.setExpanded(True)
                node = node.parent()
        return bool(marks)

    def _label(self):
        """Shorten the names of each group for the width of the list, so that they can still be told apart."""
        if self.tree.viewport().width() == self._labelled:
            return
        self._labelled = self.tree.viewport().width()
        check = self.tree.style().pixelMetric(QStyle.PixelMetric.PM_IndicatorWidth) + 10
        groups = {}
        for item in self.items.values():
            groups.setdefault(id(item.parent()), []).append(item)
        self.tree.blockSignals(True)
        for items in groups.values():
            depth, node = 0, items[0]
            while node is not None:
                depth, node = depth + 1, node.parent()
            mark = 20 if any(not item.icon(0).isNull() for item in items) else 0
            width = self.tree.viewport().width() - depth * self.tree.indentation() - check - mark - 8
            names = [item.data(0, NAME_ROLE) for item in items]
            for item, text in zip(items, shorten(names, width, self._width_of)):
                if item.text(0) != text:
                    item.setText(0, text)
        self.tree.blockSignals(False)

    # -- the scope and the selection ----------------------------------------------------

    def set_checked(self, pinned, preview=None):
        """Show what the scope plots: a checked box pins a signal, a half checked one is the preview."""
        self._pinned, self._preview = set(pinned), preview
        self.tree.blockSignals(True)
        for key, item in self.items.items():
            state = (Qt.CheckState.Checked if key in self._pinned else
                     Qt.CheckState.PartiallyChecked if key == preview else Qt.CheckState.Unchecked)
            if item.checkState(0) != state:
                item.setCheckState(0, state)
        self.tree.blockSignals(False)
        if self.mode() == IN_SCOPE:
            self.apply_filter()

    def highlight(self, key):
        """Mark the signal that the inspector shows; None marks nothing. The list only moves for a signal that was
        chosen elsewhere."""
        item = self.items.get(key)
        # Chosen in the list itself, the item is current already, even before Qt has selected it.
        if item is self.tree.currentItem():
            return
        self.tree.blockSignals(True)
        if item is None:
            self.tree.setCurrentItem(None)
            self.tree.clearSelection()
        else:
            node = item.parent()
            while node is not None:
                node.setExpanded(True)
                node = node.parent()
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)
        self.tree.blockSignals(False)

    # -- search and filters -----------------------------------------------------------

    def mode(self):
        return next(name for name, button in self.buttons.items() if button.isChecked())

    def set_mode(self, name):
        if self.buttons[name].isEnabled():
            self.buttons[name].setChecked(True)
            self.apply_filter()

    def apply_filter(self):
        words, mode = self.search.text().lower().split(), self.mode()
        narrowed = bool(words) or mode != ALL
        nodes = []

        def visit(item):
            key = item.data(0, KEY_ROLE)
            if key:
                text = item.data(0, TEXT_ROLE)
                shown = all(word in text for word in words) and (
                    mode == ALL or (mode == DIFFERENT and not item.icon(0).isNull())
                    or (mode == IN_SCOPE and (key in self._pinned or key == self._preview)))
            else:
                shown = any([visit(item.child(index)) for index in range(item.childCount())])
                nodes.append((item, shown))
            item.setHidden(not shown)
            return shown

        self.tree.blockSignals(True)
        for index in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(index))
        if narrowed:
            if self._open is None:
                self._open = [(node, node.isExpanded()) for node, _ in nodes]
            for node, shown in nodes:
                if shown:
                    node.setExpanded(True)
        elif self._open is not None:
            for node, expanded in self._open:
                node.setExpanded(expanded)
            self._open = None
        self.tree.blockSignals(False)

    def visible_keys(self):
        return [key for key, item in self.items.items() if not hidden(item)]

    def _first_hit(self):
        def first(item):
            if item.isHidden():
                return None
            if item.data(0, KEY_ROLE):
                return item.data(0, KEY_ROLE)
            return next(filter(None, (first(item.child(index)) for index in range(item.childCount()))), None)

        for index in range(self.tree.topLevelItemCount()):
            key = first(self.tree.topLevelItem(index))
            if key:
                self.selected.emit(key)
                return

    def _changed(self, item, _):
        key = item.data(0, KEY_ROLE)
        if key:
            self.toggled.emit(key, item.checkState(0) == Qt.CheckState.Checked)

    def _current(self, item, _):
        if item is not None and item.data(0, KEY_ROLE):
            self.selected.emit(item.data(0, KEY_ROLE))


def hidden(item):
    while item is not None:
        if item.isHidden():
            return True
        item = item.parent()
    return False
