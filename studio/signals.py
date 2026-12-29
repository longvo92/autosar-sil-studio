"""The signal list: first the signals that differ, then every other one under the component that writes it, each with
its value at the cursor; with search, filters and check boxes that pin a signal to the scope."""
from functools import lru_cache
import json

from PySide6.QtCore import QMimeData, QPoint, Qt, Signal
from PySide6.QtGui import QBrush
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QHBoxLayout, QLineEdit, QLabel, QStyle,
                               QStyledItemDelegate, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from studio import theme
from studio.icons import icon
from studio.model import CHANGE, MISMATCH, number_text
from studio.names import shorten
from studio.scope import KEYS_MIME


KEY_ROLE = Qt.ItemDataRole.UserRole
TEXT_ROLE = Qt.ItemDataRole.UserRole + 1
NAME_ROLE = Qt.ItemDataRole.UserRole + 2
ALL, DIFFERENT, IN_SCOPE = 'all', 'different', 'scope'
# With more signals than this the groups start closed, except those with a difference.
LONG_LIST = 60
# The width at the end of a line that belongs to the value at the cursor.
VALUE_WIDTH = 76


def difference_text(run, column, kind):
    """What a signal that differs has at its first tick, and what was wanted there."""
    ticks = run.marked_ticks(column, kind)
    tick = int(ticks[0])
    sample = run.sample(column, tick)
    other = sample.expected if kind == MISMATCH else sample.baseline
    actual = 'no value' if sample.physical is None else number_text(sample.physical)
    wanted = '' if other is None else number_text(other)
    if sample.text:
        actual += f' {sample.text}'
    if other is not None and column.enum and int(other) in column.enum:
        wanted += f' {column.enum[int(other)]}'
    unit = f'  [{column.unit}]' if column.unit else ''
    wanted = run.wanted_text(column, tick, wanted, unit=unit) if kind == MISMATCH else wanted and wanted + unit
    wanted = wanted or f'no value{unit}'
    what = 'differs from its expected value' if kind == MISMATCH else 'differs from the baseline'
    return (f'{what} in {len(ticks)} tick{"" if len(ticks) == 1 else "s"}, first at {run.time_ms(tick)} ms: '
            f'now {actual}, {"expected" if kind == MISMATCH else "baseline"} {wanted}')


def comparison_notes(run):
    """What a comparison with a baseline could not compare."""
    result = (run.baseline_info or {}).get('result', {}) if run is not None else {}
    notes = [f'Cannot compare with the baseline: {result["reason"]}'] if result.get('reason') else []
    return notes + [f'{label}: {", ".join(result[key])}' for key, label in (
        ('only_in_baseline', 'Only in the baseline'), ('only_in_this_run', 'Only in this run'),
        ('retyped', 'Changed type')) if result.get(key)]


class Values(QStyledItemDelegate):
    """Draws the value of a signal at the end of its line. Asked for the lines in view only, so that the cursor moves as
    fast in a project with many signals."""

    def __init__(self, tree):
        super().__init__(tree)
        # (text, name of a color) of a column key, or None while there is no result.
        self.value_of = None

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        key = index.data(KEY_ROLE)
        if not key or self.value_of is None:
            return
        text, role = self.value_of(key)
        painter.save()
        painter.setFont(option.font)
        painter.setPen(theme.qcolor(role))
        area = option.rect.adjusted(option.rect.width() - VALUE_WIDTH, 0, -6, 0)
        painter.drawText(area, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                         option.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, area.width()))
        painter.restore()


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


class Tree(QTreeWidget):
    """A click on a check box pins or unpins and does nothing else: the selection, and with it what is shown, stays."""

    resized = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._boxed, self._pressed = False, False
        self.values = Values(self)
        self.setFont(theme.code_font())
        self.setItemDelegate(self.values)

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
    # A double click or Enter on a signal that differs: its column key.
    opened = Signal(str)
    # The actions of a signal are asked for: its column key and the global position.
    menu_wanted = Signal(str, QPoint)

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
        layout.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, theme.GAP)
        layout.setSpacing(theme.GAP)
        layout.addWidget(self.search)
        layout.addLayout(row)
        self.notes = QLabel()
        self.notes.setWordWrap(True)
        theme.set_tone(self.notes, 'warn')
        layout.addWidget(self.notes)
        layout.addWidget(self.tree, 1)
        # Column key to its item, and the keys of those that differ.
        self.items, self.different = {}, set()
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
        self.tree.itemActivated.connect(lambda item, _: item.data(0, KEY_ROLE) in self.different
                                        and self.opened.emit(item.data(0, KEY_ROLE)))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.set_run(None)

    def _menu(self, position):
        item = self.tree.itemAt(position)
        if item is not None and item.data(0, KEY_ROLE):
            self.menu_wanted.emit(item.data(0, KEY_ROLE), self.tree.viewport().mapToGlobal(position))

    # -- content ----------------------------------------------------------------------

    def set_run(self, run):
        expanded = {self.tree.topLevelItem(index).text(0): self.tree.topLevelItem(index).isExpanded()
                    for index in range(self.tree.topLevelItemCount())}
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items, self._open, self._labelled = {}, None, None
        self._pinned, self._preview = set(), None
        self.show_values(None)
        notes = comparison_notes(run)
        self.notes.setText('\n'.join(notes))
        self.notes.setVisible(bool(notes))
        tree = run.tree() if run else []
        differences = [column for _, column, _ in run.differences()] if run else []
        self.different = {column.key for column in differences}
        different = len(differences)
        opened = sum(len(columns) for _, groups in tree for _, columns in groups) <= LONG_LIST
        if differences:
            top = self._top(f'{different} different')
            top.setForeground(0, QBrush(theme.qcolor('bad' if run.marked_columns(MISMATCH) else 'change')))
            top.setToolTip(0, 'The signals that differ, the earliest first. Double click one to go to its first tick.')
            for column in differences:
                # A flat list: no component above the line tells two namesakes apart.
                self._add(run, column.writer or '', top, column, column.label)
            top.setExpanded(True)
        for title, groups in tree:
            groups = [(group, [column for column in columns if column.key not in self.different])
                      for group, columns in groups]
            if not any(columns for _, columns in groups):
                continue
            top = self._top(title)
            for group, columns in groups:
                parent = QTreeWidgetItem(top, [group]) if group and columns else top
                for column in columns:
                    self._add(run, title, parent, column)
            top.setExpanded(expanded.get(title, opened))
        self.tree.blockSignals(False)
        button = self.buttons[DIFFERENT]
        button.setText(f'Different ({different})' if different else 'Different')
        button.setEnabled(bool(different))
        button.setToolTip('Signals with a mismatch or a change' if different
                          else 'Not available: the comparison is hidden (plot only).' if run and run.plot_only
                          else 'Not available: no signal differs.')
        if not different and button.isChecked():
            self.buttons[ALL].setChecked(True)
        self.apply_filter()
        self._label()

    def _top(self, title):
        top = QTreeWidgetItem(self.tree, [title])
        font = top.font(0)
        font.setWeight(theme.STRONG)
        top.setFont(0, font)
        top.setToolTip(0, title)
        return top

    def _add(self, run, title, parent, column, name=None):
        """Add one signal. A line below its component needs no name of that a second time."""
        marks = run.marks(column)
        name = name or column.short_label
        item = QTreeWidgetItem(parent, [name])
        item.setData(0, KEY_ROLE, column.key)
        item.setData(0, NAME_ROLE, name)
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
            item.setIcon(0, icon('mismatch', 'bad'))
            lines.append(difference_text(run, column, MISMATCH))
        if CHANGE in marks:
            if MISMATCH not in marks:
                item.setIcon(0, icon('change', 'change'))
            lines.append(difference_text(run, column, CHANGE))
        item.setData(0, Qt.ItemDataRole.ToolTipRole, '\n'.join(lines))
        self.items[column.key] = item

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
            width = self.tree.viewport().width() - depth * self.tree.indentation() - check - mark - VALUE_WIDTH - 8
            names = [item.data(0, NAME_ROLE) for item in items]
            for item, text in zip(items, shorten(names, width, self._width_of)):
                if item.text(0) != text:
                    item.setText(0, text)
        self.tree.blockSignals(False)

    def show_values(self, value_of):
        """value_of gives (text, name of a color) of a column key at the cursor."""
        self.tree.values.value_of = value_of
        self.tree.viewport().update()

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

    def _offer_filters(self):
        """The signals that differ are the first ones of the list anyway; their filter shows while Ctrl+1 uses it."""
        self.buttons[DIFFERENT].setVisible(self.mode() == DIFFERENT)

    def apply_filter(self):
        words, mode = self.search.text().lower().split(), self.mode()
        self._offer_filters()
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
