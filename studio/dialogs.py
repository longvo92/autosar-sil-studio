"""New project, new log scenario, settings of a run and help."""
from dataclasses import replace
import json
import math
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from PySide6.QtCore import QRegularExpression, QStandardPaths, Qt, Signal
from PySide6.QtGui import QBrush, QIcon, QRegularExpressionValidator
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QSplitter, QTableWidget, QTableWidgetItem, QTextBrowser, QToolButton,
                               QVBoxLayout, QWidget)

from studio import theme
from studio.icons import icon, set_icon
from studio.runner import EngineProcess
from studio.session import (DOCUMENTS_VARIABLE, PROJECTS_FOLDER, RunSettings, error_locations, error_summary,
                            check_arguments, find_file, inside, log_inputs, propose_project, propose_scenario_name, replace_file)
from studio.values import fill, table
from studio.verdict import ElidedLabel


ORDER_NOTE = ('<b>The order matters.</b> In each tick the runnables run from top to bottom: a wrong order delays a '
              'value by one tick or computes with an old one. Lines marked <b>proposal</b> are only a guess of the '
              'tool; check them against your scheduler. Init events always run before periodic ones.')


def documents_folder():
    """The Documents folder of the user, which may be redirected to OneDrive or a network drive."""
    chosen = os.environ.get(DOCUMENTS_VARIABLE)
    if chosen:
        return Path(chosen)
    found = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
    return Path(found) if found else Path.home() / 'Documents'


class OrderTable(QTableWidget):
    """Lines that can be dragged to another place; the table only reports it, its owner changes the order."""

    # The dragged row and the row before which it was dropped.
    dropped = Signal(int, int)

    def __init__(self, *arguments):
        super().__init__(*arguments)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDragDropOverwriteMode(False)

    def target_row(self, position):
        """The row before which a drop at a position puts a line."""
        index = self.indexAt(position)
        if not index.isValid():
            return self.rowCount()
        area = self.visualRect(index)
        return index.row() + (position.y() > area.center().y())

    def dropEvent(self, event):
        if event.source() is not self:
            event.ignore()
            return
        # Not a move for Qt, which would remove the line that it was told to move.
        event.setDropAction(Qt.DropAction.IgnoreAction)
        event.accept()
        self.dropped.emit(self.currentRow(), self.target_row(event.position().toPoint()))


def quiet_button(text):
    """A button that Enter does not press, so that Enter stays with the default button."""
    button = QPushButton(text)
    button.setAutoDefault(False)
    return button


def digits_only(edit):
    """Take whole milliseconds. QIntValidator would let the separators of the system language through, as in 1,000."""
    edit.setValidator(QRegularExpressionValidator(QRegularExpression('[0-9]{0,9}'), edit))


def form_layout():
    form = QFormLayout()
    form.setHorizontalSpacing(theme.SPACE + theme.TIGHT)
    form.setVerticalSpacing(theme.GAP)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return form


def text_line(text, tone='', size=None, bold=False):
    """A line of a dialog that explains something, or that stands above a part of it."""
    label = QLabel(text)
    label.setWordWrap(True)
    if size:
        font = label.font()
        font.setPointSize(size)
        font.setWeight(theme.STRONG)
        label.setFont(font)
    if tone or bold:
        theme.set_tone(label, tone, bold=bold)
    return label


class Dialog(QDialog):
    # The size that fit gave last, or None.
    _fitted = None

    def fit(self, width):
        """Take the size of the content; a dialog that the user has resized only grows."""
        size, resized = self.size(), self._fitted is not None and self.size() != self._fitted
        self.layout().activate()
        height = self.sizeHint().height()
        if resized:
            self.resize(max(width, size.width()), max(height, size.height()))
        else:
            self.resize(width, height)
            self._fitted = self.size()

    def body(self, title, what=''):
        """The layout of the dialog below its title and one sentence that says what it is for."""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, theme.SPACE + theme.TIGHT, 20, theme.SPACE + theme.TIGHT)
        layout.setSpacing(theme.SPACE)
        head = QVBoxLayout()
        head.setSpacing(2)
        head.addWidget(text_line(title, size=theme.TITLE))
        if what:
            head.addWidget(text_line(what, 'soft'))
        layout.addLayout(head)
        return layout

    def ask_folder(self, title, start):
        return QFileDialog.getExistingDirectory(self, title, start)

    def ask_file(self, title, start, filters):
        return QFileDialog.getOpenFileName(self, title, start, filters)[0]

    def ask_save(self, title, start, filters):
        return QFileDialog.getSaveFileName(self, title, start, filters,
                                           options=QFileDialog.Option.DontConfirmOverwrite)[0]

    def message(self, text):
        QMessageBox.warning(self, self.windowTitle(), text)

    def path_row(self, edit, browse):
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        row.addWidget(edit, 1)
        button = QPushButton('Browse...')
        button.setAutoDefault(False)
        button.clicked.connect(browse)
        row.addWidget(button)
        return row


class Pages(QWidget):
    """One of several pages. Unlike QStackedWidget it asks for the room of the shown page alone."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pages, self._current = [], 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

    def addWidget(self, page):
        self.layout().addWidget(page)
        page.setVisible(not self._pages)
        self._pages.append(page)

    def currentIndex(self):
        return self._current

    def setCurrentIndex(self, index):
        self._current = index
        for position, page in enumerate(self._pages):
            page.setVisible(position == index)


class NewProjectDialog(Dialog):
    """Create a project from a codegen root with --create-project, then confirm the order of the runnables."""

    finished_step = Signal()
    WIDTH, ORDER_SIZE = 760, (1100, 720)

    def __init__(self, parent=None, root=None):
        super().__init__(parent)
        self.setWindowTitle('New project')
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint)
        self.created, self.report, self.entries = None, None, []
        self.engine = EngineProcess(self)
        self.engine.finished.connect(self._finished)
        self._task, self._temp, self._read_root, self._focused = None, None, None, False
        # The file to write: proposed below Documents, or chosen, then possibly into a folder that was there.
        self.place, self._chosen, self._into_existing = None, False, False
        # What this dialog has made and may therefore remove: folders, the draft that the command line writes, and the
        # content of the project file as it was written here.
        self._made, self._draft, self._written = [], None, None
        self.path, self._location = None, None
        # The folders that were made for the written project; they go when it moves to another place.
        self._own_folders = []

        self.pages = Pages()
        self.pages.addWidget(self._first_page())
        self.pages.addWidget(self._order_page())
        self.buttons = QDialogButtonBox()
        self.action = self.buttons.addButton('Create', QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel = self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.action.clicked.connect(self._next)
        self.action.setDefault(True)
        self.cancel.clicked.connect(self.reject)
        self.cancel.setAutoDefault(False)
        layout = self.body('New project', 'Test the generated code of a composition on this PC.')
        layout.addWidget(self.pages, 1)
        layout.addWidget(self.buttons)
        self._show_page(0)
        self._update()
        if root is not None:
            self.root.setText(str(root))
            self.read_compositions()

    def _first_page(self):
        self.root = QLineEdit()
        self.root.setPlaceholderText('Folder that holds the composition ARXML and the *_autosar_rtw folders')
        self.root.editingFinished.connect(self.read_compositions)
        self.compositions = QComboBox()
        self.compositions.setPlaceholderText('Choose a composition')
        self.compositions.currentIndexChanged.connect(lambda _: self._composition_changed())
        self.place_line = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.change_button = quiet_button('Change...')
        self.change_button.clicked.connect(self.choose_place)
        place = QHBoxLayout()
        place.setSpacing(theme.GAP)
        place.addWidget(self.place_line, 1)
        place.addWidget(self.change_button)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setMaximumHeight(8)
        self.progress.hide()
        self.error = QPlainTextEdit()
        self.error.setReadOnly(True)
        self.error.setTabChangesFocus(True)
        self.error.setMinimumHeight(130)
        self.error.hide()
        self.open_button = quiet_button('Open file')
        self.open_button.clicked.connect(self.open_error)
        self.open_button.hide()
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        form = form_layout()
        form.addRow('Codegen root', self.path_row(self.root, self._browse_root))
        form.addRow('Composition', self.compositions)
        form.addRow('Project file', place)
        layout.addLayout(form)
        layout.addWidget(self.status)
        layout.addWidget(self.progress)
        layout.addWidget(self.error, 1)
        row = QHBoxLayout()
        row.addWidget(self.open_button)
        row.addStretch(1)
        layout.addLayout(row)
        note = text_line('Nothing is written into the codegen folders, and an existing file is never replaced.', 'soft')
        layout.addWidget(note)
        return page

    def _order_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        order_note = QLabel(ORDER_NOTE)
        order_note.setWordWrap(True)
        layout.addWidget(order_note)
        self.count_label = QLabel()
        self.count_label.setWordWrap(True)
        font = self.count_label.font()
        font.setWeight(theme.STRONG)
        self.count_label.setFont(font)
        layout.addWidget(self.count_label)
        self.schedule = table(('Order', 'Component', 'Event', 'ms', 'Why'), stretch=1, kind=OrderTable)
        self.schedule.setToolTip('Drag a line to another place, or use Move up and Move down')
        self.schedule.dropped.connect(self.drop)
        self.schedule.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.schedule.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.schedule.setTabKeyNavigation(False)
        self.schedule.setMinimumHeight(120)
        order = QWidget()
        order_layout = QVBoxLayout(order)
        order_layout.setContentsMargins(0, 0, 0, 0)
        order_layout.addWidget(self.schedule, 1)
        row = QHBoxLayout()
        self.up = quiet_button('Move up')
        self.up.clicked.connect(lambda: self.move(-1))
        self.down = quiet_button('Move down')
        self.down.clicked.connect(lambda: self.move(1))
        for button in (self.up, self.down):
            row.addWidget(button)
        self.warning = QLabel()
        theme.set_tone(self.warning, 'bad')
        self.warning.setWordWrap(True)
        row.addWidget(self.warning, 1)
        order_layout.addLayout(row)
        # Hundreds of operations are usual, so they are a list that scrolls and never text that grows the dialog.
        self.stub_note = QLabel()
        self.stub_note.setWordWrap(True)
        self.stubs = table(('Operation', 'Answer'), stretch=0)
        self.stubs.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.stubs.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.stubs.setTabKeyNavigation(False)
        self.stubs.setMinimumHeight(70)
        self.stub_box = QWidget()
        stub_layout = QVBoxLayout(self.stub_box)
        stub_layout.setContentsMargins(0, 6, 0, 0)
        stub_layout.addWidget(self.stub_note)
        stub_layout.addWidget(self.stubs, 1)
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.addWidget(order)
        self.splitter.addWidget(self.stub_box)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 1)
        layout.addWidget(self.splitter, 1)
        self.answers = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        row = QHBoxLayout()
        row.addWidget(self.answers, 1)
        self.move_button = quiet_button('Change place...')
        self.move_button.setToolTip('Move the project file to another folder; the order stays as it is here')
        self.move_button.clicked.connect(self.move_project)
        row.addWidget(self.move_button, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(row)
        return page

    def _show_page(self, index):
        """Each page has its own size, so that neither leaves an empty part of the dialog."""
        self.pages.setCurrentIndex(index)
        if index:
            room = self.screen().availableGeometry()
            width, height = (min(size, int(part * 0.9)) for size, part in
                             zip(self.ORDER_SIZE, (room.width(), room.height())))
            self.resize(width, height)
            self.splitter.setSizes([3 * height // 4, height // 4])
            # It grew around the middle of the first page and must not reach over the edge of the screen.
            corner = self.pos()
            # Not self.move, which moves a line of the order.
            QDialog.move(self, max(room.left(), min(corner.x(), room.right() - width)),
                         max(room.top(), min(corner.y(), room.bottom() - height)))
        else:
            self._fit()

    def _fit(self):
        if self.pages.currentIndex() == 0:
            self.fit(self.WIDTH)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._focused:
            self._focused = True
            self._first_focus()

    def _first_focus(self):
        """To the first thing that needs an answer."""
        if self.pages.currentIndex() == 1:
            self.action.setFocus()
        elif self.compositions.count() > 1 and self.compositions.currentIndex() < 0:
            self.compositions.setFocus()
        elif self.action.isEnabled():
            self.action.setFocus()
        else:
            self.root.setFocus()

    def done(self, result):
        if self.engine.running:
            self._stop()
        super().done(result)

    # -- what is asked ----------------------------------------------------------------

    def _browse_root(self):
        folder = self.ask_folder('Codegen root', self.root.text())
        if folder:
            self.root.setText(folder)
            self.read_compositions()

    def _composition(self):
        return self.compositions.currentText() if self.compositions.currentIndex() >= 0 else ''

    def _composition_changed(self):
        self._propose()
        self._update()

    def _propose(self):
        """The place for the composition, unless the user has chosen one."""
        if self._chosen:
            return
        self.place = None
        if self._composition():
            proposal = propose_project(documents_folder(), self._composition())
            if inside(proposal, self.root.text().strip()):
                self.status.setText('The Documents folder lies inside the codegen root, where nothing is written. '
                                    'Choose a place with Change.')
            else:
                self.place = proposal

    def _update(self):
        if self.place is not None:
            self.place_line.set_text(str(self.place))
        else:
            self.place_line.set_text('Choose a place with Change' if self._composition()
                                     else 'Proposed when the composition is known')
        idle = not self.engine.running
        for widget in (self.root, self.compositions):
            widget.setEnabled(idle)
        if self.pages.currentIndex() == 0:
            self.action.setEnabled(idle and bool(self._composition()) and self.place is not None)

    def choose_place(self):
        """Ask for another place; a running creation is stopped for it and starts again with the answer."""
        creating = self._task == 'create'
        if creating:
            self._stop()
            self._update()
        path = self._ask_place(self.place or documents_folder() / PROJECTS_FOLDER / 'project.json')
        if path is None:
            if creating:
                self.status.setText('Stopped; nothing was written. Press Create to write the project.')
        else:
            self.place, self._chosen, self._into_existing = path, True, path.parent.is_dir()
            self.status.clear()
            self._update()
            if creating:
                self.create_project()
        self._update()

    def _ask_place(self, start):
        """A new file outside the codegen root, or None after a cancel or a place that cannot be used."""
        folder = next((parent for parent in start.parents if parent.is_dir()), start.parent)
        answer = self.ask_save('New project file', str(folder / start.name), 'Project files (*.json)')
        if not answer:
            return None
        path = Path(answer)
        if path.suffix.lower() != '.json':
            path = path.with_name(path.name + '.json')
        root = self.root.text().strip()
        if root and inside(path, root):
            self.message('The project cannot be written inside the codegen root, because nothing is written into '
                         'the codegen folders. Choose a place outside it.')
        elif path.exists():
            self.message(f'{path} exists already and is never replaced; choose another name.')
        else:
            return path.resolve()
        return None

    def move_project(self):
        """Move the project that this dialog has just written; only its root depends on the place."""
        from sil_project import relative_root

        path = self._ask_place(self.path)
        if path is None:
            return
        try:
            if not self._unchanged():
                self.message(f'{self.path} was changed outside this dialog and stays where it is.')
                return
            project = json.loads(self.path.read_text(encoding='utf-8'))
            project['root'] = relative_root(Path(self.root.text().strip()).resolve(), path.parent)
            written = self._create_file(path, (json.dumps(project, indent=2) + '\n').replace('\n', os.linesep)
                                        .encode('utf-8'))
        except (OSError, ValueError) as exc:
            self.message(f'Cannot write the project to {path}: {exc}')
            return
        try:
            self.path.unlink()
            for folder in self._own_folders:
                folder.rmdir()
        except OSError:
            # The folder holds something else by now, or the old file is in use; the new project is complete.
            pass
        self.path = self.place = self.created = path
        self._own_folders, self._written = [], written
        self._show_place()

    def _unchanged(self):
        """Whether the project file still holds what this dialog wrote."""
        return self.path.read_bytes() == self._written

    def _create_file(self, path, data):
        """Write a file that is not there yet, never replacing one; a half written one is removed again."""
        stream = path.open('xb')
        try:
            with stream:
                stream.write(data)
        except OSError:
            path.unlink(missing_ok=True)
            raise
        return data

    # -- the engine -------------------------------------------------------------------

    def _start(self, task, arguments, status):
        self._task = task
        self._hide_error()
        self.status.setText(status)
        self.progress.show()
        self.engine.start(arguments)
        self._update()
        self._fit()

    def _stop(self):
        """End a running engine without reading anything from it, and take back the folders made for it."""
        task, self._task = self._task, None
        self.engine.blockSignals(True)
        self.engine.stop()
        self.engine.process and self.engine.process.waitForFinished(10000)
        self.engine.blockSignals(False)
        self.progress.hide()
        if task == 'create':
            self._clean_up()
        elif task == 'list':
            self._read_root = None

    def _clean_up(self):
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None
        if self._draft is not None:
            try:
                self._draft.unlink(missing_ok=True)
            except OSError:
                pass
            self._draft = None
        # The deepest first; a folder that holds something stays.
        for folder in self._made:
            try:
                folder.rmdir()
            except OSError:
                break
        self._made = []

    def read_compositions(self):
        root = self.root.text().strip()
        if not root or self.engine.running or self._read_root == root:
            return
        self._read_root = root
        self.compositions.clear()
        self._start('list', ['--list-compositions', '--root', Path(root)], 'Reading the ARXML...')

    def _next(self):
        if self.pages.currentIndex() == 1:
            self._save_order()
        elif self._read_root != self.root.text().strip():
            self.read_compositions()
        else:
            self.create_project()

    def create_project(self):
        root, composition = self.root.text().strip(), self._composition()
        if self.engine.running or not (root and composition and self.place):
            return
        if inside(self.place, root):
            self.message('The project cannot be written inside the codegen root. Choose a place outside it.')
            return
        if self.place.exists():
            if self._chosen:
                self.message(f'{self.place} exists already and is never replaced; choose another name.')
                return
            self._propose()
        try:
            if not self._reserve():
                return
        except OSError as exc:
            folder = self.place.parent
            self._clean_up()
            self.status.setText(f'Cannot create the folder {folder}: {exc}. Choose a place with Change.')
            return
        self.path = self.place
        # The command line writes under a name of this run; the file gets its name once it is complete.
        self._draft = self.path.parent / f'.new-{uuid4().hex}.json'
        self._temp = tempfile.TemporaryDirectory(prefix='asw-sil-new-')
        self._start('create', ['--create-project', self._draft, '--root', Path(root), '--composition', composition,
                               '--report', Path(self._temp.name) / 'report.json'], 'Creating the project...')

    def _reserve(self):
        """Make the folder of the place; only what is made here is removed again. A proposed folder has to be new: if
        someone else has made it meanwhile, the next name is proposed."""
        while self.place is not None:
            folder, taken = self.place.parent, False
            self._made = []
            for part in [*(parent for parent in reversed(folder.parents) if not parent.exists()), folder]:
                try:
                    part.mkdir()
                    self._made.insert(0, part)
                except FileExistsError:
                    taken = part == folder
            if not taken or (self._chosen and self._into_existing):
                return True
            self._clean_up()
            if self._chosen:
                self.message(f'The folder {folder} was created meanwhile. Choose the place again with Change.')
                return False
            self._propose()
            self._update()
        return False

    def _finished(self, code, stopped):
        task, self._task = self._task, None
        self.progress.hide()
        output = self.engine.output_text()
        if task == 'create':
            # A message about the project means the file under its own name, not the draft.
            output = output.replace(self._draft.name, self.path.name)
        if code != 0 or stopped:
            if task == 'list':
                self._read_root = None
            else:
                self._clean_up()
            self._show_error(output, 'The ARXML cannot be read.' if task == 'list' else
                             'The project was not created.')
        elif task == 'list':
            self._take(output)
        else:
            self._publish()
        self._update()
        self._fit()
        # Only now are the widgets enabled again and able to take the focus.
        if not self.engine.running:
            self._first_focus()
        self.finished_step.emit()

    def _publish(self):
        """Give the finished draft the name of the project, then show its order."""
        try:
            self._written = self._create_file(self.path, self._draft.read_bytes())
        except FileExistsError:
            self._clean_up()
            self.status.setText(f'{self.path} was written by someone else meanwhile and is never replaced. Choose a '
                                'place with Change.')
            return
        except OSError as exc:
            self._clean_up()
            self.status.setText(f'Cannot write {self.path}: {exc}. Choose a place with Change.')
            return
        self._own_folders, self._made = self._made, []
        try:
            self.report = json.loads((Path(self._temp.name) / 'report.json').read_text(encoding='utf-8'))
        except (OSError, ValueError) as exc:
            self.status.setText(f'The project was written to {self.path}, but its report cannot be read: {exc}')
        else:
            self._show_schedule()
        self.created = self.path
        self._clean_up()

    def _take(self, output):
        """The compositions that were listed; a single one needs no answer, so its project is created at once."""
        names = [line.strip() for line in output.splitlines() if line.startswith('/')]
        self.status.clear()
        self.compositions.blockSignals(True)
        self.compositions.addItems(names)
        self.compositions.setCurrentIndex(0 if len(names) == 1 else -1)
        self.compositions.blockSignals(False)
        if len(names) > 1:
            self.status.setText(f'{len(names)} compositions were found. Choose the one to test.')
        self._composition_changed()
        if len(names) == 1:
            self.create_project()

    # -- errors -----------------------------------------------------------------------

    def _show_error(self, output, summary):
        headline, lines = error_summary(output)
        self.status.setText(summary)
        self.error.setPlainText('\n'.join(dict.fromkeys([headline, *lines[:12]])))
        self.error.show()
        locations = error_locations(lines) or error_locations([headline])
        file = find_file(locations[0].file, self.root.text().strip() or '.') if locations else None
        self._location = replace(locations[0], file=str(file)) if file else None
        self.open_button.setVisible(self._location is not None and hasattr(self.parent(), 'open_location'))

    def _hide_error(self):
        self.error.hide()
        self.open_button.hide()
        self._location = None

    def open_error(self):
        self.parent().open_location(self._location)

    # -- the order --------------------------------------------------------------------

    def _show_schedule(self):
        self.entries = list(self.report['schedule'])
        self.status.clear()
        self.action.setText('Use this order')
        self.action.setEnabled(True)
        self.cancel.setText('Close')
        self._show_place()
        self._show_stubs()
        self._fill_schedule(None)
        self._show_page(1)
        self.action.setFocus()

    def _show_place(self):
        self.answers.set_text(f'Project written: {self.path}')

    def _show_stubs(self):
        """The operations that nothing provides, first those whose made up data the code may work with."""
        zeros = sorted(self.report['automatic'], key=lambda entry: not entry[1])
        rows = [(name, f'status 0, zero in {", ".join(outputs)}' if outputs else 'status 0') for name, outputs in zeros]
        rows += [(name, 'status 0') for name in self.report['responses']]
        self.stub_box.setVisible(bool(rows))
        self.stub_note.setText(
            f'<b>{len(rows)} {"operation has" if len(rows) == 1 else "operations have"} no provider and '
            f'{"is" if len(rows) == 1 else "are"} answered by a stub.</b> Every run lists them as assumptions. For '
            'other values add rows to the signal definitions of a log scenario, "responses" to the project file, or '
            'out. and status. columns to a CSV scenario.')
        self.stubs.setRowCount(len(rows))
        for row, texts in enumerate(rows):
            for column, text in enumerate(texts):
                fill(self.stubs, row, column, text)

    def _fill_schedule(self, selected):
        self.schedule.setRowCount(len(self.entries))
        proposals = 0
        for row, entry in enumerate(self.entries):
            proposal = entry['reason'].startswith('proposal')
            proposals += proposal
            color = 'warn_back' if proposal else None
            period = 'init' if entry['period_ms'] is None else str(entry['period_ms'])
            why = f'Proposal{entry["reason"].removeprefix("proposal")}' if proposal else entry['reason']
            for column, text in enumerate((str(row), entry['instance'], entry['event'], period, why)):
                item = fill(self.schedule, row, column, text, color=color)
                if column == 4:
                    item.setIcon(icon('unchecked', 'warn') if proposal else QIcon())
        if selected is not None:
            self.schedule.selectRow(selected)
        else:
            self.schedule.clearSelection()
            self.schedule.setCurrentCell(-1, -1)
        total = len(self.entries)
        self.count_label.setText(
            f'{proposals} of {total} lines {"is" if proposals == 1 else "are"} only a proposal: check '
            f'{"it" if proposals == 1 else "them"} against your scheduler.' if proposals
            else f'None of the {total} lines is only a proposal.')
        self.warning.setText('; '.join(self.broken_constraints()))

    def broken_constraints(self):
        """Lines of the timing ARXML that the current order no longer follows."""
        positions = {f'{entry["instance"]}.{entry["event"]}': row for row, entry in enumerate(self.entries)}
        broken = []
        for name, row in positions.items():
            reason = self.entries[row]['reason']
            for relation, wrong in (('after ', lambda other: other > row), ('before ', lambda other: other < row)):
                prefix = f'timing ARXML: {relation}'
                if reason.startswith(prefix) and wrong(positions.get(reason[len(prefix):], row)):
                    broken.append(f'{name} should run {relation}{reason[len(prefix):]} (timing ARXML)')
        return broken

    def can_move(self, row, delta):
        target = row + delta
        return (0 <= row < len(self.entries) and 0 <= target < len(self.entries)
                and (self.entries[row]['period_ms'] is None) == (self.entries[target]['period_ms'] is None))

    def move(self, delta):
        row = self.schedule.currentRow()
        if not self.can_move(row, delta):
            self.warning.setText('Init events run before all periodic events.')
            return
        self.entries[row], self.entries[row + delta] = self.entries[row + delta], self.entries[row]
        self._fill_schedule(row + delta)

    def drop(self, row, before):
        """Move a line in front of another one; init events stay ahead of the periodic ones."""
        if not 0 <= row < len(self.entries):
            return
        target = before - (before > row)
        initial = self.entries[row]['period_ms'] is None
        others = [entry['period_ms'] is None for position, entry in enumerate(self.entries) if position != row]
        if not (all(others[:target]) if initial else not any(others[target:])):
            self.warning.setText('Init events run before all periodic events.')
            return
        self.entries.insert(target, self.entries.pop(row))
        self._fill_schedule(target)

    def _save_order(self):
        order = {(entry['instance'], entry['event']): position for position, entry in enumerate(self.entries)}
        try:
            if not self._unchanged():
                self.message(f'{self.path} was changed outside this dialog; the order is not written into it.')
                return
            project = json.loads(self.path.read_text(encoding='utf-8'))
            for entry in project['schedule']:
                entry['order'] = order[entry['instance'], entry['event']]
            project['schedule'].sort(key=lambda entry: entry['order'])
            self.path.write_text(json.dumps(project, indent=2) + '\n', encoding='utf-8')
            self._written = self.path.read_bytes()
        except (OSError, ValueError, KeyError) as exc:
            self.message(f'Cannot save the order: {exc}')
            return
        self.accept()


# How --check-log names what sets an input: (state, shown word, background), what needs a look first.
CHECK_STATES = (('problem', 'Problem', 'bad_back'), ('empty', 'No data', 'warn_back'), ('unset', 'Not set', 'warn_back'),
                ('remark', 'Note', None), ('constant', 'Constant', None), ('ok', 'OK', None))


class LogScenarioDialog(Dialog):
    """Write the JSON of a log scenario next to the project. What an earlier one used is taken over and summed up in
    one line; Change shows everything."""

    WIDTH, CHECK_WIDTH = 720, 1000
    checked = Signal()

    def __init__(self, project, parent=None, log=None, inputs=None, scenario=None, cflags=()):
        """With scenario, the path of a log scenario, that file is changed; ValueError if it is none."""
        super().__init__(parent)
        self.setWindowTitle('Edit log scenario' if scenario else 'New log scenario')
        self.project = Path(project)
        self.scenario = Path(scenario) if scenario else None
        # Relative names in the file start here.
        self.folder = self.scenario.parent if scenario else self.project.parent
        self.created, self._suggested, self._focused = None, '', False
        self.engine, self.cflags, self._check_folder = EngineProcess(self), list(cflags), None
        self.engine.finished.connect(self._show_check)
        # The files that were taken over; one that is missing has to be replaced first.
        self._remembered = set()
        self.log, self.definitions, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        self.log.setPlaceholderText('The BLF log to replay')
        self.log.textChanged.connect(self._suggest_name)
        self._build()
        if inputs:
            for path, channel in inputs['dbc']:
                self.add_dbc(path, channel)
            self.definitions.setText(inputs['signals'])
            self.warmup.setText(inputs['warmup'])
            self._remembered = {path for path, _ in inputs['dbc']} | {inputs['signals']}
        self.definitions.textChanged.connect(lambda _: self._check_missing())
        self.dbc.itemChanged.connect(lambda _: self._check_missing())
        if log is not None:
            self.log.setText(str(log))
        self.full = True
        if self.scenario is not None:
            self._load()
        self._set_full(not inputs)
        for edit in (self.log, self.start, self.duration):
            edit.textChanged.connect(lambda _: self._forget_check())

    def _load(self):
        """Show what the scenario file holds."""
        try:
            self._original = self.scenario.read_bytes()
            data = json.loads(self._original.decode('utf-8-sig'))
        except (OSError, ValueError) as exc:
            raise ValueError(f'{self.scenario} cannot be read: {exc}') from exc
        inputs = log_inputs(self.scenario)
        if inputs is None or not isinstance(data['log'], str):
            raise ValueError(f'{self.scenario} is not a complete log scenario; correct it in an editor.')
        for path, channel in inputs['dbc']:
            self.add_dbc(path, channel)
        self.log.setText(str((self.folder / data['log']).resolve()))
        self.definitions.setText(inputs['signals'])
        self.warmup.setText(inputs['warmup'])
        self.start.setText(str(data.get('start_ms', '')))
        self.duration.setText(str(data.get('duration_ms', '')))
        self._remembered = {path for path, _ in inputs['dbc']} | {inputs['signals']}
        self.more_button.setChecked(bool(self.start.text() or self.duration.text()))
        self.name.setText(self.scenario.name)
        self.name.setReadOnly(True)
        self.name.setEnabled(False)
        self.create_button.setText('Save changes')

    def _build(self):
        self.summary = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.change_button = quiet_button('Change...')
        self.change_button.clicked.connect(self._change)
        summary = QHBoxLayout()
        summary.setSpacing(theme.GAP)
        summary.addWidget(self.summary, 1)
        summary.addWidget(self.change_button)
        self.missing = QLabel()
        self.missing.setWordWrap(True)
        theme.set_tone(self.missing, 'bad', bold=True)
        self.dbc = QTableWidget(0, 2)
        self.dbc.setHorizontalHeaderLabels(['DBC file', 'Channel (empty: all)'])
        self.dbc.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.dbc.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dbc.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.dbc.verticalHeader().setVisible(False)
        self.dbc.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.dbc.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        # Wrapping would cut a path at its end instead of in the middle.
        self.dbc.setWordWrap(False)
        self.dbc.setTabKeyNavigation(False)
        self.dbc.setMinimumHeight(96)
        self.dbc.setMaximumHeight(130)
        self.add_button, self.remove_button = quiet_button('Add DBC...'), quiet_button('Remove')
        self.add_button.clicked.connect(self._browse_dbc)
        self.remove_button.clicked.connect(self._remove_dbc)
        dbc_box = QVBoxLayout()
        dbc_box.setSpacing(theme.GAP)
        dbc_box.addWidget(self.dbc)
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        row.addWidget(self.add_button)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        dbc_box.addLayout(row)
        self.start, self.duration, self.warmup = QLineEdit(), QLineEdit(), QLineEdit()
        for edit, hint in ((self.start, 'from the first frame: 0'), (self.duration, 'to the last frame'),
                           (self.warmup, 'no warm-up')):
            digits_only(edit)
            edit.setPlaceholderText(hint)
        self.more_button = QToolButton()
        self.more_button.setText('More: start and duration')
        self.more_button.setCheckable(True)
        self.more_button.setAutoRaise(True)
        set_icon(self.more_button, 'right', 'soft')
        self.more_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.more_button.toggled.connect(self._show_more)

        self.form = form = form_layout()
        form.addRow('CAN log (BLF)', self.path_row(self.log, lambda: self._browse(
            self.log, 'CAN log', 'BLF logs (*.blf)')))
        rows = {}

        def add(key, label, content):
            rows[key] = form.rowCount()
            form.addRow(label, content)

        add('summary', 'Inputs', summary)
        add('missing', '', self.missing)
        add('dbc', 'DBC files', dbc_box)
        add('definitions', 'Signal definitions', self.path_row(self.definitions, lambda: self._browse(
            self.definitions, 'Signal definitions of CAN Toolbox',
            'Definitions (*.xlsx *.csv *.yaml *.yml *.json *.txt)')))
        add('warmup', 'Warm-up, ms', self.warmup)
        add('name', 'Scenario name', self.name)
        add('more', '', self.more_button)
        add('start', 'Start, ms', self.start)
        add('duration', 'Duration, ms', self.duration)
        self.rows = rows
        note = text_line('The scenario file is written next to the project. Logged ECU outputs are shown, never judged: '
                         'without a baseline the run ends as NOT CHECKED.', 'soft')
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = buttons.addButton('Create scenario', QDialogButtonBox.ButtonRole.AcceptRole)
        self.create_button.setDefault(True)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setAutoDefault(False)
        buttons.accepted.connect(self.create)
        buttons.rejected.connect(self.reject)
        self.check_button = quiet_button('Check inputs')
        self.check_button.setToolTip('Read the log and show where every input of the composition gets its values; '
                                     'nothing is built or written')
        self.check_button.clicked.connect(self.check_inputs)
        self.check_status = QLabel()
        self.check_status.setWordWrap(True)
        check_row = QHBoxLayout()
        check_row.addWidget(self.check_button)
        check_row.addWidget(self.check_status, 1)
        self.check_table = table(('Result', 'Input', 'Value from', 'Frames', 'Details'), stretch=4)
        self.check_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.check_table.setTabKeyNavigation(False)
        self.check_table.setMinimumHeight(200)
        self.check_table.hide()
        layout = self.body(self.windowTitle(), 'Replay the inputs of a CAN log into the generated code.')
        layout.addLayout(form)
        layout.addLayout(check_row)
        layout.addWidget(self.check_table, 1)
        layout.addWidget(note)
        layout.addWidget(buttons)

    def _set_full(self, full):
        """Everything to be filled in, or one line for what was taken over."""
        self.full = full
        self.form.setRowVisible(self.rows['summary'], not full)
        for row in ('dbc', 'definitions', 'warmup'):
            self.form.setRowVisible(self.rows[row], full)
        self._show_more(self.more_button.isChecked())
        self._check_missing()

    def _show_more(self, shown):
        set_icon(self.more_button, 'down' if shown else 'right', 'soft')
        for row in ('start', 'duration'):
            self.form.setRowVisible(self.rows[row], shown)
        self._fit()

    def _fit(self):
        self.fit(self.WIDTH if self.check_table.isHidden() else self.CHECK_WIDTH)

    def done(self, result):
        self._stop_check()
        super().done(result)

    # -- how the log sets the inputs ----------------------------------------------------

    def check_inputs(self):
        """Let the engine read the log with the files as they are entered here."""
        if self.engine.running:
            return
        try:
            spec = self.description(lambda file: str((self.folder / file).resolve()))
        except ValueError as exc:
            self.message(str(exc))
            return
        self._forget_check()
        self._check_folder = tempfile.TemporaryDirectory(prefix='asw-sil-check-', ignore_cleanup_errors=True)
        folder = Path(self._check_folder.name)
        (folder / 'check.json').write_text(json.dumps(spec), encoding='utf-8')
        self.check_button.setEnabled(False)
        self.check_status.setText('Reading the project and the log...')
        self.engine.start(check_arguments(self.project, folder / 'check.json', folder / 'report.json',
                                          folder / 'w', self.cflags))

    def _stop_check(self):
        if self.engine.running:
            self.engine.blockSignals(True)
            self.engine.stop()
            self.engine.process and self.engine.process.waitForFinished(10000)
            self.engine.blockSignals(False)
        if self._check_folder is not None:
            self._check_folder.cleanup()
            self._check_folder = None

    def _forget_check(self):
        """The shown check is about other files than those that are entered now."""
        self._stop_check()
        self.check_status.clear()
        self.check_button.setEnabled(not self._missing_files())
        if not self.check_table.isHidden():
            self.check_table.hide()
            self._fit()

    def _show_check(self, _code, _stopped):
        report = None
        try:
            report = json.loads((Path(self._check_folder.name) / 'report.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            # The project itself cannot be read, so there is no report.
            self.check_status.setText(f'The inputs cannot be checked: {error_summary(self.engine.output_text())[0]}')
        self._stop_check()
        self.check_button.setEnabled(True)
        if report is not None:
            self._fill_check(report)
        self._fit()
        self.checked.emit()

    def _fill_check(self, report):
        order = [state for state, _, _ in CHECK_STATES]
        rows = [{'state': 'problem', 'name': '', 'source': '', 'frames': None, 'text': text.strip()}
                for text in report['problems']]
        rows += sorted(report['inputs'], key=lambda entry: order.index(entry['state']))
        counts = {state: sum(row['state'] == state for row in rows) for state in order}
        self.check_table.setRowCount(len(rows))
        for row, entry in enumerate(rows):
            _, word, color = CHECK_STATES[order.index(entry['state'])]
            frames = '' if entry['frames'] is None else str(entry['frames'])
            for column, text in enumerate((word, entry['name'], entry['source'], frames, entry['text'])):
                fill(self.check_table, row, column, text, color=color if color and column == 0 else None,
                     align_right=column == 3)
        header = self.check_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.check_table.resizeColumnsToContents()
        for column in (1, 2):
            self.check_table.setColumnWidth(column, min(self.check_table.columnWidth(column), 280))
        self.check_table.show()
        parts = [f'{counts[state]} {text}' for state, text in (
            ('problem', 'with a problem'), ('empty', 'without data'), ('unset', 'not set'), ('remark', 'with a note'),
            ('constant', 'constant'), ('ok', 'OK')) if counts[state]]
        self.check_status.setText(('This scenario cannot run. ' if counts['problem'] else '')
                                  + (', '.join(parts) or 'The composition has no input') + '.')

    def _change(self):
        self._set_full(True)
        self.add_button.setFocus()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._focused:
            self._focused = True
            self._first_focus()

    def _first_focus(self):
        """To the first thing that needs an answer."""
        if not self.log.text():
            self.log.setFocus()
        elif self._missing_files():
            (self.add_button if self.full else self.change_button).setFocus()
        elif self.full and not self.dbc.rowCount():
            self.add_button.setFocus()
        elif self.full and not self.definitions.text():
            self.definitions.setFocus()
        else:
            self.create_button.setFocus()

    def _browse(self, edit, title, filters):
        path = self.ask_file(title, edit.text() or str(self.project.parent), f'{filters};;All files (*)')
        if path:
            edit.setText(path)

    def _browse_dbc(self):
        path = self.ask_file('DBC file', str(self.project.parent), 'DBC files (*.dbc);;All files (*)')
        if path:
            self.add_dbc(path)

    def add_dbc(self, path, channel=''):
        row = self.dbc.rowCount()
        self.dbc.insertRow(row)
        file = QTableWidgetItem(str(path))
        item = QTableWidgetItem(channel)
        item.setForeground(QBrush(theme.qcolor('text')))
        self.dbc.setItem(row, 0, file)
        self.dbc.setItem(row, 1, item)
        self._check_missing()

    def _remove_dbc(self):
        self.dbc.removeRow(self.dbc.currentRow())
        self._check_missing()

    def _dbc_rows(self):
        """(file, channel) of every filled row of the table."""
        rows = []
        for row in range(self.dbc.rowCount()):
            file, channel = self.dbc.item(row, 0), self.dbc.item(row, 1)
            if file is not None and channel is not None:
                rows.append((file.text().strip(), channel.text().strip()))
        return rows

    def _missing_files(self):
        """The files that were taken over, are still asked for and are not there."""
        used = [*(file for file, _ in self._dbc_rows()), self.definitions.text().strip()]
        return [path for path in used if path in self._remembered and not Path(path).is_file()]

    def _check_missing(self):
        missing = self._missing_files()
        self.dbc.blockSignals(True)
        for row in range(self.dbc.rowCount()):
            item = self.dbc.item(row, 0)
            if item is not None:
                gone = item.text().strip() in missing
                item.setIcon(icon('unchecked', 'bad') if gone else QIcon())
                item.setToolTip(f'Missing: {item.text()}' if gone else item.text())
        self.dbc.blockSignals(False)
        if missing:
            advice = 'replace it' if self.full else 'replace it with Change'
            self.missing.setText(f'Missing: {", ".join(Path(path).name for path in missing)}; {advice}.')
            self.missing.setToolTip('\n'.join(missing))
        self.create_button.setEnabled(not missing)
        if 'missing' in getattr(self, 'rows', {}):
            self.form.setRowVisible(self.rows['missing'], bool(missing))
            self._forget_check()
        self._show_summary()
        self._fit()

    def _show_summary(self):
        rows, definitions = self._dbc_rows(), self.definitions.text().strip()
        files = ', '.join(Path(file).name + (f' (channel {channel})' if channel else '') for file, channel in rows)
        warmup = self.warmup.text().strip()
        self.summary.set_text(f'{files}; {Path(definitions).name}; '
                              f'{f"warm-up {warmup} ms" if warmup else "no warm-up"}')
        self.summary.setToolTip('\n'.join([*(file for file, _ in rows), definitions]))

    def _suggest_name(self, text):
        if self.scenario is not None:
            return
        suggestion = propose_scenario_name(self.project.parent, Path(text).stem) if text else ''
        if self.name.text() in ('', self._suggested):
            self.name.setText(suggestion)
        self._suggested = suggestion

    def _relative(self, text):
        path = Path(text)
        if not path.is_absolute():
            return path.as_posix()
        try:
            return Path(os.path.relpath(path, self.folder)).as_posix()
        except ValueError:
            return path.as_posix()

    def inputs(self):
        """What a later log scenario of the project takes over, with full paths."""
        def full(name):
            return str((self.folder / name).resolve())

        return {'dbc': [[full(file), channel] for file, channel in self._dbc_rows()],
                'signals': full(self.definitions.text().strip()), 'warmup': self.warmup.text().strip()}

    def description(self, name=None):
        """The content of the scenario file; name turns the path of a file into its entry."""
        name, dbc = name or self._relative, []
        for file, channel in self._dbc_rows():
            file = name(file)
            if not channel:
                dbc.append(file)
            elif channel.isascii() and channel.isdigit() and int(channel) > 0:
                dbc.append({'file': file, 'channel': int(channel)})
            else:
                raise ValueError(f'The channel "{channel}" is not a number from 1 on.')
        if not (self.log.text().strip() and self.definitions.text().strip() and dbc):
            raise ValueError('A log scenario needs the log, at least one DBC file and the signal definitions.')
        result = {'log': name(self.log.text().strip()), 'dbc': dbc,
                  'signals': name(self.definitions.text().strip())}
        for key, edit in (('start_ms', self.start), ('duration_ms', self.duration), ('warmup_ms', self.warmup)):
            if edit.text().strip():
                result[key] = int(edit.text())
        return result

    def create(self):
        name = self.name.text().strip()
        try:
            missing = self._missing_files()
            if missing:
                raise ValueError(f'Missing: {", ".join(missing)}')
            spec = self.description()
            if self.scenario is not None:
                self._save(spec)
                return
            if not name or Path(name).name != name:
                raise ValueError('Give the scenario a file name without folders.')
            path = self.project.parent / (name if name.lower().endswith('.json') else f'{name}.json')
            with path.open('x', encoding='utf-8') as stream:
                json.dump(spec, stream, indent=2)
                stream.write('\n')
        except FileExistsError:
            self.message(f'{path.name} already exists next to the project; choose another name.')
            return
        except (OSError, ValueError) as exc:
            self.message(str(exc))
            return
        self.created = path
        self.accept()

    def _save(self, spec):
        if self.scenario.read_bytes() != self._original:
            raise ValueError(f'{self.scenario.name} was changed outside this dialog and is not written over. '
                             'Open the dialog again.')
        replace_file(self.scenario, lambda target: Path(target).write_text(json.dumps(spec, indent=2) + '\n',
                                                                          encoding='utf-8'))
        self.created = self.scenario
        self.accept()


class RunSettingsDialog(Dialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Run settings')
        self.warmup = QLineEdit(settings.warmup_ms)
        digits_only(self.warmup)
        self.warmup.setPlaceholderText('none')
        self.policy = QLineEdit(settings.policy)
        self.policy.setPlaceholderText('exact comparison')
        self.cflags = QPlainTextEdit('\n'.join(settings.cflags))
        self.cflags.setPlaceholderText('One argument per line, for example /DTEST_MODE=1')
        self.tolerances = QPlainTextEdit('\n'.join(settings.tolerances))
        self.tolerances.setPlaceholderText('One signal per line, for example PP_Control_SpeedLimit=0.5')
        self.time_tolerance = QLineEdit(settings.time_tolerance_ms)
        digits_only(self.time_tolerance)
        self.time_tolerance.setPlaceholderText('none')
        for edit in (self.cflags, self.tolerances):
            edit.setProperty('entry', True)
            edit.setTabChangesFocus(True)
            edit.setFixedHeight(76)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout = self.body('Run settings', 'They hold for every run of this project.')
        for title, note, rows in (
                ('Build and comparison', 'A log scenario takes its warm-up from its own file.',
                 (('Warm-up of CSV scenarios, ms', self.warmup),
                  ('Comparison policy file', self.path_row(self.policy, self._browse_policy)),
                  ('Extra compiler arguments', self.cflags))),
                ('Test cases', 'The tolerances are physical and hold where a test case gives none.',
                 (('Tolerances', self.tolerances), ('Time tolerance, ms', self.time_tolerance)))):
            head = QVBoxLayout()
            head.setSpacing(0)
            head.addWidget(text_line(title, bold=True))
            head.addWidget(text_line(note, 'soft'))
            layout.addSpacing(theme.TIGHT)
            layout.addLayout(head)
            form = form_layout()
            for label, content in rows:
                label = QLabel(label)
                # The fields of both parts begin at the same place.
                label.setMinimumWidth(190)
                form.addRow(label, content)
            layout.addLayout(form)
        layout.addStretch(1)
        layout.addWidget(buttons)
        self.fit(620)

    def _accept(self):
        from sil_testcase import parse_tolerances

        try:
            parse_tolerances(self.settings().tolerances, None)
        except ValueError as exc:
            self.message(str(exc).replace('--tolerance', 'Tolerances:', 1))
            return
        self.accept()

    def _browse_policy(self):
        path = self.ask_file('Comparison policy', self.policy.text(), 'JSON files (*.json);;All files (*)')
        if path:
            self.policy.setText(path)

    def settings(self):
        return RunSettings(self.warmup.text().strip(), self.policy.text().strip(),
                           [line.strip() for line in self.cflags.toPlainText().splitlines() if line.strip()],
                           [line.strip() for line in self.tolerances.toPlainText().splitlines() if line.strip()],
                           self.time_tolerance.text().strip())


# Bold names are those of buttons and entries of the window; a test holds them and the shortcuts against it.
HELP = """
<h2>1. Open a project</h2>
<p><b>Open project...</b> or <b>New from codegen folder...</b>, or drop either on the window. For a new project check
the lines marked as a proposal, then <b>Use this order</b>.</p>
<h2>2. Run</h2>
<p>Choose a scenario in the list on the left, or drop one; a result stays in the list and is a click away.
<b>Add</b> above the list makes new ones: <b>New from CAN log...</b> makes one from a BLF log, and
<b>Edit log scenario...</b> replaces a wrong DBC or definitions file in it. <b>Check inputs</b> in either shows
where every input gets its values, before anything is built. <b>Log to test case...</b> writes the inputs of a log
as a test case, where you change them and add what is expected. <b>New test case...</b> and <b>Edit test case...</b>
open a table above the result, with one row per step; the scope shades the time of the current step. Under
Set an input keeps its value until a later step changes it (grey), under Expect stands what an output must be, such as
80 \u00b1 0.5, &lt;= 80, until 490 ms, or 0, within 20 ms. The field above the table takes a part of a name and gives the signal a column, <b>Signals...</b> chooses
all columns, <b>Save and run</b> (F5)
marks the checks that failed, and <b>Take over outputs</b> writes what the last run gave into the selected cells;
check those values, because a fault of the code would become an expected value. Then <b>Run</b>.</p>
<p>Under <b>Settings</b>, <b>View test case...</b> shows a test case in words, one line per value with a search, and
<b>Export test case...</b> writes it as CSV for a spreadsheet, or a CSV one as JSON. Both are the same test case: either
form can be run, edited, checked and be part of a test folder.</p>
<h2>3. Read the verdict</h2>
<table>
<tr><td>PASS</td><td>All expected values match.</td></tr>
<tr><td>UNCHANGED</td><td>Same outputs as the baseline, which may hold the same fault.</td></tr>
<tr><td>FAIL</td><td>An expected value differs.</td></tr>
<tr><td>CHANGED</td><td>Outputs differ from the baseline.</td></tr>
<tr><td>NOT CHECKED</td><td>Nothing was compared.</td></tr>
<tr><td>ERROR</td><td>No result: files, build, run or comparison.</td></tr>
<tr><td>OUTDATED</td><td>Something changed after the shown run.</td></tr>
</table>
<p>An <i>assumption</i> is something the run filled in because the scenario did not set it, such as an input held at
its initial value or a default answer of a service. The verdict holds only with these. A result on the PC says nothing
about timing, the target compiler or the hardware.</p>
<h2>4. Find a fault</h2>
<p>After FAIL or CHANGED the first difference is selected; <b>Next difference</b> walks through the others. The
inspector on the right shows who writes the signal, and what that component reads, at the end of the tick and of the
tick before. Elements that are connected but that its code never reads are left out and only counted.
A dot marks a value that changed in this tick. Where the component ran before its inputs were written, a note below the
list says which value it used; it also says so where the order does not tell.
Click a wrong input to follow it; <b>Back</b> returns. If the values the component used are right and its output is
wrong, look for the fault in that component.</p>
<p><b>Fault trace</b> shows this way at once: the components from the start of the difference to those that took it
over, on one time axis. <i>Starts here</i> means that everything other components gave it was compared and matches up to
there; <i>First seen here</i> means that something was not compared, which the line above names.</p>
<p><b>Debug here</b> opens VS Code (with the C/C++ extension); press F5 there, and the program stops where the value
is written. A <b>Debug</b> button under <b>Runnables and calls of this tick</b> stops in that runnable.</p>
<h2>The workbench</h2>
<p><b>Overview</b> says what was run, what it was compared with, whether its files changed since and which signals
differ. <b>System</b> (the wheel moves it up and down, with Shift to the sides, with Ctrl it zooms, and <b>Fit</b> takes it back) draws the
component that writes the selected signal with what feeds it and who reads it, above the
curves; the border of a component and &Delta; show a difference at the cursor. A click follows a signal or a component, a
double click opens the curve at the same time. <b>Scope</b> gives the curves the whole place. The divider between the
two can be dragged; <b>Reset layout</b>, under <b>View</b> in <b>Settings</b>, puts every part back. <b>Execution</b>
puts the runnables and recorded samples of every tick below the system; a click on a row moves the cursor there.</p>
<p>The box beside Run chooses a layout: Default (<b>System</b>), Analysis (<b>Scope</b>), Debug (<b>Execution</b>) and
Test, which opens the test case of the scenario above the recorded result. A draft never changes that verdict.</p>
<p>Below the verdict a strip names one signal that differs, with its value, what was wanted and &Delta; at the cursor.
Its arrows step through the differing samples; a dash means that the cursor is not on one.</p>
<p><b>Signal watch</b> below the inspector lists chosen signals: drag them there, use <b>+ Watch</b> or the menu of a
signal. <b>Detach</b> moves it into a window of its own, <b>Collapse</b> keeps its title, Delete removes a row. A right
click on a signal in the list, the diagram or the watch adds it to the scope or the watch, shows it in the system,
traces its source, shows its consumers or copies its name, value or path. <b>Trace source</b> in the inspector does the
same as that entry.</p>
<h2>Sessions, history and problems</h2>
<p><b>Run history</b> at the lower edge lists the recorded results of single runs; a run of a whole test folder keeps its
results in the list of tests and its report. Opening a recorded one runs nothing and says when it was recorded.
<b>Save session</b> keeps the layout, theme, cursors, scenario, selection, watch, comparison, lanes and the shown result;
<b>Restore session</b> brings them back if the recorded result is unchanged. A result whose files changed since is marked
OUTDATED. <b>Problems</b> lists errors of the build and the simulation apart from test failures, and <b>Build log</b> what was printed before the replay. <b>Run configuration...</b> shows what the next run
uses. <b>Export Scope as SVG...</b> and <b>Export System as SVG...</b> write vector pictures.</p>
<h2>5. Compare a new release</h2>
<p><b>Save as baseline</b> records the outputs. After a change of the code, choose it under <b>Compare with</b>.</p>
<p><b>Plot only (display mode)</b> in that menu shows the curves without any comparison: PASS, FAIL, expected values and
differences are hidden and the verdict reads PLOT ONLY. It changes only what is shown; runs compare and record as before.
Errors and NOT CHECKED still show, and the log and exported data stay complete.</p>
<h2>Signals and scope</h2>
<p>The list shows the signals that differ first, then the others under the component that writes them, each with its
value at the cursor. A click plots a signal in a preview lane that the next click replaces; its check box keeps it. A
double click on one that differs goes to its first tick. <b>In scope</b> lists only the plotted ones, and Ctrl+1 only those
that differ.</p>
<p>In the <b>Scope</b> and the <b>Fault trace</b> a click moves the cursor, a drag of a cursor moves it too, another drag
pans, the wheel zooms, and <b>Cursor B</b> (or Shift+click or Ctrl+click) measures A minus B in time and in the value
of the selected signal.
Rest the mouse on a curve to read its value. <b>Go to difference</b> zooms to where the selected signal differs, in time
and in value. <b>Previous change</b> and <b>Next change</b> move the cursor to where the selected signal changes. In the
menu of <b>Fit</b>, <b>Fit time</b> and <b>Fit values</b> leave the other axis alone; the menu of a lane (right click)
fixes its value range. <b>Values of all shown signals</b> has the smallest and largest value between the cursors, or in
the shown time. The time of the cursor stands below the curves.</p>
<p><b>Play</b> and the slider at the bottom move the cursor through the loaded result; nothing runs. Playing pauses when
the view, the result or the project changes.</p>
<h2>Colors of the curves</h2>
<table>
<tr><td>Curve</td><td>The value of the run; a signal keeps its color wherever it is shown</td></tr>
<tr><td>Red curve</td><td>The value is wrong; the dashed line on it is what was expected</td></tr>
<tr><td>Orange curve</td><td>The value changed; the dashed line on it is the baseline</td></tr>
<tr><td>Green line below</td><td>The value was compared here and is right</td></tr>
<tr><td>No line below</td><td>Nothing was compared here, so the curve says nothing about right or wrong</td></tr>
<tr><td>Thin pair</td><td>The tolerance around the expected value</td></tr>
<tr><td>Line with triangles</td><td>The limits of a test case</td></tr>
<tr><td>Blue area</td><td>The time in which an expected value may come</td></tr>
<tr><td>Dashed</td><td>Expected or baseline, where it differs</td></tr>
<tr><td>Points</td><td>Logged values</td></tr>
<tr><td>Hatched</td><td>The warm-up, which is not judged</td></tr>
<tr><td>Dark yellow line below</td><td>No input samples in the log</td></tr>
<tr><td>Purple bar below</td><td>Not a number, or infinite</td></tr>
</table>
<p>A test case that is edited shades the time of its current step. A right click on a bar or a title, or <b>View</b> under
<b>Settings</b>, hides parts of the window. The buttons at the right of the verdict
open the assumptions and the <b>Log</b> below the scope.</p>
<h2>Shortcuts</h2>
<table>
<tr><td>Ctrl+K</td><td>Find a command, a test or a signal by its name, as the box in the middle of the toolbar</td></tr>
<tr><td>Ctrl+O / Ctrl+N / Ctrl+L</td><td>Open / new project / new log scenario</td></tr>
<tr><td>Ctrl+Shift+L</td><td>Edit the log scenario</td></tr>
<tr><td>Ctrl+T / Ctrl+Shift+T / Ctrl+Shift+V</td><td>New / edit / view test case</td></tr>
<tr><td>F5 / Shift+F5</td><td>Run, or save and run the test case that is edited / stop</td></tr>
<tr><td>F4 / F9</td><td>Next difference / Debug here</td></tr>
<tr><td>Ctrl+Shift+O</td><td>Choose a folder of tests</td></tr>
<tr><td>Ctrl+F5 / Ctrl+Shift+F5</td><td>Run all tests of the folder / those that are not good</td></tr>
<tr><td>F8</td><td>Next test that is not good</td></tr>
<tr><td>Ctrl+B / Ctrl+M</td><td>Save as baseline / Compare with</td></tr>
<tr><td>Ctrl+F</td><td>Search the signals; in a test case, choose its signals</td></tr>
<tr><td>Ctrl+1 / Ctrl+2 / Ctrl+3 / Ctrl+4</td><td>Signals that differ / System / Assumptions / Log</td></tr>
<tr><td>Escape</td><td>Close the area below the scope</td></tr>
<tr><td>G</td><td>Fault trace</td></tr>
<tr><td>Left / Right / Shift+Left / Shift+Right</td><td>Move the cursor one tick / ten ticks</td></tr>
<tr><td>Ctrl+Left / Ctrl+Right</td><td>Previous / next change of the selected signal</td></tr>
<tr><td>F / C / Z / B</td><td>Fit the run / fit the cursors / zoom box / cursor B</td></tr>
<tr><td>T / V / D</td><td>Fit time / fit values / fit the difference</td></tr>
<tr><td>Ctrl+E / Ctrl+Shift+E</td><td>Export CSV / picture</td></tr>
<tr><td>Ctrl+, / F1</td><td>Run settings / this help</td></tr>
</table>
"""


class FactsDialog(Dialog):
    """Named facts, such as what a run is made of or what a project is; with run it offers to start that run."""

    def __init__(self, title, what, rows, run=None, parent=None):
        """run is the action that the Run button stands for, or None."""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.rows = dict(rows)
        form = form_layout()
        for name, value in rows:
            label = QLabel(value)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                          | Qt.TextInteractionFlag.TextSelectableByKeyboard)
            form.addRow(name, label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        self.run_button = None
        if run is not None:
            self.run_button = buttons.addButton('Run', QDialogButtonBox.ButtonRole.AcceptRole)
            self.run_button.setEnabled(run.isEnabled())
            self.run_button.setToolTip(run.toolTip())
            buttons.accepted.connect(self.accept)
        layout = self.body(title, what)
        layout.addLayout(form)
        layout.addWidget(buttons)
        self.fit(620)


class ValueRangeDialog(Dialog):
    """The smallest and largest value that the axis of a lane shows."""

    def __init__(self, low, high, unit='', parent=None):
        super().__init__(parent)
        self.setWindowTitle('Fixed value range')
        self.low, self.high = QLineEdit(f'{low:.6g}'), QLineEdit(f'{high:.6g}')
        self.problem = QLabel()
        theme.set_tone(self.problem, 'bad')
        self.values = None
        form = form_layout()
        suffix = f' [{unit}]' if unit else ''
        form.addRow(f'Smallest value{suffix}', self.low)
        form.addRow(f'Largest value{suffix}', self.high)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = self.body('Fixed value range', 'Neither Fit nor the zoom box changes the range of this lane then.')
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)
        self.low.selectAll()

    def accept(self):
        try:
            low, high = float(self.low.text()), float(self.high.text())
        except ValueError:
            self.problem.setText('Enter two numbers, such as -12.5 and 40.')
            return
        if not (math.isfinite(low) and math.isfinite(high) and low < high):
            self.problem.setText('The largest value must be above the smallest one.')
            return
        self.values = low, high
        super().accept()


class HelpDialog(Dialog):
    """One page per part of the help, with their titles on the left."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Help')
        self.resize(940, 640)
        self.pages = [part.split('</h2>', 1) for part in HELP.split('<h2>')[1:]]
        self.titles = QListWidget()
        # Before it measures its lines, whose height comes from the style.
        self.titles.ensurePolished()
        self.titles.addItems([title for title, _ in self.pages])
        self.titles.setFixedWidth(210)
        self.text = QTextBrowser()
        self.text.setProperty('plain', True)
        self.titles.currentRowChanged.connect(self._show)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout = self.body('Help')
        row = QHBoxLayout()
        row.setSpacing(theme.WIDE)
        row.addWidget(self.titles)
        row.addWidget(self.text, 1)
        layout.addLayout(row, 1)
        layout.addWidget(buttons)
        self.titles.setCurrentRow(0)

    def _show(self, row):
        title, content = self.pages[row]
        # The colors are taken now, because the theme may have changed while the dialog was closed.
        self.text.document().setDefaultStyleSheet(
            f'td {{ padding: 5px 24px 5px 0; }} p {{ line-height: 135%; }} b {{ color: {theme.color("accent")}; }}')
        self.text.setHtml(f'<h2>{title}</h2>{content}')

    def showEvent(self, event):
        self._show(max(self.titles.currentRow(), 0))
        super().showEvent(event)
