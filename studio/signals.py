"""The signal list: a tree by component with search, a filter for marked signals and check boxes for the scope."""
import json

from PySide6.QtCore import QMimeData, Qt, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QLineEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
                               QWidget)

from studio.icons import icon
from studio.model import CHANGE, MISMATCH
from studio.scope import KEYS_MIME


KEY_ROLE = Qt.ItemDataRole.UserRole
TEXT_ROLE = Qt.ItemDataRole.UserRole + 1


class Tree(QTreeWidget):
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
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search signals and components')
        self.search.setClearButtonEnabled(True)
        self.marked_only = QCheckBox('Only mismatched or changed')
        self.tree = Tree()
        self.tree.setHeaderHidden(True)
        self.tree.setDragEnabled(True)
        self.tree.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.setIndentation(14)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        layout.addWidget(self.search)
        layout.addWidget(self.marked_only)
        layout.addWidget(self.tree, 1)
        # Column key to its items; a signal appears under its writer and every reader.
        self.items = {}
        self.search.textChanged.connect(self.apply_filter)
        self.marked_only.toggled.connect(self.apply_filter)
        self.tree.itemChanged.connect(self._changed)
        self.tree.currentItemChanged.connect(self._current)
        # A click on the current signal selects it again after something else was selected in another view.
        self.tree.itemClicked.connect(self._current)

    def set_run(self, run):
        expanded = {self.tree.topLevelItem(index).text(0): self.tree.topLevelItem(index).isExpanded()
                    for index in range(self.tree.topLevelItemCount())}
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items = {}
        for title, groups in (run.tree() if run else []):
            top = QTreeWidgetItem(self.tree, [title])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            for group, columns in groups:
                parent = top
                if group:
                    parent = QTreeWidgetItem(top, [group])
                    parent.setExpanded(group in ('Inputs', 'Outputs'))
                for column in columns:
                    self._add(run, parent, column)
            top.setExpanded(expanded.get(title, True))
        self.tree.blockSignals(False)
        self.apply_filter()

    def _add(self, run, parent, column):
        marks = run.marks(column)
        item = QTreeWidgetItem(parent, [column.label])
        item.setData(0, KEY_ROLE, column.key)
        item.setData(0, TEXT_ROLE, f'{column.label} {column.name} {column.signal} {column.writer or ""}'.lower())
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
            item.setText(0, f'{column.label}  (mismatch)')
            lines.append('differs from its expected value')
        if CHANGE in marks:
            if MISMATCH not in marks:
                item.setIcon(0, icon('change', '#b86b00'))
                item.setText(0, f'{column.label}  (changed)')
            lines.append('differs from the baseline')
        item.setToolTip(0, '\n'.join(lines))
        self.items.setdefault(column.key, []).append(item)
        if marks:
            node = parent
            while node is not None:
                node.setExpanded(True)
                node = node.parent()

    def set_checked(self, keys):
        """Show which signals are in the scope."""
        keys = set(keys)
        self.tree.blockSignals(True)
        for key, items in self.items.items():
            state = Qt.CheckState.Checked if key in keys else Qt.CheckState.Unchecked
            for item in items:
                item.setCheckState(0, state)
        self.tree.blockSignals(False)

    def apply_filter(self):
        text, marked = self.search.text().strip().lower(), self.marked_only.isChecked()

        def visit(item, inherited):
            matches = inherited or text in item.text(0).lower()
            key = item.data(0, KEY_ROLE)
            if key:
                shown = (matches or text in item.data(0, TEXT_ROLE)) and (not marked or not item.icon(0).isNull())
            else:
                shown = any([visit(item.child(index), matches) for index in range(item.childCount())])
                if shown and (text or marked):
                    item.setExpanded(True)
            item.setHidden(not shown)
            return shown

        for index in range(self.tree.topLevelItemCount()):
            visit(self.tree.topLevelItem(index), False)

    def visible_keys(self):
        return list(dict.fromkeys(key for key, items in self.items.items()
                                  if any(not hidden(item) for item in items)))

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
