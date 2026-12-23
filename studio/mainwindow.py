"""The main window. It runs the command line, reads the result file and shows it; it judges nothing itself."""
import json
import os
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QSettings, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (QComboBox, QDockWidget, QFileDialog, QLabel, QMainWindow, QMenu, QMessageBox,
                               QStackedWidget, QTabWidget, QToolBar, QToolButton, QVBoxLayout, QWidget)

from studio import APP_NAME
from studio.connections import Connections
from studio.icons import icon
from studio.model import CHANGE, MISMATCH, Run, number_text
from studio.panels import AssumptionsPanel, MismatchPanel, OutputPanel
from studio.runner import EngineProcess
from studio.scope import Scope
from studio.session import (InputWatch, RunSettings, debug_arguments, debug_workspace, error_summary, export_csv,
                            find_scenarios, find_vscode, home_folder, open_vscode, project_folder, project_id,
                            read_project, run_arguments)
from studio.signals import SignalList
from studio.values import ValuesPanel
from studio.verdict import VerdictBar


BASELINE_SUFFIX = '.silbase'
DEFAULT_LANES, MARKED_LANES = 4, 6
BROWSE = 'Browse for a scenario file...'
# The exit code of the command line that belongs to every verdict of a result.
EXIT_CODES = {'PASS': 0, 'UNCHANGED': 0, 'FAIL': 1, 'CHANGED': 1, 'ERROR': 1, 'NOT CHECKED': 3}


class MainWindow(QMainWindow):
    # A run ended and the window shows its outcome.
    run_finished = Signal()

    def __init__(self, home=None):
        super().__init__()
        self.home = Path(home) if home else home_folder()
        self.home.mkdir(parents=True, exist_ok=True)
        self.settings = QSettings(str(self.home / 'settings.ini'), QSettings.Format.IniFormat)
        self.project, self.data = None, {}
        self.run_data, self.watch = None, None
        self.run_settings = RunSettings()
        self.baseline_folder, self.extra_scenarios = '', []
        # Lanes, time range and cursor of the scope; they survive a rerun.
        self.view_state = {'lanes': None, 'range': None, 'cursor': 0}
        # What the shown result was made with, and why it may no longer be current.
        self.run_context, self.pending = None, None
        self.outdated = []
        self.error = None
        # What Debug here stops at: (name for the command line, description), or (None, why it cannot).
        self.debug_target = (None, 'select a signal first')

        self.engine = EngineProcess(self)
        self.engine.output.connect(self._output)
        self.engine.finished.connect(self._finished)

        self.setWindowTitle(APP_NAME)
        self.setDockNestingEnabled(True)
        self._build_actions()
        self._build_toolbar()
        self._build_views()
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(1500)
        self.watch_timer.timeout.connect(self.check_outdated)
        self.watch_timer.start()
        self.resize(1280, 800)
        self.default_layout = self.saveState()
        self._restore_window()
        self._show_idle()
        self._enable()

    # -- construction -----------------------------------------------------------------

    def _action(self, text, name, tip, shortcut, slot, checkable=False):
        action = QAction(icon(name), text, self)
        action.setToolTip(f'{tip} ({shortcut})')
        action.setShortcut(QKeySequence(shortcut))
        action.setCheckable(checkable)
        action.triggered.connect(slot)
        self.addAction(action)
        return action

    def _build_actions(self):
        self.act_open = self._action('Open', 'open', 'Open a project', 'Ctrl+O', lambda: self.ask_open())
        self.act_new = self._action('New project', 'new', 'Create a project from generated code', 'Ctrl+N',
                                    lambda: self.new_project())
        self.act_log = self._action('New log', 'log', 'Create a scenario from a CAN log', 'Ctrl+L',
                                    lambda: self.new_log_scenario())
        self.act_run = self._action('Run', 'run', 'Build if needed and run the scenario', 'F5', lambda: self.run())
        self.act_stop = self._action('Stop', 'stop', 'Stop the run', 'Shift+F5', lambda: self.engine.stop())
        self.act_debug = self._action('Debug here', 'debug', 'Stop in VS Code', 'F9', lambda: self.debug_here())
        self.act_save = self._action('Save baseline', 'save', 'Run and record the outputs as a baseline', 'Ctrl+B',
                                     lambda: self.save_baseline())
        self.act_compare = self._action('Compare', 'compare', 'Compare runs with a baseline', 'Ctrl+M',
                                        self._toggle_compare, checkable=True)
        self.act_csv = self._action('Visible signals as CSV...', 'export', 'Export the signals of the scope',
                                    'Ctrl+E', lambda: self.export_csv())
        self.act_png = self._action('Scope as PNG...', 'export', 'Export the scope as a picture', 'Ctrl+Shift+E',
                                    lambda: self.export_png())
        self.act_settings = self._action('Settings', 'settings', 'Warm-up, comparison policy and compiler arguments',
                                         'Ctrl+,', lambda: self.edit_settings())
        self.act_help = self._action('Help', 'help', 'How to read the verdict and find a fault', 'F1',
                                     lambda: self.show_help())
        self.act_next = QAction('Next mismatch or change', self)
        self.act_next.setShortcut(QKeySequence('F4'))
        self.act_next.triggered.connect(lambda: self.go_to_next())
        self.addAction(self.act_next)

    def _build_toolbar(self):
        bar = QToolBar('Toolbar')
        bar.setObjectName('toolbar')
        bar.setMovable(False)
        bar.toggleViewAction().setEnabled(False)
        bar.setIconSize(QSize(20, 20))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        bar.addAction(self.act_open)
        bar.addAction(self.act_new)
        bar.addSeparator()
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(6, 0, 6, 0)
        layout.setSpacing(1)
        layout.addWidget(QLabel('Scenario'))
        self.scenarios = QComboBox()
        self.scenarios.setMinimumContentsLength(22)
        self.scenarios.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.scenarios.activated.connect(self._scenario_activated)
        self.scenarios.currentIndexChanged.connect(lambda _: self._scenario_changed())
        layout.addWidget(self.scenarios)
        bar.addWidget(box)
        bar.addAction(self.act_log)
        bar.addSeparator()
        for action in (self.act_run, self.act_stop, self.act_debug):
            bar.addAction(action)
        bar.addSeparator()
        for action in (self.act_save, self.act_compare):
            bar.addAction(action)
        export = QToolButton()
        export.setText('Export')
        export.setIcon(icon('export'))
        export.setIconSize(QSize(20, 20))
        export.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        export.setToolTip('Export the visible signals (Ctrl+E) or the scope as a picture (Ctrl+Shift+E)')
        export.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(export)
        menu.addAction(self.act_csv)
        menu.addAction(self.act_png)
        export.setMenu(menu)
        self.export_button = export
        bar.addWidget(export)
        bar.addSeparator()
        bar.addAction(self.act_settings)
        bar.addAction(self.act_help)
        self.addToolBar(bar)

        self.addToolBarBreak()
        verdict_bar = QToolBar('Verdict')
        verdict_bar.setObjectName('verdict')
        verdict_bar.setMovable(False)
        verdict_bar.toggleViewAction().setEnabled(False)
        verdict_bar.setStyleSheet('QToolBar { padding: 0; spacing: 0; border: 0; }')
        self.verdict = VerdictBar()
        self.verdict.go_to_first.connect(self.go_to_first)
        self.verdict.show_assumptions.connect(lambda: self.tabs.setCurrentWidget(self.assumptions))
        verdict_bar.addWidget(self.verdict)
        self.addToolBar(verdict_bar)

    def _dock(self, title, name, widget, area):
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        dock.setWidget(widget)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.addDockWidget(area, dock)
        return dock

    def _build_views(self):
        self.signals = SignalList()
        self.signals.toggled.connect(self._toggle_signal)
        self.signals.selected.connect(self._select)
        self.values = ValuesPanel()
        self.values.picked.connect(self._select)
        self.values.runnable_picked.connect(self._pick_runnable)
        self.scope = Scope()
        self.scope.cursor_changed.connect(self._cursor_changed)
        self.scope.lanes_changed.connect(self._lanes_changed)
        self.scope.column_picked.connect(self._show_connections)
        self.hint = QLabel()
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hint.setWordWrap(True)
        self.hint.setMargin(30)
        self.hint.setStyleSheet('background: white; color: #454542; font-size: 11pt;')
        self.center = QStackedWidget()
        self.center.addWidget(self.hint)
        self.center.addWidget(self.scope)
        self.setCentralWidget(self.center)

        self.mismatches = MismatchPanel()
        self.mismatches.opened.connect(self.open_mark)
        self.assumptions = AssumptionsPanel()
        self.connections = Connections()
        self.connections.picked.connect(self._add_to_scope)
        self.connections.moved.connect(self._neighborhood_moved)
        self.output = OutputPanel()
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        for widget, title in ((self.mismatches, 'Mismatches'), (self.assumptions, 'Assumptions'),
                              (self.connections, 'Connections'), (self.output, 'Output')):
            self.tabs.addTab(widget, title)

        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        self.signal_dock = self._dock('Signals', 'signals', self.signals, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.value_dock = self._dock('At the cursor', 'values', self.values, Qt.DockWidgetArea.RightDockWidgetArea)
        self.bottom_dock = self._dock('Details', 'details', self.tabs, Qt.DockWidgetArea.BottomDockWidgetArea)

    def _size_docks(self):
        width, height = self.width(), self.height()
        left = max(250, min(int(width * 0.18), 330))
        right = max(400, min(int(width * 0.3), 560))
        self.resizeDocks([self.signal_dock, self.value_dock], [left, right], Qt.Orientation.Horizontal)
        self.resizeDocks([self.bottom_dock], [max(200, int(height * 0.29))], Qt.Orientation.Vertical)

    def showEvent(self, event):
        super().showEvent(event)
        if not getattr(self, '_sized', False):
            self._sized = True
            if not self.settings.contains('window/state'):
                self._size_docks()

    # -- messages ---------------------------------------------------------------------

    def message(self, text, title=APP_NAME):
        """A message that the user has to acknowledge."""
        QMessageBox.warning(self, title, text)

    def ask_folder(self, title, start):
        return QFileDialog.getExistingDirectory(self, title, start)

    def ask_file(self, title, start, filters):
        return QFileDialog.getOpenFileName(self, title, start, filters)[0]

    def ask_save(self, title, start, filters):
        return QFileDialog.getSaveFileName(self, title, start, filters)[0]

    # -- project ----------------------------------------------------------------------

    def ask_open(self):
        start = str(self.project.parent) if self.project else str(self.settings.value('recent/folder', ''))
        path = self.ask_file('Open a project', start, 'Project files (*.json);;All files (*)')
        if path:
            self.open_project(path)

    def open_project(self, path):
        if self.engine.running:
            return False
        path = Path(path).resolve()
        try:
            data = read_project(path)
        except ValueError as exc:
            self.message(str(exc))
            return False
        self._save_state()
        self.project, self.data = path, data
        self.settings.setValue('recent/folder', str(path.parent))
        self.run_data, self.watch, self.run_context, self.error, self.outdated = None, None, None, None, []
        self._load_state()
        self._clear_views()
        self.output.clear()
        self.setWindowTitle(f'{path.name} - {path.parent.name} - {APP_NAME}')
        self._show_idle()
        self._enable()
        return True

    def _key(self, name):
        return f'projects/{project_id(self.project)}/{name}'

    def _load_state(self):
        def value(name, default=''):
            return self.settings.value(self._key(name), default)

        def loaded(name, default):
            try:
                return json.loads(value(name)) if value(name) else default
            except (TypeError, ValueError):
                return default

        self.run_settings = RunSettings(value('warmup'), value('policy'), loaded('cflags', []))
        self.baseline_folder = value('baseline')
        self.act_compare.setChecked(value('compare') == 'yes' and bool(self.baseline_folder))
        self.extra_scenarios = loaded('extra_scenarios', [])
        self.view_state = {'lanes': loaded('lanes', None), 'range': loaded('range', None),
                           'cursor': loaded('cursor', 0)}
        self.scope.set_physical(value('units') != 'raw')
        layout = self.settings.value(self._key('layout'))
        if isinstance(layout, QByteArray):
            self.restoreState(layout)
        self._compare_tip()
        self.fill_scenarios(value('scenario'))

    def _save_state(self):
        if self.project is None:
            return
        self._keep_view()
        values = {'warmup': self.run_settings.warmup_ms, 'policy': self.run_settings.policy,
                  'cflags': json.dumps(self.run_settings.cflags), 'baseline': self.baseline_folder,
                  'compare': 'yes' if self.act_compare.isChecked() else 'no',
                  'extra_scenarios': json.dumps(self.extra_scenarios), 'lanes': json.dumps(self.view_state['lanes']),
                  'range': json.dumps(self.view_state['range']), 'cursor': json.dumps(self.view_state['cursor']),
                  'units': 'physical' if self.scope.physical else 'raw',
                  'scenario': str(self.scenario() or '')}
        for name, value in values.items():
            self.settings.setValue(self._key(name), value)
        # Where the docks are; before the window was shown there is nothing to keep.
        if self.isVisible():
            self.settings.setValue(self._key('layout'), self.saveState())
        self.settings.sync()

    def _restore_window(self):
        geometry = self.settings.value('window/geometry')
        state = self.settings.value('window/state')
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
        if isinstance(state, QByteArray):
            self.restoreState(state)

    def closeEvent(self, event):
        if self.engine.running:
            self.engine.stop()
            self.engine.process and self.engine.process.waitForFinished(10000)
        if self.isVisible():
            self.settings.setValue('window/geometry', self.saveGeometry())
            self.settings.setValue('window/state', self.saveState())
            self._save_state()
        self.settings.sync()
        super().closeEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.check_outdated()

    # -- scenarios --------------------------------------------------------------------

    def fill_scenarios(self, chosen=''):
        self.scenarios.blockSignals(True)
        self.scenarios.clear()
        if self.project is not None:
            paths = find_scenarios(self.project, self.data, self.extra_scenarios)
            names = [path.name for path in paths]
            for path in paths:
                label = path.name if names.count(path.name) == 1 else f'{path.name} ({path.parent.name})'
                self.scenarios.addItem(label, str(path))
                self.scenarios.setItemData(self.scenarios.count() - 1, str(path), Qt.ItemDataRole.ToolTipRole)
            self.scenarios.addItem(BROWSE, None)
            index = self.scenarios.findData(str(chosen)) if chosen else -1
            self.scenarios.setCurrentIndex(index if index >= 0 else 0 if paths else -1)
        self._last_scenario = self.scenarios.currentIndex()
        self.scenarios.blockSignals(False)

    def scenario(self):
        data = self.scenarios.currentData()
        return Path(data) if data else None

    def add_scenario(self, path):
        """Offer a scenario file in the list and select it."""
        path = str(Path(path).resolve())
        if path not in self.extra_scenarios:
            self.extra_scenarios.append(path)
        self.fill_scenarios(path)
        self._scenario_changed()

    def _scenario_activated(self, index):
        if self.scenarios.itemData(index) is None:
            self.scenarios.setCurrentIndex(self._last_scenario)
            path = self.ask_file('Choose a scenario', str(self.project.parent),
                                 'Scenarios (*.csv *.json);;All files (*)')
            if path:
                self.add_scenario(path)

    def _scenario_changed(self):
        if self.scenarios.currentData() is None:
            return
        self._last_scenario = self.scenarios.currentIndex()
        if self.run_data is None and self.error is None and not self.engine.running:
            self._show_idle()
        else:
            self.check_outdated()
        self._enable()

    # -- running ----------------------------------------------------------------------

    def _enable(self):
        running, project = self.engine.running, self.project is not None
        for action in (self.act_open, self.act_new):
            action.setEnabled(not running)
        for action in (self.act_log, self.act_settings, self.act_compare):
            action.setEnabled(project and not running)
        ready = project and not running and self.scenario() is not None
        self.act_run.setEnabled(ready)
        self.act_save.setEnabled(ready)
        self.act_stop.setEnabled(running)
        self.scenarios.setEnabled(project and not running)
        shown = self.run_data is not None and bool(self.scope.shown_columns())
        self.act_csv.setEnabled(shown)
        self.act_png.setEnabled(shown)
        self.export_button.setEnabled(shown)
        self.act_next.setEnabled(self.run_data is not None)
        name, text = self.debug_target
        self.act_debug.setEnabled(self.run_data is not None and not running and name is not None)
        self.act_debug.setToolTip(f'Stop in VS Code where {text}, at the cursor or the last time before it (F9)'
                                  if name else f'Debug here (F9): {text}')

    def run(self, save_baseline=None):
        if self.engine.running or self.project is None or self.scenario() is None:
            return False
        self._save_state()
        scenario = self.scenario()
        folder = project_folder(self.project)
        # Two windows may show the same project.
        result = folder / f'result-{os.getpid()}.silrun'
        try:
            folder.mkdir(parents=True, exist_ok=True)
            # The file is our own; without removing it, the result of an earlier run could be taken for this one.
            result.unlink(missing_ok=True)
        except OSError as exc:
            self.message(f'Cannot prepare the run in {folder}: {exc}')
            return False
        baseline = self.baseline_folder if self.act_compare.isChecked() else None
        arguments = run_arguments(self.project, scenario, result, self.run_settings, baseline=baseline,
                                  save_baseline=save_baseline)
        self.output.clear()
        self.output.append_output('> sil.py ' + ' '.join(f'"{a}"' if ' ' in str(a) else str(a) for a in arguments)
                                  + '\n')
        self.pending = {'scenario': scenario, 'result': result, 'settings': self._settings_key()}
        self.verdict.show_state('RUNNING', scenario.name, 'Building if needed and replaying...')
        self.engine.start(arguments)
        self._enable()
        return True

    # -- debugging --------------------------------------------------------------------

    def _set_debug_target(self, key):
        """Debug here stops where a component writes the selected value."""
        column = self.run_data.by_key.get(key) if self.run_data else None
        if column is None or column.kind not in ('signal', 'irv', 'call'):
            self.debug_target = (None, 'select a signal, an inter-runnable variable, a call or a runnable')
        elif column.writer is None:
            self.debug_target = (None, f'{column.signal} is an input that the scenario sets; select a runnable that '
                                       'reads it')
        else:
            verb = 'calls' if column.kind == 'call' else 'writes'
            self.debug_target = (f'{column.kind}:{column.signal}', f'{column.writer} {verb} {column.signal}')
        self._enable()

    def _neighborhood_moved(self, kind, name):
        """Debug here follows the connections, so that it never stops at something else than the shown signal."""
        keys = [column.key for column in self.run_data.columns if kind == 'signal' == column.kind
                and column.signal == name]
        self._set_debug_target(keys[0] if keys else None)

    def _pick_runnable(self, instance, name):
        self.debug_target = (f'runnable:{instance}.{name}', f'{instance} runs {name}')
        self._enable()

    def debug_here(self):
        """Build the debug program for the selected value and the cursor, then open VS Code."""
        name, _ = self.debug_target
        if self.engine.running or self.run_data is None or name is None:
            return False
        self.check_outdated()
        if self.outdated:
            self.message('The shown result is outdated, so its ticks may not fit the code that would be debugged. '
                         'Press F5 to run again first.')
            return False
        scenario = self.run_context['scenario']
        arguments = debug_arguments(self.project, scenario, self.run_settings, name,
                                    self.run_data.time_ms(self.scope.cursor))
        self.output.append_output('\n> sil.py ' + ' '.join(f'"{a}"' if ' ' in str(a) else str(a) for a in arguments)
                                  + '\n')
        self.pending = {'debug': name, 'scenario': scenario}
        self.verdict.show_state('RUNNING', scenario.name, 'Preparing the debug session...')
        self.engine.start(arguments)
        self._enable()
        return True

    def _debug_prepared(self, code, stopped):
        self._show_verdict()
        self.tabs.setCurrentWidget(self.output)
        if stopped:
            self.output.append_output('\nThe debug session was not prepared: stopped.\n')
            return
        workspace = debug_workspace(self.project)
        if code or not workspace.is_file():
            headline, _ = error_summary(self.engine.output_text())
            self.message(f'Cannot prepare the debug session.\n\n{headline}')
            return
        program = find_vscode()
        try:
            if program is None:
                raise OSError('VS Code was not found. Install it with the C/C++ extension of Microsoft')
            open_vscode(program, workspace)
        except OSError as exc:
            self.message(f'{exc}. The debug session is ready in {workspace}')

    def _settings_key(self):
        return (self.run_settings.warmup_ms, self.run_settings.policy, tuple(self.run_settings.cflags))

    def _output(self, text):
        self.output.append_output(text)

    def _finished(self, code, stopped):
        pending, self.pending = self.pending, None
        if 'debug' in pending:
            self._debug_prepared(code, stopped)
        elif stopped:
            self.output.append_output('\nThe run was stopped.\n')
            if self.run_data is None:
                self._show_idle()
                self.verdict.show_state('STOPPED', pending['scenario'].name, 'The run was stopped before it ended.')
            else:
                self.outdated = ['the last run was stopped']
                self._show_verdict()
        else:
            run, problem = None, None
            if pending['result'].is_file():
                try:
                    run = Run.load(pending['result'])
                except ValueError as exc:
                    problem = str(exc)
                try:
                    # All of it is in memory now.
                    pending['result'].unlink()
                except OSError:
                    pass
            if run is not None and run.metadata['scenario']['name'] != pending['scenario'].name:
                problem = f'The result belongs to the scenario {run.metadata["scenario"]["name"]}; run again.'
                run = None
            if run is not None and EXIT_CODES[run.verdict] != code:
                problem = f'The engine ended with code {code} although the result says {run.verdict}; see Output.'
                run = None
            if run is None:
                self._show_error(pending['scenario'], problem)
            else:
                self.show_run(run, pending)
        self._enable()
        self.run_finished.emit()

    def _show_error(self, scenario, problem=None):
        headline, lines = error_summary(self.output.toPlainText())
        headline = problem or headline
        self.run_data, self.watch, self.run_context, self.outdated = None, None, None, []
        self.error = headline
        self._clear_views()
        self.hint.setText(f'The run of {scenario.name} did not produce a result.\n\n{headline}\n\n'
                          'The Output tab below holds everything that the engine and the compiler printed.')
        self.center.setCurrentWidget(self.hint)
        self.verdict.show_state('ERROR', scenario.name, headline)
        self.tabs.setCurrentWidget(self.output)
        if lines:
            self.output.show_line(lines[0].split(' [')[0])

    def _clear_views(self):
        self.scope.blockSignals(True)
        self.scope.clear()
        self.scope.blockSignals(False)
        self.signals.set_run(None)
        self.values.clear()
        self.mismatches.set_run(None)
        self.assumptions.set_run(None)
        self.connections.set_run(None)

    def _show_idle(self):
        if self.project is None:
            self.verdict.show_state('NO PROJECT', '', 'Open a project to start.')
            self.hint.setText('Open a project with Ctrl+O,\nor create one from generated code with New project '
                              '(Ctrl+N).\n\nA project is the JSON file that names the ARXML, the code folders '
                              'and the schedule.')
        elif self.scenario() is None:
            self.verdict.show_state('NOT RUN', '', 'The project has no scenario yet.')
            self.hint.setText(f'{self.project.name} is open, but it has no scenario.\n\nChoose a CSV or JSON file '
                              'with "Browse" in the scenario list,\nor make one from a CAN log with New log (Ctrl+L).')
        else:
            name = self.scenario().name
            self.verdict.show_state('NOT RUN', name, 'Press Run (F5) to build and replay the scenario.')
            self.hint.setText(f'{self.project.name} is open.\n\nPress Run (F5) to build and replay {name}.\n'
                              'The first build takes a while.')
        self.center.setCurrentWidget(self.hint)

    # -- showing a result --------------------------------------------------------------

    def default_lanes(self, run):
        chosen = list(dict.fromkeys([*run.marked_columns(MISMATCH), *run.marked_columns(CHANGE)]))[:MARKED_LANES]
        if chosen:
            # The other judged signals give the marked ones their context.
            chosen = list(dict.fromkeys([*chosen, *run.judged_columns()]))[:MARKED_LANES]
        else:
            signals = [column for column in run.columns if column.kind == 'signal']
            written = [column for column in signals if column.role == 'output']
            # What the scenario judges, what was logged, what leaves the composition, and otherwise any output.
            for candidates in (run.judged_columns(), [column for column in written if run.logged(column)],
                               [column for column in written if not column.readers], written, signals):
                if candidates:
                    chosen = candidates[:MARKED_LANES if candidates is not signals else DEFAULT_LANES]
                    break
        return [[column.key] for column in chosen]

    def _keep_view(self):
        if self.run_data is not None:
            self.view_state = {'lanes': self.scope.lane_keys(), 'range': list(self.scope.x_range),
                               'cursor': self.scope.cursor}

    def show_run(self, run, context):
        """Show a result; context tells what it was made with."""
        self._keep_view()
        self.run_data, self.error = run, None
        self.run_context = context
        self.watch = InputWatch(self.project, run.metadata['inputs'])
        lanes = self.view_state['lanes']
        known = lanes and any(key in run.by_key for lane in lanes for key in lane)
        x_range = self.view_state['range']
        if x_range and x_range[1] >= run.duration_ms - run.tick_ms and x_range[0] <= 0:
            x_range = None
        self.center.setCurrentWidget(self.scope)
        self.signals.set_run(run)
        self.mismatches.set_run(run)
        self.assumptions.set_run(run)
        self.connections.set_run(run)
        self.scope.set_run(run, lanes if known or lanes == [] else self.default_lanes(run), x_range,
                           self.view_state['cursor'])
        self._cursor_changed()
        first = run.first(MISMATCH) or run.first(CHANGE)
        if first:
            self._select(first[1].key)
            self.tabs.setCurrentWidget(self.mismatches)
        else:
            shown = self.scope.shown_columns()
            if shown:
                self._select(shown[0].key)
        self.outdated = []
        self.check_outdated()
        self._show_verdict()

    def sentence(self, run):
        """One sentence that explains the verdict."""
        verdict = run.verdict
        baseline = run.baseline_info or {}
        result = baseline.get('result', {})
        if verdict == 'FAIL':
            first = run.first(MISMATCH)
            if first is None:
                return 'The run failed; see Output.'
            tick, column = first
            sample = run.sample(column, tick)
            actual = 'has no value' if sample.physical is None else f'is {sample.text or number_text(sample.physical)}'
            wanted = '' if sample.expected is None else \
                f', expected {column.enum.get(int(sample.expected), number_text(sample.expected))}'
            writer = f'; written by {column.writer}' if column.writer else ''
            return f'At {run.time_ms(tick)} ms {column.label} {actual}{wanted}{writer}.'
        if verdict == 'CHANGED':
            first = run.first(CHANGE)
            if first is None:
                return f'Signals were added, removed or retyped compared with {baseline.get("name")}.'
            tick, column = first
            sample = run.sample(column, tick)
            now = 'no value' if sample.physical is None else number_text(sample.physical)
            before = 'no value' if sample.baseline is None else number_text(sample.baseline)
            return f'At {run.time_ms(tick)} ms {column.label} is {now}, in the baseline {before}.'
        if verdict == 'ERROR':
            if result.get('reason'):
                return f'Cannot compare with the baseline: {result["reason"]}.'
            return next((line for line in run.messages if line.startswith('ERROR')), 'See Output.')
        if verdict == 'UNCHANGED':
            return (f'Same outputs as the baseline {baseline.get("name")}. '
                    'That does not prove that they are correct.')
        if verdict == 'PASS':
            count = len(run.metadata['expected'])
            text = f'All {count} expected signals match on every judged tick'
            if run.warmup_ms:
                text += f'; ticks before {run.warmup_ms} ms are not judged'
            if baseline.get('verdict') == 'UNCHANGED':
                text += '; same outputs as the baseline'
            return text + '.'
        if run.warmup_ms >= run.duration_ms:
            return 'Nothing was compared: the warm-up covers the whole run.'
        return 'Nothing was compared: the scenario has no expected values and no baseline was used.'

    def _show_verdict(self):
        run = self.run_data
        go = None
        if run.first(MISMATCH):
            go = 'Go to first mismatch'
        elif run.first(CHANGE):
            go = 'Go to first change'
        name = self.run_context['scenario'].name
        if self.outdated:
            self.verdict.show_state('OUTDATED', name, f'This {run.verdict} result is of an earlier state: '
                                    f'{"; ".join(self.outdated)}. Press F5 to run again.', go, len(run.assumptions))
        else:
            self.verdict.show_state(run.verdict, name, self.sentence(run), go, len(run.assumptions))

    def check_outdated(self):
        """Mark the result as outdated after its project, sources, scenario or settings changed."""
        if self.run_data is None or self.engine.running:
            return
        reasons = [reason for reason in self.outdated if reason == 'the last run was stopped']
        changed = self.watch.changed()
        if changed:
            names = ', '.join(path.name for path in changed[:3]) + (' and more' if len(changed) > 3 else '')
            reasons.append(f'{names} changed since the run')
        if self.scenario() is not None and self.scenario() != self.run_context['scenario']:
            reasons.append(f'the scenario {self.scenario().name} is selected now')
        if self._settings_key() != self.run_context['settings']:
            reasons.append('the run settings changed')
        if reasons != self.outdated:
            self.outdated = reasons
            self._show_verdict()

    # -- navigation -------------------------------------------------------------------

    def _cursor_changed(self):
        if self.scope.run_data is None:
            return
        self.values.update_values(self.scope)
        self.connections.refresh(self.scope.cursor, self.scope.physical)

    def _lanes_changed(self):
        keys = [column.key for column in self.scope.shown_columns()]
        self.signals.set_checked(keys)
        self._cursor_changed()
        self._enable()

    def _toggle_signal(self, key, checked):
        if checked:
            self.scope.add_column(key)
        else:
            self.scope.remove_column(key)

    def _add_to_scope(self, key):
        self.scope.add_column(key)
        self._set_debug_target(key)

    def _select(self, key):
        self.connections.show_column(key)
        self._set_debug_target(key)

    def _show_connections(self, key):
        self._select(key)
        self.tabs.setCurrentWidget(self.connections)

    def open_mark(self, key, kind, tick):
        """Go to a mismatch or change: the signal in the scope, the cursor on its tick, its writer in view."""
        if self.run_data is None:
            return
        self.scope.add_column(key, at_top=True)
        self.scope.set_cursor(tick)
        self.scope.center_on(tick)
        lane = self.scope.lane_of(key)
        if lane is not None:
            self.scope.scroll.ensureVisible(0, int(self.scope.lanes[lane].plot.sceneBoundingRect().center().y()))
        self._show_connections(key)

    def go_to_first(self):
        if self.run_data is None:
            return
        for kind in (MISMATCH, CHANGE):
            first = self.run_data.first(kind)
            if first:
                self.open_mark(first[1].key, kind, first[0])
                return

    def go_to_next(self):
        if self.run_data is None:
            return
        found = [(hit, kind) for kind in (MISMATCH, CHANGE)
                 for hit in [self.run_data.next(kind, self.scope.cursor)] if hit]
        if found:
            (tick, column), kind = min(found, key=lambda item: item[0][0])
            self.open_mark(column.key, kind, tick)

    # -- baselines --------------------------------------------------------------------

    def _compare_tip(self):
        where = f'\nBaseline folder: {self.baseline_folder}' if self.act_compare.isChecked() else ''
        self.act_compare.setToolTip(f'Compare runs with a baseline (Ctrl+M){where}')

    def _toggle_compare(self, checked):
        if checked:
            folder = self.ask_folder('Folder with the baseline to compare with',
                                     self.baseline_folder or str(self.project.parent))
            if folder:
                self.baseline_folder = folder
                self.act_compare.setChecked(True)
                self._compare_tip()
                self.run()
            else:
                self.act_compare.setChecked(False)
        self._compare_tip()
        self._save_state()

    def save_baseline(self):
        if self.project is None or self.scenario() is None:
            return False
        folder = self.ask_folder('Folder for the new baseline', self.baseline_folder or str(self.project.parent))
        if not folder:
            return False
        target = Path(folder) / f'{self.scenario().stem}{BASELINE_SUFFIX}'
        if target.exists():
            self.message(f'{target.name} already exists in that folder. A baseline is never replaced; choose an empty '
                         'folder for a new one.')
            return False
        self.baseline_folder = folder
        # Saving compares with nothing; the folder is offered for the next comparison.
        self.act_compare.setChecked(False)
        self._compare_tip()
        return self.run(save_baseline=folder)

    # -- export -----------------------------------------------------------------------

    def export_csv(self):
        if not self.scope.shown_columns():
            return
        path = self.ask_save('Export the visible signals', str(self.project.parent / 'signals.csv'),
                             'CSV files (*.csv)')
        if path:
            try:
                export_csv(self.run_data, self.scope.shown_columns(), path, self.scope.physical)
            except OSError as exc:
                self.message(f'Cannot write {path}: {exc}')

    def export_png(self):
        if not self.scope.shown_columns():
            return
        path = self.ask_save('Export the scope', str(self.project.parent / 'scope.png'), 'PNG pictures (*.png)')
        if path and not self.scope.grab_image().save(path, 'PNG'):
            self.message(f'Cannot write {path}')

    # -- dialogs ----------------------------------------------------------------------

    def new_project(self):
        from studio.dialogs import NewProjectDialog

        dialog = NewProjectDialog(self)
        dialog.exec()
        # The project is written before its schedule is shown, so closing the dialog there keeps it.
        if dialog.created:
            self.open_project(dialog.created)

    def new_log_scenario(self):
        from studio.dialogs import LogScenarioDialog

        if self.project is None:
            return
        dialog = LogScenarioDialog(self.project, self)
        if dialog.exec() and dialog.created:
            self.add_scenario(dialog.created)

    def edit_settings(self):
        from studio.dialogs import RunSettingsDialog

        if self.project is None:
            return
        dialog = RunSettingsDialog(self.run_settings, self)
        if dialog.exec():
            self.run_settings = dialog.settings()
            self._save_state()
            self.check_outdated()

    def show_help(self):
        from studio.dialogs import HelpDialog

        self.help_dialog = HelpDialog(self)
        self.help_dialog.show()
