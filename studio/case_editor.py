"""The window in which a person writes a test case: one row per step, one column per signal that is set or checked."""
import hashlib
import json
from pathlib import Path

from PySide6.QtCore import (QAbstractTableModel, QEvent, QItemSelection, QItemSelectionModel, QModelIndex, QSize, QStringListModel,
                            Qt, QTimer, Signal)
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QCompleter, QDialogButtonBox,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu, QMessageBox, QStyledItemDelegate, QTableView,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from sil_build import load_generation, replay_fields
from sil_casetable import EXPECT, SET, SYNTAX, case_bytes, format_cell, number_of, parse_cell
from sil_describe import units_of
from sil_testcase import Names, find_problems
from studio import theme
from studio.dialogs import Dialog, digits_only, form_layout, quiet_button
from studio.runner import EngineProcess
from studio.session import InputWatch, error_summary, free_name, generate_arguments, replace_file, testcase_folder
from studio.testcase import CaseDocument, with_value
from studio.verdict import ElidedLabel


TIME, COMMENT = 'time', 'comment'
TINT = {SET: 'cell_set', EXPECT: 'cell_expect'}
# More columns than these are not shown at once when a file is opened.
SHOWN_COLUMNS = 60


class StepTable(QAbstractTableModel):
    """The shown part of a document: chosen signals, and all steps or those of some signals."""

    refused = Signal(str)
    # The uid of a step that was moved to another time, else 0.
    edited = Signal(int)

    def __init__(self, document, parent=None):
        super().__init__(parent)
        self.document, self.names, self.tick = document, None, 1
        self.shown = {part: document.names(part)[:SHOWN_COLUMNS] for part in (SET, EXPECT)}
        # The signals whose steps are shown, or None for every step; steps that were added meanwhile stay visible.
        self.filter, self.added = None, set()
        # {(uid of a step, part, signal): text}
        self.problems, self.failures = {}, {}
        # The time moves into the header while its column is scrolled out of view.
        self.time_in_header = False
        # {(part, signal): its column in the record or None}, and whether any column has a unit; None is not known yet.
        self._found, self._any_unit = {}, None
        self.arrange()

    def _wanted_columns(self):
        return [(TIME, ''), *((part, name) for part in (SET, EXPECT) for name in self.shown[part]), (COMMENT, '')]

    def show_columns(self, shown):
        """Change the shown signals and leave the rest of the table as it is: a table that is built again loses its
        place and takes the longer the more it holds."""
        self.shown.update(shown)
        wanted = self._wanted_columns()
        for section in reversed(range(len(self.columns))):
            if self.columns[section] not in wanted:
                self.beginRemoveColumns(QModelIndex(), section, section)
                del self.columns[section]
                self.endRemoveColumns()
        if self.columns != [column for column in wanted if column in self.columns]:
            self.rebuild()
            return
        for section, column in enumerate(wanted):
            if section >= len(self.columns) or self.columns[section] != column:
                # All new columns of one place at once.
                there = self.columns[section] if section < len(self.columns) else None
                end = wanted.index(there) if there is not None else len(wanted)
                self.beginInsertColumns(QModelIndex(), section, end - 1)
                self.columns[section:section] = wanted[section:end]
                self.endInsertColumns()
        self.renew_header()

    def renew_header(self):
        self._any_unit = None
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 0, len(self.columns) - 1)

    def arrange(self):
        self.columns, self._any_unit = self._wanted_columns(), None
        steps = self.document.steps
        # The order that the rows stand for until the next rebuild, also after a step was moved.
        self.uids = [step.uid for step in steps]
        if self.filter is None:
            self.rows = range(len(steps))
        else:
            rows = {row for part, name in self.filter for row in self.document.rows_of(part, name)}
            rows |= {row for row, step in enumerate(steps) if step.uid in self.added}
            self.rows = sorted(rows)

    def rebuild(self):
        self.beginResetModel()
        self.arrange()
        self.endResetModel()

    def repaint_cells(self):
        if self.rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.rows) - 1, len(self.columns) - 1))

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.columns)

    def flags(self, index):
        return super().flags(index) | Qt.ItemFlag.ItemIsEditable

    def texts(self, part, name):
        """The enumeration texts of a signal."""
        quantity = self.quantity(part, name)
        # A boolean without texts of its own is written as true and false.
        if quantity is None or quantity.type == 'boolean' and set(quantity.texts.values()) == {'FALSE', 'TRUE'}:
            return []
        return list(quantity.texts.values())

    def choices(self, part, name):
        """What a cell offers to choose from."""
        if part not in (SET, EXPECT):
            return []
        texts, quantity = self.texts(part, name), self.quantity(part, name)
        return [format_cell(part, text) for text in texts] or \
            (['false', 'true'] if quantity is not None and quantity.type == 'boolean' else [])

    def quantity(self, part, name):
        column = self.column_of(part, name)
        return None if column is None else self.names.quantity(column)

    def column_of(self, part, name):
        if self.names is None:
            return None
        # Asked for every cell that is drawn, and an unknown name takes long to look for.
        if (part, name) not in self._found:
            self._found[part, name] = self._find_column(part, name)
        return self._found[part, name]

    def _find_column(self, part, name):
        try:
            full = self.names.find(name, f'{part}.')
        except ValueError:
            return None
        if part == SET:
            return self.names.inputs.get(full)
        return self.names.columns[self.names.model['expected'][full]]

    def edit_text(self, row, part, name):
        """What a cell holds as it is typed; row counts the steps of the document."""
        step = self.document.steps[row]
        if part == TIME:
            return str(step.time)
        if part == COMMENT:
            return step.data.get('comment', '')
        value = self.document.value(row, part, name)
        return '' if value is None else format_cell(part, value)

    def held_text(self, row, name):
        held = self.document.held_row(row, name)
        if held is not None:
            return self.edit_text(held, SET, name)
        if self.names is None:
            return ''
        initial = self.names.initial.get(name if name.startswith('out.') else f'set.{name}')
        quantity = self.quantity(SET, name)
        return '' if initial is None or quantity is None else format_cell(SET, quantity.written(initial))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row, (part, name) = self.rows[index.row()], self.columns[index.column()]
        roles = Qt.ItemDataRole
        if role == roles.EditRole:
            return self.edit_text(row, part, name)
        if role == roles.DisplayRole:
            return self.edit_text(row, part, name) or (self.held_text(row, name) if part == SET else '')
        if role == roles.TextAlignmentRole:
            return (Qt.AlignmentFlag.AlignLeft if part == COMMENT else Qt.AlignmentFlag.AlignRight) \
                | Qt.AlignmentFlag.AlignVCenter
        if role == roles.ForegroundRole and part == SET and self.document.value(row, part, name) is None:
            return theme.qcolor('held')
        key = self.document.steps[row].uid, 'time_ms' if part == TIME else part, name
        if role == roles.BackgroundRole:
            tint = 'cell_problem' if key in self.problems else 'cell_failed' if key in self.failures else TINT.get(part)
            return tint and theme.qcolor(tint)
        if role == roles.ToolTipRole:
            found = self.problems.get(key) or self.failures.get(key)
            if found:
                return found
            if part == SET and self.document.value(row, part, name) is None:
                held = self.document.held_row(row, name)
                return 'The initial value' if held is None else \
                    f'Held since {self.document.steps[held].time} ms; type a value to change it from here on'
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Vertical:
            if role == Qt.ItemDataRole.DisplayRole and section < len(self.rows):
                row = self.rows[section]
                return f'{row + 1}:  {self.document.steps[row].time} ms' if self.time_in_header else str(row + 1)
            return None
        part, name = self.columns[section]
        if role == Qt.ItemDataRole.DisplayRole:
            if part in (TIME, COMMENT):
                return 'Time, ms' if part == TIME else 'Comment'
            text = f'{"Set" if part == SET else "Expect"}\n{name}'
            # Without any unit the line for them would only take room from the steps.
            if self._any_unit is None:
                self._any_unit = any(self._unit(*column) for column in self.columns if column[0] in (SET, EXPECT))
            return f'{text}\n{self._unit(part, name)}' if self._any_unit else text
        if role == Qt.ItemDataRole.ForegroundRole:
            return {SET: theme.qcolor('set'), EXPECT: theme.qcolor('expect')}.get(part)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f'{name}\n{SYNTAX}' if part == EXPECT else name or None
        return None

    def _unit(self, part, name):
        """The unit of a column and, for an expected value, the tolerance that holds where a cell gives none."""
        column = self.column_of(part, name)
        unit = '' if column is None else self.units.get((column['kind'], column['name']), '')
        if part == EXPECT:
            given = self.document.head.get('tolerances', {})
            given = given.get(name, {}) if isinstance(given, dict) else {}
            given = given if isinstance(given, dict) else {}
            unit += f' \u00b1 {json.dumps(given["value"])}' if 'value' in given else ''
            unit += f', \u00b1 {given["time_ms"]} ms' if 'time_ms' in given else ''
        return unit.strip(' ,')

    def set_catalog(self, names, tick):
        """Take the signals of the project as the engine knows them."""
        self.names, self.tick, self._found = names, tick, {}
        self.units = {name: unit for name, unit in units_of(names.model['description']).items() if unit}
        self.renew_header()

    def offers(self):
        """The signals without a column as (part, name): inputs to set first, then all that can be checked."""
        if self.names is None:
            return []
        pairs = [(EXPECT, full.removeprefix('expect.')) if full.startswith('expect.') else (SET, full.removeprefix('set.'))
                 for full in self.names.fields]
        shown = {part: set(names) for part, names in self.shown.items()}
        return sorted((pair for pair in pairs if pair[1] not in shown[pair[0]]), key=lambda pair: pair[0] == EXPECT)

    units = {}

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role != Qt.ItemDataRole.EditRole or not index.isValid():
            return False
        row, (part, name), text = self.rows[index.row()], self.columns[index.column()], str(value).strip()
        uid = self.document.steps[row].uid
        if text == self.edit_text(row, part, name):
            return True
        if part == TIME:
            if not (text.isascii() and text.isdigit()):
                self.refused.emit(f'"{text}" is not a time in whole milliseconds.')
                return False
            try:
                self.document.set_time(row, int(text))
                self.added.add(uid)
            except ValueError as exc:
                self.refused.emit(str(exc))
                return False
        elif part == COMMENT:
            self.document.set_comment(row, text)
        else:
            self.document.set_cells({(row, part, name): self.parse(part, name, text)})
            self.failures.pop((self.document.steps[row].uid, part, name), None)
        self.edited.emit(uid if part == TIME else 0)
        return True

    def parse(self, part, name, text):
        return parse_cell(part, text, self.texts(part, name)) if text.strip() else None


class CellDelegate(QStyledItemDelegate):
    """Offers the texts of an enumeration, but takes whatever is typed: a check may say more than a value."""

    def createEditor(self, parent, option, index):
        table = index.model()
        part, name = table.columns[index.column()]
        choices = table.choices(part, name)
        if not choices:
            edit = QLineEdit(parent)
            edit.setFrame(False)
            return edit
        box = QComboBox(parent)
        box.setEditable(True)
        box.addItems(choices)
        return box

    def setEditorData(self, editor, index):
        # Every repaint of the table comes here as well, and must not take away what is being typed.
        if editor.property('filled'):
            return
        editor.setProperty('filled', True)
        text = index.data(Qt.ItemDataRole.EditRole)
        if isinstance(editor, QComboBox):
            editor.setEditText(text)
            editor.lineEdit().selectAll()
        else:
            editor.setText(text)

    def setModelData(self, editor, model, index):
        model.setData(index, editor.currentText() if isinstance(editor, QComboBox) else editor.text())


class SignalAdder(QLineEdit):
    """Adds one signal after the other to the table by a part of its name, without a dialog."""

    # The part and the name of a signal.
    chosen = Signal(str, str)

    def __init__(self, table):
        super().__init__()
        self.table, self.pairs, self._taken = table, {}, None
        self.setPlaceholderText('Add signal...')
        self.setToolTip('Type a part of a name and press Enter; the signal gets a column, and the next one can be typed')
        self.setAccessibleName('Add a signal to the table')
        self.names = QStringListModel(self)
        completer = QCompleter(self.names, self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setMaxVisibleItems(12)
        completer.popup().setMinimumWidth(420)
        self.setCompleter(completer)
        completer.activated.connect(self.take)
        self.returnPressed.connect(self._entered)

    def refresh(self):
        self.pairs = {f'{part} {name}': (part, name) for part, name in self.table.offers()}
        self.names.setStringList(list(self.pairs))

    def focusInEvent(self, event):
        self.refresh()
        super().focusInEvent(event)

    def take(self, label):
        pair = self.pairs.get(label)
        if pair is None:
            return
        self._taken = label
        self.chosen.emit(*pair)
        self.refresh()
        # The completer writes the whole name into the field after it has told of it.
        QTimer.singleShot(0, self, self.clear)

    def _entered(self):
        """Enter takes the name that was typed, or the first one that contains it."""
        text = self.text().strip()
        if not text or text == self._taken:
            return
        words = text.lower()
        exact = next((label for label, (_, name) in self.pairs.items() if words in (label.lower(), name.lower())), None)
        found = exact or next((label for label in self.pairs if words in label.lower()), None)
        if found:
            self.take(found)


class SignalPicker(Dialog):
    """Choose the signals that have a column."""

    def __init__(self, table, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Signals of the table')
        self.resize(620, 560)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Search signals')
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(['Signal', 'Set', 'Expect', 'Unit'])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        # Lines lead the eye from a name to its boxes at the other end.
        self.tree.setProperty('lined', True)
        self.tree.headerItem().setToolTip(3, 'From the ARXML files of the project; nothing has to be entered')
        # A project without any unit, such as one written by hand, needs no empty column for them.
        self.tree.setColumnHidden(3, not table.units)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        allowed = {part: set() for part in (SET, EXPECT)}
        order = []
        if table.names is not None:
            for full in table.names.fields:
                part = EXPECT if full.startswith('expect.') else SET
                name = full.removeprefix('expect.').removeprefix('set.')
                allowed[part].add(name)
                order.append(name)
        # A name that the project does not know is still in the file and may have to be looked at.
        for part in (SET, EXPECT):
            used = [*table.document.names(part), *table.shown[part]]
            allowed[part].update(used)
            order += used
        self.items = {}
        for name in dict.fromkeys(order):
            item = QTreeWidgetItem([name])
            # Room for the box between the lines.
            item.setSizeHint(0, QSize(0, max(self.tree.fontMetrics().height() + 9, 26)))
            for column, part in ((1, SET), (2, EXPECT)):
                if name in allowed[part]:
                    item.setCheckState(column, Qt.CheckState.Checked if name in table.shown[part]
                                       else Qt.CheckState.Unchecked)
            found = table.column_of(EXPECT, name) or table.column_of(SET, name)
            item.setText(3, table.units.get((found['kind'], found['name']), '') if found else '')
            self.items[name] = item
        self.tree.addTopLevelItems(list(self.items.values()))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = self.body('Signals of the table', 'A signal without a check mark has no column. What the steps say about it '
                           'stays in the file.')
        for widget in (self.search, self.tree, buttons):
            layout.addWidget(widget)

    def _filter(self, text):
        words = text.lower().split()
        for name, item in self.items.items():
            item.setHidden(not all(word in name.lower() for word in words))

    def chosen(self, part, before):
        """The checked signals; those that had a column keep their place."""
        column = 1 if part == SET else 2
        checked = [name for name, item in self.items.items() if item.checkState(column) == Qt.CheckState.Checked
                   and item.data(column, Qt.ItemDataRole.CheckStateRole) is not None]
        kept = [name for name in before if name in checked]
        return kept + [name for name in checked if name not in before]


class ToleranceDialog(Dialog):
    """The tolerance of a signal for the checks that give none."""

    def __init__(self, name, entry, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Tolerance of a signal')
        self.value = QLineEdit(json.dumps(entry['value']) if 'value' in entry else '')
        self.value.setPlaceholderText('none')
        self.time = QLineEdit(str(entry.get('time_ms', '')))
        self.time.setPlaceholderText('none')
        digits_only(self.time)
        form = form_layout()
        form.addRow('Value \u00b1', self.value)
        form.addRow('Time \u00b1, ms', self.time)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = self.body(name, 'The tolerance of every check of this signal in the test case that gives none itself.')
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _accept(self):
        if self.value.text().strip() and (number_of(self.value.text()) is None or number_of(self.value.text()) < 0):
            self.message(f'"{self.value.text()}" is not a tolerance.')
            return
        self.accept()

    def entry(self):
        result = {}
        if self.value.text().strip():
            result['value'] = number_of(self.value.text())
        if self.time.text():
            result['time_ms'] = int(self.time.text())
        return result


class StepView(QTableView):
    """A table with the keys of a spreadsheet."""

    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def keyPressEvent(self, event):
        for key, action in ((QKeySequence.StandardKey.Copy, self.editor.copy),
                            (QKeySequence.StandardKey.Paste, self.editor.paste),
                            (QKeySequence.StandardKey.Delete, self.editor.clear_cells)):
            if event.matches(key):
                action()
                return
        super().keyPressEvent(event)


class CaseEditor(Dialog):
    """Write one test case file. It stands above the drawing in the main window, which runs the file and hands back the
    result. F5 and Ctrl+F mean something in the whole window, which passes them on."""

    saved = Signal(object)
    run_requested = Signal(object)
    # The project was read, or could not be; and the document was checked.
    loaded = Signal()
    checked = Signal()
    # The document differs from its file, or no longer does.
    dirty_changed = Signal(bool)
    # The user went to another step; see place.
    step_chosen = Signal()
    closed = Signal()

    def __init__(self, project, path=None, parent=None, cflags=()):
        """path None starts a new test case. ValueError if the file cannot be shown in a table."""
        super().__init__(parent)
        # A part of the main window, although a dialog is a window by nature.
        self.setWindowFlags(Qt.WindowType.Widget)
        self.project, self.path, self._original = Path(project), None, None
        # Where a new test case is proposed to be saved, or None for the folder of the project.
        self.folder = None
        if path is None:
            document = CaseDocument()
        else:
            self.path = Path(path)
            try:
                self._original = self.path.read_bytes()
                document = CaseDocument.read(self._original)
            except (OSError, ValueError) as exc:
                raise ValueError(f'{self.path.name} cannot be edited as a table: {exc}. '
                                 'Correct it in a text editor.') from exc
        self.document, self.result = document, None
        # Tells of changes of the code since the run, and what it told last.
        self.watch, self.outdated = None, []
        # The step that was moved to another time while the table still shows the old order.
        self.moved = 0
        self.general, self.catalog_error, self._dirty = [], '', False
        # The time in ms of every failure of the table.
        self.failed_ms = {}
        self.table = StepTable(document, self)
        self.table.refused.connect(self.message)
        self.table.edited.connect(self._cell_edited)
        self._build()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.check)
        self._show_head()
        self._show_state()
        self.engine = EngineProcess(self)
        self.engine.finished.connect(self._catalog_ready)
        self.work = testcase_folder(self.project)
        self.engine.start(generate_arguments(self.project, self.work, cflags))

    # -- layout -------------------------------------------------------------------------

    def _build(self):
        self.description, self.requirement = QLineEdit(), QLineEdit()
        self.description.setPlaceholderText('What this test case shows')
        self.requirement.setPlaceholderText('For example REQ-12')
        self.duration, self.slack = QLineEdit(), QLineEdit()
        self.duration.setPlaceholderText('to the last step or check')
        self.slack.setPlaceholderText('none')
        self._heads = {'description': self.description, 'requirement': self.requirement,
                       'duration_ms': self.duration, 'time_tolerance_ms': self.slack}
        for key, edit in self._heads.items():
            if key.endswith('_ms'):
                digits_only(edit)
            edit.editingFinished.connect(lambda key=key: self._head_edited(key))
        self.title = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        font = self.title.font()
        font.setWeight(theme.STRONG)
        font.setPointSize(theme.TITLE)
        self.title.setFont(font)
        head = QHBoxLayout()
        for label, edit, stretch in (('Description', self.description, 5), ('Requirement', self.requirement, 2),
                                     ('Duration, ms', self.duration, 2), ('Time tolerance, ms', self.slack, 1)):
            field = QVBoxLayout()
            field.setSpacing(2)
            caption = QLabel(label)
            caption.setBuddy(edit)
            theme.set_tone(caption, 'soft')
            field.addWidget(caption)
            field.addWidget(edit)
            head.addLayout(field, stretch)
        self.draft = QCheckBox('Draft')
        self.draft.setToolTip('Nobody has approved yet what this test case expects. A run and the report of a suite say so.')
        self.draft.clicked.connect(self._draft_clicked)
        head.addWidget(self.draft, 0, Qt.AlignmentFlag.AlignBottom)

        self.view = StepView(self)

        def button(text, tip, action, shortcut=None, owner=self):
            result = quiet_button(text)

            def act():
                # What is still being typed belongs to the test case, and may be what enables the button.
                self._commit()
                if result.isEnabled():
                    action()

            result.setToolTip(tip + (f' ({shortcut})' if shortcut else ''))
            result.clicked.connect(act)
            if shortcut:
                key = QAction(owner)
                key.setShortcut(QKeySequence(shortcut))
                if owner is not self:
                    key.setShortcutContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                key.triggered.connect(act)
                owner.addAction(key)
            return result

        # These keys mean something else in the fields above the table.
        self.add_button = button('Add step', 'A new step after the current one', self.add_step, 'Ins', self.view)
        self.copy_button = button('Duplicate', 'A copy of the current step after it', self.duplicate_step, 'Ctrl+D',
                                  self.view)
        self.delete_button = button('Delete step', 'Delete the selected steps', self.delete_steps, 'Ctrl+Del',
                                    self.view)
        self.undo_button = button('Undo', 'Take the last change back', self.undo, 'Ctrl+Z')
        self.redo_button = button('Redo', 'Repeat the change that was taken back', self.redo, 'Ctrl+Y')
        self.signals_button = button('Signals...', 'Choose the signals that have a column (Ctrl+F)', self.pick_signals)
        self.tolerance_button = button('Tolerance...', 'Tolerance of the signal of the current Expect column',
                                       self.edit_tolerance)
        self.take_button = button('Take over outputs', '', self.take_outputs)
        self.filter_box = QCheckBox('Only steps of selection')
        self.filter_box.setToolTip('Show the steps in which a signal of the selected cells is set or checked')
        self.filter_box.toggled.connect(self._filter)
        tools = QHBoxLayout()
        for widget in (self.add_button, self.copy_button, self.delete_button, self.undo_button, self.redo_button,
                       self.signals_button, self.tolerance_button, self.take_button):
            # The style makes short texts as wide as long ones, and the row has to fit beside the list of tests.
            widget.setProperty('compact', True)
            widget.setFixedWidth(widget.fontMetrics().horizontalAdvance(widget.text()) + 24)
            tools.addWidget(widget)
        self.adder = SignalAdder(self.table)
        self.adder.setMinimumWidth(110)
        self.adder.chosen.connect(self.add_signal)
        tools.addWidget(self.adder, 1)

        self.view.setFont(theme.code_font())
        # The names above the columns decide how many of them fit; in the wider font the last one was out of view.
        for header in (self.view.horizontalHeader(), self.view.verticalHeader()):
            header.setFont(self.font())
        self.view.setModel(self.table)
        self.view.setItemDelegate(CellDelegate(self.view))
        self.view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.view.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.view.setWordWrap(False)
        rows = self.view.verticalHeader()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(self.fontMetrics().height() + 9)
        header = self.view.horizontalHeader()
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(self._header_menu)
        header.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.view.horizontalScrollBar().valueChanged.connect(self._scrolled)
        self.view.selectionModel().selectionChanged.connect(lambda *_: self._chosen())
        self._size_columns()

        self.status = QLabel()
        self.status.setWordWrap(True)
        self.problem_button = quiet_button('Go to problem')
        self.problem_button.clicked.connect(self.next_problem)
        state = QHBoxLayout()
        state.addWidget(self.status, 1)
        state.addWidget(self.problem_button)
        # Below the table, because the row above it has to fit beside the list of tests.
        state.addWidget(self.filter_box)

        self.run_button = button('Save and run', 'Save the file and run it (F5)', self.save_and_run)
        self.save_button = button('Save', 'Write the file', self.save, 'Ctrl+S')
        self.new_button = button('Save as new...', 'Write another file; this one stays as it is', self.save_as,
                                 'Ctrl+Shift+S')
        self.close_button = quiet_button('Close')
        self.close_button.setToolTip('Back to the signals and the inspector; asks before anything is lost')
        self.close_button.clicked.connect(self.close)
        top = QHBoxLayout()
        top.addWidget(self.title, 1)
        for item in (self.run_button, self.save_button, self.new_button, self.close_button):
            top.addWidget(item)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.setSpacing(theme.GAP)
        # A part of the window, and not a dialog over it.
        self.setProperty('panel', True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout.addLayout(top)
        layout.addLayout(head)
        layout.addLayout(tools)
        layout.addWidget(self.view, 1)
        layout.addLayout(state)

    def _size_columns(self, only=None):
        """Give the columns, or only some of them, the width that they start with."""
        metrics = self.fontMetrics()
        for section, (part, name) in enumerate(self.table.columns):
            if only is None or (part, name) in only:
                self.view.setColumnWidth(section, 80 if part == TIME else 260 if part == COMMENT else
                                         min(max(metrics.horizontalAdvance(name) + 24, 100), 240))

    def _scrolled(self, value):
        shown = value > self.view.columnWidth(0) // 2
        if shown != self.table.time_in_header:
            self.table.time_in_header = shown
            # The width of the header follows from its last line.
            self.table.headerDataChanged.emit(Qt.Orientation.Vertical, 0, max(len(self.table.rows) - 1, 0))
            self.view.verticalHeader().setFixedWidth(
                self.fontMetrics().horizontalAdvance(f'{len(self.document.steps)}:  {self.document.steps[-1].time} ms')
                + 14 if shown else self.fontMetrics().horizontalAdvance('00000') + 10)

    # -- the project --------------------------------------------------------------------

    def _catalog_ready(self, code, _stopped):
        """The engine has read the project; from now on it can be said what is wrong with a cell."""
        try:
            if code:
                raise ValueError(error_summary(self.engine.output_text())[0])
            state = load_generation(self.work, self.project)
            if state.get('model') is None:
                raise ValueError('a test case needs a composition project')
            self.table.set_catalog(Names(replay_fields(state), state['model']), state['tick'])
        except (OSError, ValueError, KeyError) as exc:
            self.catalog_error = str(exc)
        self.check()
        self._show_result()
        self.loaded.emit()

    def check(self):
        """Mark what the engine would refuse."""
        self.timer.stop()
        self.table.problems, self.general = {}, []
        if self.table.names is not None:
            steps = self.document.steps
            for text, place in find_problems(self.document.spec(), self.table.names, self.table.tick):
                if place is None:
                    self.general.append(text)
                else:
                    number, part, name = place
                    self.table.problems.setdefault((steps[number - 1].uid, part, name), text)
        self.table.repaint_cells()
        self._show_state()
        self.checked.emit()

    # -- changes ------------------------------------------------------------------------

    def _changed(self):
        """The document was changed: show it, and check it as soon as the typing pauses."""
        current = self.view.currentIndex()
        uid = self.document_step(current).uid if current.isValid() and current.row() < len(self.table.rows) \
            and self.table.rows[current.row()] < len(self.document.steps) else None
        self._rebuild(uid, current.column())
        self.timer.start()
        self._show_state()

    def _cell_edited(self, moved):
        if moved and self.table.uids != [step.uid for step in self.document.steps]:
            # The editor of the cell is still open, which a rebuilt table would delete under it.
            self.moved = moved
            QTimer.singleShot(0, self, self._settle)
        else:
            self.table.repaint_cells()
        self.timer.start()
        self._show_state()

    def _settle(self):
        """Show the steps in their new order; the cell that was entered meanwhile goes on being edited."""
        if not self.moved:
            return
        current, uid, self.moved = self.view.currentIndex(), self.moved, 0
        editing = self.view.state() == QAbstractItemView.State.EditingState
        if current.isValid():
            uid = self.table.uids[self.table.rows[current.row()]]
        self._rebuild(uid, max(current.column(), 0))
        if editing:
            self.view.edit(self.view.currentIndex())

    def document_step(self, index):
        return self.document.steps[self.table.rows[index.row()]]

    def _rebuild(self, uid=None, column=0):
        """Show the document again and keep the place."""
        columns, scroll = list(self.table.columns), (self.view.horizontalScrollBar().value(),
                                                     self.view.verticalScrollBar().value())
        widths = {key: self.view.columnWidth(section) for section, key in enumerate(columns)}
        self.table.rebuild()
        if columns != self.table.columns:
            self._size_columns()
            for section, key in enumerate(self.table.columns):
                if key in widths:
                    self.view.setColumnWidth(section, widths[key])
        self.view.horizontalScrollBar().setValue(scroll[0])
        self.view.verticalScrollBar().setValue(scroll[1])
        row = None if uid is None else self.document.row_of(uid)
        if row is not None and row in self.table.rows:
            self.view.setCurrentIndex(self.table.index(list(self.table.rows).index(row),
                                                       min(max(column, 0), len(self.table.columns) - 1)))

    def _head_edited(self, key):
        text = self._heads[key].text().strip()
        self.document.set_head(key, int(text) if key.endswith('_ms') and text else text)
        self.timer.start()
        self._show_state()

    def _show_head(self):
        for key, edit in self._heads.items():
            edit.setText(str(self.document.head.get(key, '')))
            edit.setCursorPosition(0)
        self.draft.setChecked(self.document.head.get('draft') is True)

    def _draft_clicked(self, checked):
        self.document.set_head('draft', True if checked else None)
        self.timer.start()
        self._show_state()

    def cells(self):
        """[(row of the document, part, signal)] of the selected cells of signals."""
        result = []
        for index in self.view.selectionModel().selectedIndexes():
            part, name = self.table.columns[index.column()]
            if part in (SET, EXPECT):
                result.append((self.table.rows[index.row()], part, name))
        return result

    def add_step(self, copy=False):
        current = self.view.currentIndex()
        row = self.table.rows[current.row()] if current.isValid() else len(self.document.steps) - 1
        try:
            row = self.document.add_step(row, self.table.tick, copy)
        except ValueError as exc:
            self.message(str(exc))
            return
        uid = self.document.steps[row].uid
        self.table.added.add(uid)
        self._rebuild(uid, 0)
        self.timer.start()
        self._show_state()

    def duplicate_step(self):
        self.add_step(copy=True)

    def delete_steps(self):
        rows = {self.table.rows[index.row()] for index in self.view.selectionModel().selectedIndexes()}
        if not rows:
            return
        try:
            self.document.delete_steps(rows)
        except ValueError as exc:
            self.message(str(exc))
            return
        self._rebuild(self.document.steps[min(min(rows), len(self.document.steps) - 1)].uid,
                      max(self.view.currentIndex().column(), 0))
        self.timer.start()
        self._show_state()

    def clear_cells(self):
        cells = {cell: None for cell in self.cells()}
        rows = [self.table.rows[index.row()] for index in self.view.selectionModel().selectedIndexes()
                if self.table.columns[index.column()][0] == COMMENT]
        changed = self.document.set_cells(cells)
        for row in rows:
            self.document.set_comment(row, '')
        if changed or rows:
            self._changed()

    def undo(self):
        self.document.undo()
        self._show_head()
        self._changed()

    def redo(self):
        self.document.redo()
        self._show_head()
        self._changed()

    def copy(self):
        indexes = self.view.selectionModel().selectedIndexes()
        if not indexes:
            return
        rows, columns = sorted({index.row() for index in indexes}), sorted({index.column() for index in indexes})
        chosen = {(index.row(), index.column()): index.data(Qt.ItemDataRole.EditRole) for index in indexes}
        QGuiApplication.clipboard().setText('\n'.join('\t'.join(chosen.get((row, column), '') for column in columns)
                                                      for row in rows))

    def paste(self):
        """Paste cells as a spreadsheet does; lines that start with a time find or make the step of that time."""
        lines = [line.split('\t') for line in QGuiApplication.clipboard().text().rstrip('\r\n').splitlines()]
        indexes = self.view.selectionModel().selectedIndexes()
        if not lines or not indexes:
            return
        top, left = min(index.row() for index in indexes), min(index.column() for index in indexes)
        if len(lines) == len(lines[0]) == 1 and len(indexes) > 1:
            value = lines[0][0]
            changed = self.document.set_cells({(row, part, name): self.table.parse(part, name, value)
                                               for row, part, name in self.cells()})
            if changed:
                self._changed()
            return
        if any(left + len(line) > len(self.table.columns) for line in lines):
            self.message('The copied cells need more columns than there are right of this one. Add them with Signals.')
            return
        timed = self.table.columns[left][0] == TIME
        if not timed and top + len(lines) > len(self.table.rows):
            self.message('The copied cells need more steps than there are below this one. Copy them with their times '
                         'and paste them into the Time column, which adds the steps.')
            return
        rows = []
        for offset, line in enumerate(lines):
            cells, comment = {}, None
            for column, text in enumerate(line[1:] if timed else line, left + timed):
                part, name = self.table.columns[column]
                if part == COMMENT:
                    comment = text.strip()
                else:
                    cells[part, name] = self.table.parse(part, name, text)
            if timed:
                time = line[0].strip()
                if not (time.isascii() and time.isdigit()):
                    self.message(f'"{time}" is not a time in whole milliseconds. Nothing was pasted.')
                    return
                time = int(time)
            else:
                time = self.document.steps[self.table.rows[top + offset]].time
            rows.append((time, cells, comment))
        self.document.merge(rows)
        times = {time for time, _, _ in rows}
        self.table.added.update(step.uid for step in self.document.steps if step.time in times)
        self._changed()

    # -- columns ------------------------------------------------------------------------

    def pick_signals(self):
        dialog = SignalPicker(self.table, self)
        if dialog.exec():
            self.show_signals(**{part: dialog.chosen(part, self.table.shown[part]) for part in (SET, EXPECT)})

    def show_signals(self, **shown):
        before = set(self.table.columns)
        self.table.show_columns(shown)
        self._size_columns(set(self.table.columns) - before)
        self._show_state()

    def add_signal(self, part, name):
        """Give one more signal a column and bring it into view."""
        self._settle()
        self.show_signals(**{part: [*self.table.shown[part], name]})
        current = self.view.currentIndex()
        self.view.scrollTo(self.table.index(max(current.row(), 0), self.table.columns.index((part, name))))

    def _changed_view(self):
        current = self.view.currentIndex()
        self._rebuild(self.document_step(current).uid if current.isValid() else None, max(current.column(), 0))
        self._show_state()

    def _header_menu(self, position):
        self._commit()
        section = self.view.horizontalHeader().logicalIndexAt(position)
        part, name = self.table.columns[section] if section >= 0 else (TIME, '')
        if part not in (SET, EXPECT):
            return
        menu = QMenu(self)
        if part == EXPECT:
            menu.addAction('Tolerance...', lambda: self.edit_tolerance(name))
        menu.addAction('Hide the column', lambda: self.hide_signal(part, name))
        menu.addAction('Remove from the test case', lambda: self.remove_signal(part, name))
        menu.exec(self.view.horizontalHeader().mapToGlobal(position))

    def hide_signal(self, part, name):
        self.show_signals(**{part: [other for other in self.table.shown[part] if other != name]})

    def remove_signal(self, part, name):
        self.document.remove_signal(part, name)
        self.table.shown[part] = [other for other in self.table.shown[part] if other != name]
        self._changed()

    def _filter(self, checked):
        self._commit()
        chosen = {(part, name) for _, part, name in self.cells()} if checked else set()
        self.table.filter, self.table.added = chosen or None, set()
        if checked and not chosen:
            self.filter_box.setChecked(False)
            self.message('Select a cell of the signals first whose steps are to be shown.')
            return
        self._changed_view()

    def edit_tolerance(self, name=None):
        if name is None:
            current = self.view.currentIndex()
            part, name = self.table.columns[current.column()] if current.isValid() else (TIME, '')
            if part != EXPECT:
                return
        given = self.document.head.get('tolerances', {})
        given = given if isinstance(given, dict) else {}
        entry = given.get(name, {})
        dialog = ToleranceDialog(name, entry if isinstance(entry, dict) else {}, self)
        if dialog.exec():
            entry = dialog.entry()
            self.document.set_head('tolerances', {**{key: value for key, value in given.items() if key != name},
                                                  **({name: entry} if entry else {})})
            self._changed()

    def renew(self):
        """Take the colors of the theme."""
        self.table.repaint_cells()
        self.table.renew_header()
        self._show_state()

    # -- state --------------------------------------------------------------------------

    def _hidden(self):
        return [name for part in (SET, EXPECT) for name in self.document.names(part)
                if name not in self.table.shown[part]]

    def _show_state(self):
        name = self.path.name if self.path else 'New test case'
        dirty = self.document.dirty
        self.setWindowTitle(f'{name}{"*" if dirty else ""} - Test case')
        self.title.set_text(f'{name}{" (not saved)" if dirty or self.path is None else ""}')
        count, tone = len(self.table.problems) + len(self.general), 'text'
        hidden, failed = len(self._hidden()), len(self.table.failures)
        if self.catalog_error:
            text, tone = f'The project cannot be read, so nothing is checked here: {self.catalog_error}', 'bad'
        elif self.table.names is None:
            text = 'Reading the project...'
        elif count:
            first = (self.general or list(self.table.problems.values()))[0]
            text, tone = f'{count} problem{"s" * (count > 1)}: {first}', 'bad'
        elif not any(self.table.shown.values()):
            text = 'Choose the signals to set and to check with Signals...'
        elif failed:
            here = self.table.failures.get(self._current_cell())
            text, tone = here or (f'{failed} check{"s" * (failed > 1)} failed in the last run; Go to failed check shows '
                                  'them one by one'), 'bad'
        else:
            text = 'Nothing is wrong with the format.' + ('' if self.document.names(EXPECT) else
                                                          ' Nothing is expected yet, so a run would be NOT CHECKED.')
        if hidden:
            text += f'  {hidden} used signal{"s have" if hidden > 1 else " has"} no column; see Signals...'
        self.status.setText(text)
        theme.set_tone(self.status, tone)
        self.problem_button.setVisible(bool(self.table.problems or self.table.failures))
        self.problem_button.setText('Go to problem' if self.table.problems else 'Go to failed check')
        self._enable()
        if dirty != self._dirty:
            self._dirty = dirty
            self.dirty_changed.emit(dirty)

    def _enable(self):
        self.undo_button.setEnabled(self.document.can_undo)
        self.redo_button.setEnabled(self.document.can_redo)
        self.save_button.setEnabled(self.document.dirty or self.path is None)
        ready = self.table.names is not None or bool(self.catalog_error)
        for item in (self.signals_button, self.adder, self.run_button):
            item.setEnabled(ready)
        current = self.view.currentIndex()
        part = self.table.columns[current.column()][0] if current.isValid() else TIME
        self.tolerance_button.setEnabled(part == EXPECT)
        reason = self._no_outputs()
        self.take_button.setEnabled(reason is None)
        self.take_button.setToolTip('Write what the last run gave into the selected Expect cells. Check every value: '
                                    'a fault of the code becomes an expected value too.' if reason is None
                                    else f'Not available: {reason}')

    def _current_cell(self):
        """(uid, part, signal) of the current cell, as in the problems and failures."""
        index = self.view.currentIndex()
        if not index.isValid() or index.row() >= len(self.table.rows):
            return None
        return self.document_step(index).uid, *self.table.columns[index.column()]

    def _chosen(self):
        self._enable()
        if self.table.failures:
            self._show_state()
        self.step_chosen.emit()

    def place(self):
        """(start, end, time to look at) in ms of the current step; the end is None for the last one, and the time that
        of the failure if the current cell has one. None without a step."""
        cell = self._current_cell()
        if cell is None:
            return None
        steps = self.document.steps
        row = self.document.row_of(cell[0])
        start = steps[row].time
        later = next((step.time for step in steps[row + 1:] if step.time > start), None)
        return start, later, self.failed_ms.get(cell, start)

    def show_time(self, ms):
        """Go to the step that holds at a time, in the same column."""
        steps, current = self.document.steps, self.view.currentIndex()
        row = max((row for row in self.table.rows if steps[row].time <= ms), default=None)
        if row is not None and (not current.isValid() or self.table.rows[current.row()] != row):
            self.view.setCurrentIndex(self.table.index(list(self.table.rows).index(row), max(current.column(), 0)))

    def next_problem(self):
        """Go to the next marked cell after the current one, also if its column is not shown."""
        self._commit()
        marks = self.table.problems or self.table.failures
        order = {step.uid: row for row, step in enumerate(self.document.steps)}
        places = sorted((order[uid], part, name) for uid, part, name in marks if uid in order)
        if not places:
            return
        current = self.view.currentIndex()
        here = (-1, '', '')
        if current.isValid():
            part, name = self.table.columns[current.column()]
            here = self.table.rows[current.row()], 'time_ms' if part == TIME else part, name
        self.show_cell(*next((place for place in places if place > here), places[0]))

    def show_cell(self, row, part, name):
        part = TIME if part == 'time_ms' else part
        if part in (SET, EXPECT) and name not in self.table.shown[part]:
            self.show_signals(**{part: [*self.table.shown[part], name]})
        if row not in self.table.rows:
            self.filter_box.setChecked(False)
        index = self.table.index(list(self.table.rows).index(row), self.table.columns.index((part, name)))
        self.view.setCurrentIndex(index)
        self.view.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtCenter)

    # -- the result of a run ------------------------------------------------------------

    def show_result(self, run):
        """Take the result of a run of the file, if that is what this window shows."""
        if self.document.dirty:
            return
        # The file may have been saved or changed elsewhere since the run began.
        same = self._original is not None and \
            run.metadata['hashes']['scenario'] == hashlib.sha256(self._original).hexdigest()
        self.result = (run, self.document.inputs(), self.document.head.get('duration_ms')) if same else None
        # What is expected may change without a run; the inputs are compared by their values.
        self.watch = InputWatch(self.project, [item for item in run.metadata['inputs']
                                               if (self.project.parent / item['path']).resolve() != self.path.resolve()]
                                ) if same else None
        self._look_for_changes()
        self._show_result()

    def _look_for_changes(self):
        self.outdated = [path.name for path in self.watch.changed()] if self.watch is not None else []

    def event(self, event):
        # Whoever changes the code comes back to this window afterwards.
        if event.type() == QEvent.Type.WindowActivate and getattr(self, 'watch', None) is not None:
            self._look_for_changes()
            self._enable()
        return super().event(event)

    def _show_result(self):
        self.table.failures, self.failed_ms = {}, {}
        run, steps = self.result[0] if self.result else None, self.document.steps
        for entry in run.metadata['expected'] if run is not None and self.table.names is not None else ():
            column = run.columns[entry['column']]
            for item in entry.get('checks', ()):
                if item.get('failed') is None or not 0 < item.get('step', 0) <= len(steps):
                    continue
                raw = run.sample(column, item['failed']).raw
                name = entry['field'].removeprefix('expect.')
                quantity = self.table.quantity(EXPECT, name)
                shown = 'has no value' if raw is None or quantity is None else f'is {quantity.show(raw)}'
                cell = steps[item['step'] - 1].uid, EXPECT, name
                self.failed_ms[cell] = run.time_ms(item['failed'])
                self.table.failures[cell] = \
                    f'Failed in the last run: at {run.time_ms(item["failed"])} ms {name} {shown}'
        self.table.repaint_cells()
        self._show_state()

    def _no_outputs(self):
        """Why the outputs of the last run cannot be taken over, or None."""
        if self.result is None:
            return 'run this test case first'
        _, inputs, duration = self.result
        if inputs != self.document.inputs() or duration != self.document.head.get('duration_ms'):
            return 'the inputs were changed after the last run; run it again first'
        if self.outdated:
            return f'{", ".join(self.outdated[:3])}{" and more" * (len(self.outdated) > 3)} changed since the run; ' \
                'run it again first'
        if not any(part == EXPECT for _, part, _ in self.cells()):
            return 'select the Expect cells to be filled'
        return None

    def _due(self, row, name):
        """The tick in which the value of a cell has to be there: a check that gives it time is judged at the end."""
        run, value = self.result[0], self.document.value(row, EXPECT, name)
        time = self.document.steps[row].time

        def given(source, *keys):
            # What is not a time is marked as a problem, and must not stop anything here.
            for key in keys:
                source = source.get(key) if isinstance(source, dict) else None
            return source if isinstance(source, int) and source >= 0 else None

        within = given(value, 'within_ms')
        if within is None:
            head = self.document.head
            slack = next((found for found in (
                given(value, 'time_tolerance_ms'), given(head, 'tolerances', name, 'time_ms'),
                given(head, 'time_tolerance_ms')) if found is not None), None)
            if slack is None:
                # The settings of the run gave it, if anything did.
                slack = next((item['slack'] * run.tick_ms for entry in run.metadata['expected']
                              if entry['field'] == f'expect.{name}' for item in entry.get('checks', ())
                              if item['first'] * run.tick_ms == time), 0)
            return max(time // run.tick_ms, min((time + slack) // run.tick_ms, run.ticks - 1))
        return (time + within) // run.tick_ms

    def take_outputs(self):
        """Fill the selected Expect cells, and only those, with the values of the last run."""
        self._look_for_changes()
        reason = self._no_outputs()
        if reason is not None:
            self._enable()
            self.message(f'Nothing was taken over: {reason}.')
            return
        run, cells, missing = self.result[0], {}, 0
        for row, part, name in self.cells():
            if part != EXPECT:
                continue
            tick, quantity = self._due(row, name), self.table.quantity(EXPECT, name)
            raw = None
            if quantity is not None and tick < run.ticks:
                index = self.table.names.model['expected'][self.table.names.find(name, 'expect.')]
                raw = run.sample(run.columns[index], tick).raw
            raw = raw.item() if hasattr(raw, 'item') else raw
            if raw is None or raw != raw or raw in (float('inf'), float('-inf')):
                missing += 1
                continue
            value = quantity.written(raw)
            if isinstance(value, dict):
                value = {'raw': True, 'equals': value['raw']}
            cells[row, part, name] = with_value(self.document.value(row, part, name), value)
        if self.document.set_cells(cells):
            for row, part, name in cells:
                self.table.failures.pop((self.document.steps[row].uid, part, name), None)
            self._changed()
        if missing:
            self.message(f'{missing} of the selected cells were left alone: the run has no value there.')

    # -- the file -----------------------------------------------------------------------

    def _commit(self):
        """Take over what is still being typed."""
        focus = self.focusWidget()
        if focus is not None:
            self.view.setFocus()
            if focus in self._heads.values():
                focus.setFocus()
        self._settle()

    def save(self):
        """Write the file; whether that worked."""
        self._commit()
        if self.path is None:
            return self.save_as()
        try:
            if self.path.read_bytes() != self._original:
                self.message(f'{self.path.name} was changed outside this window and is not written over. '
                             'Use Save as new, or open it again.')
                return False
        except OSError as exc:
            self.message(f'{self.path.name} cannot be read any more: {exc}. Use Save as new.')
            return False
        return self._write(self.path) if self.document.dirty else True

    def save_as(self):
        self._commit()
        start = self.path
        if start is None:
            # The folder of tests, so that Run all finds the new one.
            folder = self.folder or self.project.parent
            try:
                folder.mkdir(exist_ok=True)
            except OSError:
                folder = self.project.parent
            start = folder / 'test.json'
        chosen = self.ask_save('Save the test case', str(free_name(start)), 'Test cases (*.json *.csv)')
        if not chosen:
            return False
        path = Path(chosen)
        if path.suffix.lower() not in ('.json', '.csv'):
            path = path.with_name(f'{path.name}.json')
        if path.exists():
            self.message(f'{path.name} exists already; choose another name.')
            return False
        # As the list of scenarios names it, so that both mean the same file.
        return self._write(path.resolve())

    def _write(self, path):
        try:
            data = case_bytes(self.document.spec(), path)
            replace_file(path, lambda target: Path(target).write_bytes(data))
        except (OSError, ValueError) as exc:
            self.message(f'{path.name} cannot be written: {exc}')
            return False
        self.path, self._original = path, data
        self.document.mark_saved()
        self._show_state()
        self.saved.emit(path)
        return True

    def save_and_run(self):
        if self.ready_to_run():
            self.run_requested.emit(self.path)

    def ready_to_run(self):
        """Save the test case if it has changes; whether the file is what is shown and can run."""
        self._commit()
        self.check()
        if self.table.problems or self.general:
            self.next_problem()
            self.message('This test case cannot run yet. ' + self.status.text())
            return False
        return self.save()

    def ask_to_save(self):
        """'save', 'discard' or 'cancel'."""
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, 'Test case', 'Save the changes of this test case?',
                                      buttons.Save | buttons.Discard | buttons.Cancel, buttons.Save)
        return {buttons.Save: 'save', buttons.Discard: 'discard'}.get(answer, 'cancel')

    def may_close(self):
        """Whether nothing is lost by closing; asks if something would be."""
        self._commit()
        if not self.document.dirty:
            return True
        answer = self.ask_to_save()
        if answer == 'discard':
            self.document.mark_saved()
            return True
        return answer == 'save' and self.save()

    def closeEvent(self, event):
        if not self.may_close():
            event.ignore()
            return
        self.timer.stop()
        if self.engine.running:
            self.engine.blockSignals(True)
            self.engine.stop()
            self.engine.process and self.engine.process.waitForFinished(10000)
        event.accept()
        self.closed.emit()

    def reject(self):
        """Escape ends typing in a cell; it does not close a window with a table full of work."""

    def select(self, cells):
        """Select cells by (row of the document, part, signal)."""
        selection, rows = QItemSelection(), list(self.table.rows)
        for row, part, name in cells:
            index = self.table.index(rows.index(row), self.table.columns.index((part, name)))
            selection.select(index, index)
            self.view.setCurrentIndex(index)
        self.view.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
