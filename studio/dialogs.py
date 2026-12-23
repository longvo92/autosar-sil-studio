"""New project, new log scenario, settings of a run and help."""
import json
import os
from pathlib import Path
import tempfile

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor, QIntValidator
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QStackedWidget, QTableWidget, QTableWidgetItem, QTextBrowser,
                               QVBoxLayout, QWidget)

from studio.runner import EngineProcess
from studio.session import RunSettings, error_summary
from studio.values import fill, table


ORDER_NOTE = ('<b>The order matters.</b> In each tick the runnables run from top to bottom: a wrong order delays a '
              'value by one tick or computes with an old one. Lines marked <b>proposal</b> are only a guess of the '
              'tool; check them against your scheduler. Init events always run before periodic ones.')


class Dialog(QDialog):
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
        row.addWidget(edit, 1)
        button = QPushButton('Browse...')
        button.setAutoDefault(False)
        button.clicked.connect(browse)
        row.addWidget(button)
        return row


class NewProjectDialog(Dialog):
    """Create a project from a codegen root with --create-project, then check the proposed schedule."""

    finished_step = Signal()

    def __init__(self, parent=None, root=None):
        super().__init__(parent)
        self.setWindowTitle('New project')
        self.resize(860, 520)
        self.created = None
        self.report = None
        self.engine = EngineProcess(self)
        self.engine.finished.connect(self._finished)
        self._task = None
        self._temp = None

        self.root = QLineEdit()
        self.root.setPlaceholderText('Folder that holds the composition ARXML and the *_autosar_rtw folders')
        self.root.editingFinished.connect(self.read_compositions)
        self.compositions = QComboBox()
        self.file = QLineEdit()
        self.file.setPlaceholderText('New project file, for example D:/tests/my_system/project.json')
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        first = QWidget()
        form = QFormLayout(first)
        form.addRow('Codegen root', self.path_row(self.root, self._browse_root))
        form.addRow('Composition', self.compositions)
        form.addRow('Project file', self.path_row(self.file, self._browse_file))
        note = QLabel('Nothing is written into the codegen folders. The folder of the project file must exist, and '
                      'an existing file is never replaced.')
        note.setWordWrap(True)
        form.addRow(note)
        form.addRow(self.status)

        second = QWidget()
        layout = QVBoxLayout(second)
        layout.setContentsMargins(0, 0, 0, 0)
        order_note = QLabel(ORDER_NOTE)
        order_note.setWordWrap(True)
        layout.addWidget(order_note)
        self.schedule = table(('Order', 'Component', 'Event', 'ms', 'Why'), stretch=4)
        layout.addWidget(self.schedule, 1)
        buttons = QHBoxLayout()
        self.up = QPushButton('Move up')
        self.up.clicked.connect(lambda: self.move(-1))
        self.down = QPushButton('Move down')
        self.down.clicked.connect(lambda: self.move(1))
        for button in (self.up, self.down):
            button.setAutoDefault(False)
            buttons.addWidget(button)
        self.warning = QLabel()
        self.warning.setStyleSheet('color: #a3201a;')
        self.warning.setWordWrap(True)
        buttons.addWidget(self.warning, 1)
        layout.addLayout(buttons)
        self.answers = QLabel()
        self.answers.setWordWrap(True)
        layout.addWidget(self.answers)

        self.pages = QStackedWidget()
        self.pages.addWidget(first)
        self.pages.addWidget(second)
        self.buttons = QDialogButtonBox()
        self.action = self.buttons.addButton('Create', QDialogButtonBox.ButtonRole.AcceptRole)
        self.cancel = self.buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        self.action.clicked.connect(self._next)
        self.cancel.clicked.connect(self.reject)
        outer = QVBoxLayout(self)
        outer.addWidget(self.pages, 1)
        outer.addWidget(self.buttons)
        self.entries = []
        if root is not None:
            self.root.setText(str(root))
            self.read_compositions()

    def done(self, result):
        if self.engine.running:
            self.engine.stop()
            self.engine.process and self.engine.process.waitForFinished(10000)
        super().done(result)

    def _browse_root(self):
        folder = self.ask_folder('Codegen root', self.root.text())
        if folder:
            self.root.setText(folder)
            self.read_compositions()

    def _browse_file(self):
        start = self.file.text() or str(Path(self.root.text() or '.').parent / 'project.json')
        path = self.ask_save('New project file', start, 'Project files (*.json)')
        if path:
            self.file.setText(path)

    def _start(self, task, arguments):
        self._task = task
        self.action.setEnabled(False)
        self.status.setText('Reading the ARXML...')
        self.engine.start(arguments)

    def read_compositions(self):
        root = self.root.text().strip()
        if not root or self.engine.running or getattr(self, '_read_root', None) == root:
            return
        self._read_root = root
        self.compositions.clear()
        self._start('list', ['--list-compositions', '--root', Path(root)])

    def _next(self):
        if self.pages.currentIndex() == 1:
            self._save_order()
            return
        root, path = self.root.text().strip(), self.file.text().strip()
        if not root or not path:
            self.status.setText('Choose the codegen root and the name of the project file.')
            return
        if self.engine.running:
            return
        path = Path(path)
        if path.suffix.lower() != '.json':
            path = path.with_name(path.name + '.json')
        self.path = path.resolve()
        self._temp = tempfile.TemporaryDirectory(prefix='asw-sil-new-')
        arguments = ['--create-project', self.path, '--root', Path(root), '--report',
                     Path(self._temp.name) / 'report.json']
        if self.compositions.currentText():
            arguments += ['--composition', self.compositions.currentText()]
        self._start('create', arguments)

    def _finished(self, code, stopped):
        task, self._task = self._task, None
        self.action.setEnabled(True)
        output = self.engine.output_text()
        if code != 0 or stopped:
            headline, lines = error_summary(output)
            self.status.setText('\n'.join([headline, *lines[1:12]]))
            if task == 'list':
                self._read_root = None
        elif task == 'list':
            self.compositions.addItems([line.strip() for line in output.splitlines() if line.startswith('/')])
            count = self.compositions.count()
            self.status.setText('' if count == 1 else f'{count} compositions; check which one you want.')
        else:
            try:
                self.report = json.loads((Path(self._temp.name) / 'report.json').read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                self.status.setText(f'The project was written, but its report cannot be read: {exc}')
            else:
                self._show_schedule()
            self.created = self.path
        if task == 'create' and self._temp is not None:
            self._temp.cleanup()
            self._temp = None
        self.finished_step.emit()

    def _show_schedule(self):
        self.entries = list(self.report['schedule'])
        self.pages.setCurrentIndex(1)
        self.action.setText('Save order and open')
        self.cancel.setText('Close')
        lines = [f'Project written: {self.path}']
        if self.report['responses']:
            lines.append('Answered with status 0, because unconnected and without data: '
                         + ', '.join(self.report['responses']))
        if self.report['missing']:
            lines.append('Still need a response (add "responses" to the project, or out. and status. columns): '
                         + ', '.join(name for name, _ in self.report['missing']))
        self.answers.setText('\n'.join(lines))
        self._fill_schedule(None)

    def _fill_schedule(self, selected):
        self.schedule.setRowCount(len(self.entries))
        for row, entry in enumerate(self.entries):
            proposal = entry['reason'].startswith('proposal')
            color = QColor('#fdefc3') if proposal else None
            period = 'init' if entry['period_ms'] is None else str(entry['period_ms'])
            for column, text in enumerate((str(row), entry['instance'], entry['event'], period, entry['reason'])):
                fill(self.schedule, row, column, text, color=color)
        if selected is not None:
            self.schedule.selectRow(selected)
        else:
            self.schedule.clearSelection()
            self.schedule.setCurrentCell(-1, -1)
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

    def _save_order(self):
        order = {(entry['instance'], entry['event']): position for position, entry in enumerate(self.entries)}
        try:
            project = json.loads(self.path.read_text(encoding='utf-8'))
            for entry in project['schedule']:
                entry['order'] = order[entry['instance'], entry['event']]
            project['schedule'].sort(key=lambda entry: entry['order'])
            self.path.write_text(json.dumps(project, indent=2) + '\n', encoding='utf-8')
        except (OSError, ValueError, KeyError) as exc:
            self.message(f'Cannot save the order: {exc}')
            return
        self.accept()


class LogScenarioDialog(Dialog):
    """Write the JSON of a log scenario next to the project."""

    def __init__(self, project, parent=None, log=None):
        super().__init__(parent)
        self.setWindowTitle('New log scenario')
        self.resize(760, 460)
        self.project = Path(project)
        self.created = None
        self.log, self.definitions, self.name = QLineEdit(), QLineEdit(), QLineEdit()
        self.log.textChanged.connect(self._suggest_name)
        self._suggested = ''
        self.dbc = QTableWidget(0, 2)
        self.dbc.setHorizontalHeaderLabels(['DBC file', 'Channel (empty: all)'])
        self.dbc.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.dbc.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.dbc.verticalHeader().setVisible(False)
        self.dbc.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        add, remove = QPushButton('Add DBC...'), QPushButton('Remove')
        for button in (add, remove):
            button.setAutoDefault(False)
        add.clicked.connect(self._browse_dbc)
        remove.clicked.connect(lambda: self.dbc.removeRow(self.dbc.currentRow()))
        dbc_box = QVBoxLayout()
        dbc_box.addWidget(self.dbc)
        row = QHBoxLayout()
        row.addWidget(add)
        row.addWidget(remove)
        row.addStretch(1)
        dbc_box.addLayout(row)
        self.start, self.duration, self.warmup = QLineEdit(), QLineEdit(), QLineEdit()
        for edit, hint in ((self.start, 'from the first frame: 0'), (self.duration, 'to the last frame'),
                           (self.warmup, 'no warm-up')):
            edit.setValidator(QIntValidator(0, 2147483647, self))
            edit.setPlaceholderText(hint)
        form = QFormLayout()
        form.addRow('CAN log (BLF)', self.path_row(self.log, lambda: self._browse(
            self.log, 'CAN log', 'BLF logs (*.blf)')))
        form.addRow('DBC files', dbc_box)
        form.addRow('Signal definitions', self.path_row(self.definitions, lambda: self._browse(
            self.definitions, 'Signal definitions of CAN Toolbox',
            'Definitions (*.xlsx *.csv *.yaml *.yml *.json *.txt)')))
        form.addRow('Start, ms', self.start)
        form.addRow('Duration, ms', self.duration)
        form.addRow('Warm-up, ms', self.warmup)
        form.addRow('Scenario name', self.name)
        note = QLabel('The scenario file is written next to the project. Logged ECU outputs are shown, never judged: '
                      'without a baseline the run ends as NOT CHECKED.')
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.create)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)
        if log is not None:
            self.log.setText(str(log))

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
        self.dbc.setItem(row, 0, QTableWidgetItem(str(path)))
        item = QTableWidgetItem(channel)
        item.setForeground(QBrush(QColor('#191919')))
        self.dbc.setItem(row, 1, item)

    def _suggest_name(self, text):
        suggestion = Path(text).stem if text else ''
        if self.name.text() in ('', self._suggested):
            self.name.setText(suggestion)
        self._suggested = suggestion

    def _relative(self, text):
        path = Path(text)
        if not path.is_absolute():
            return path.as_posix()
        try:
            return Path(os.path.relpath(path, self.project.parent)).as_posix()
        except ValueError:
            return path.as_posix()

    def description(self):
        """The content of the scenario file."""
        dbc = []
        for row in range(self.dbc.rowCount()):
            file = self._relative(self.dbc.item(row, 0).text().strip())
            channel = self.dbc.item(row, 1).text().strip()
            if not channel:
                dbc.append(file)
            elif channel.isascii() and channel.isdigit() and int(channel) > 0:
                dbc.append({'file': file, 'channel': int(channel)})
            else:
                raise ValueError(f'The channel "{channel}" is not a number from 1 on.')
        if not (self.log.text().strip() and self.definitions.text().strip() and dbc):
            raise ValueError('A log scenario needs the log, at least one DBC file and the signal definitions.')
        result = {'log': self._relative(self.log.text().strip()), 'dbc': dbc,
                  'signals': self._relative(self.definitions.text().strip())}
        for key, edit in (('start_ms', self.start), ('duration_ms', self.duration), ('warmup_ms', self.warmup)):
            if edit.text().strip():
                result[key] = int(edit.text())
        return result

    def create(self):
        name = self.name.text().strip()
        try:
            spec = self.description()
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


class RunSettingsDialog(Dialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Settings of a run')
        self.resize(560, 320)
        self.warmup = QLineEdit(settings.warmup_ms)
        self.warmup.setValidator(QIntValidator(0, 2147483647, self))
        self.warmup.setPlaceholderText('none')
        self.policy = QLineEdit(settings.policy)
        self.policy.setPlaceholderText('exact comparison')
        self.cflags = QPlainTextEdit('\n'.join(settings.cflags))
        self.cflags.setPlaceholderText('One argument per line, for example /DTEST_MODE=1')
        form = QFormLayout()
        form.addRow('Warm-up of CSV scenarios, ms', self.warmup)
        form.addRow('Comparison policy file', self.path_row(self.policy, self._browse_policy))
        form.addRow('Extra compiler arguments', self.cflags)
        note = QLabel('A log scenario takes its warm-up from its own file.')
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)

    def _browse_policy(self):
        path = self.ask_file('Comparison policy', self.policy.text(), 'JSON files (*.json);;All files (*)')
        if path:
            self.policy.setText(path)

    def settings(self):
        return RunSettings(self.warmup.text().strip(), self.policy.text().strip(),
                           [line.strip() for line in self.cflags.toPlainText().splitlines() if line.strip()])


HELP = """
<h2>What the verdicts mean</h2>
<table cellpadding="4">
<tr><td><b>PASS</b></td><td>The scenario has expected values and all of them match after the warm-up.</td></tr>
<tr><td><b>UNCHANGED</b></td><td>The outputs are the same as in the baseline. That does not prove that they are
correct: the baseline may hold the same fault.</td></tr>
<tr><td><b>FAIL</b></td><td>At least one expected value differs.</td></tr>
<tr><td><b>CHANGED</b></td><td>Outputs differ from the baseline.</td></tr>
<tr><td><b>ERROR</b></td><td>No result: a problem of the input files, the build, the run or the comparison.</td></tr>
<tr><td><b>NOT CHECKED</b></td><td>The run finished, but nothing was compared.</td></tr>
<tr><td><b>OUTDATED</b></td><td>The project, a source, the scenario or a setting changed after the shown run.</td></tr>
</table>
<p>A PASS or UNCHANGED on the PC says nothing about timing, the target compiler, the operating system or the
hardware of the ECU.</p>
<h2>Comparing a new release with the old one</h2>
<p><b>Save as baseline</b> (Ctrl+B) runs again and records the outputs, in the folder <code>baselines</code> next to the
project. A baseline is never replaced, and a failed run is not recorded. After a change of the code, choose the folder
under <b>Compare with</b> (Ctrl+M). UNCHANGED says that the outputs are equal, not that they are correct.</p>
<h2>What an assumption is</h2>
<p>Something that the run had to fill in because the scenario did not set it: an input held at its initial value,
a service answered by a default, a signal limited to the range of its type. The verdict holds only with these
assumptions. Their number is in the verdict bar; a click lists them.</p>
<h2>How to find a fault</h2>
<ol>
<li>Run the scenario (F5). After a FAIL or CHANGED the first wrong signal is selected and the cursor is on its
first wrong tick. <b>Next difference</b> (F4) walks through all signals that differ.</li>
<li>The <b>inspector</b> on the right shows that signal, the component that writes it, and the inputs and own
variables of that component now and one tick before.</li>
<li>If the inputs are right and the output is wrong, the fault is in that component. If an input is already wrong,
click it (or walk the list with the arrow keys and press Enter): the inspector moves to it and the scope plots it.
<b>Back</b> returns. Repeat.</li>
<li><b>Connections</b>, below the scope, draws the same as a picture; a click in it moves the inspector.</li>
<li><b>Runnables and calls of this tick</b>, at the bottom of the inspector, show what ran and in which order.</li>
<li>Click <b>Debug here</b> (F9). VS Code opens; press F5 there. The program stops where the component writes the
shown signal, at the cursor or the last time before it.</li>
</ol>
<h2>Debug here</h2>
<p>It stops where the signal, inter-runnable variable or call that the inspector shows is written, before the value is
written. The <b>Debug</b> button of a runnable stops at the first RTE access of that runnable instead, which shows how
a value is calculated. In VS Code, F10 goes to the next statement, F5 on; hover over a <code>const volatile</code>
parameter to see its value. It needs VS Code with the C/C++ extension of Microsoft. Change the code or the model as
usual, then run again here.</p>
<h2>Scope</h2>
<p>Click or drag moves the cursor, a drag elsewhere pans, the wheel zooms at the pointer. Drag a signal from the list
onto a lane, or the value axis of a lane onto another lane, to show them together. Expected values are the light
thick line, the baseline is dashed, logged samples are points. Shaded red: mismatch; orange: changed against the
baseline; hatched: warm-up; a yellow strip at the bottom: the input has no samples there; a purple strip: the value
is NaN or infinite. Logged samples are not part
of the CSV export, which holds one row per tick.</p>
<h2>Shortcuts</h2>
<table cellpadding="3">
<tr><td>Ctrl+O / Ctrl+N</td><td>Open a project / new project</td></tr>
<tr><td>Ctrl+L</td><td>New log scenario</td></tr>
<tr><td>F5 / Shift+F5</td><td>Run / stop</td></tr>
<tr><td>Ctrl+B / Ctrl+M</td><td>Save as baseline / choose what runs are compared with</td></tr>
<tr><td>F9</td><td>Debug here: stop in VS Code at the signal of the inspector and the cursor</td></tr>
<tr><td>F4</td><td>Next signal with a mismatch or change</td></tr>
<tr><td>Left, Right</td><td>Move the cursor one tick (with Shift: ten ticks)</td></tr>
<tr><td>F / C</td><td>Fit the whole run / the range between the cursors</td></tr>
<tr><td>Z / B</td><td>Zoom box / second cursor (Ctrl+click sets it)</td></tr>
<tr><td>Ctrl+E / Ctrl+Shift+E</td><td>Export CSV / PNG</td></tr>
<tr><td>Ctrl+,</td><td>Settings of a run</td></tr>
</table>
"""


class HelpDialog(Dialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Help')
        self.resize(760, 640)
        text = QTextBrowser()
        text.setHtml(HELP)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(text)
        layout.addWidget(buttons)
