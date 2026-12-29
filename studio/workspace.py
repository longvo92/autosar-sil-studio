"""The parts of the main window that help to repeat and share an analysis: layout presets, the signal watch and the
actions of a signal, the strip of a difference, problems and recorded results, sessions and vector pictures.

A mixin of MainWindow. Nothing here runs or judges: it shows what results hold.
"""
import base64
import binascii
import json
from pathlib import Path

from PySide6.QtCore import QByteArray, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QApplication, QComboBox, QMenu

from studio import APP_NAME, theme
from studio.model import MISMATCH, Run
from studio.recorded import History, load_session, save_session, settings_value
from studio.scope import CONNECTIONS, EXECUTION, OVERVIEW, SCOPE, TRACE, light_foreground
from studio.session import (is_test_case, lane_ranges, lanes, legacy, project_folder, project_title, readiness,
                            replace_file, settings_summary, takes_warmup, texts, tick_number, time_range)
from studio.values import converted, enum_text
from studio.verdict import COMPARED


PRESETS = ('Default', 'Analysis', 'Debug', 'Test')
PRESET_VIEWS = {'Default': CONNECTIONS, 'Analysis': SCOPE, 'Debug': EXECUTION}
RESET = 'Reset layout'
# The panels of the bottom area that also belong to a project without a shown result.
PROJECT_DETAILS = ('problems', 'build', 'history')
PASSED, FAILED = ('PASS', 'UNCHANGED'), ('FAIL', 'CHANGED', 'ERROR')


def optional(check):
    return lambda value: value is None or check(value)


def text(value):
    return isinstance(value, str)


def flag(value):
    return isinstance(value, bool)


# What a saved session holds, and what each part has to be.
SESSION_PARTS = {
    'theme': lambda value: value in theme.CHOICES,
    'view': lambda value: value in (SCOPE, TRACE, CONNECTIONS, OVERVIEW, EXECUTION),
    'hidden': texts, 'docks': text, 'scenario': text, 'suite': text, 'watch': texts, 'watch_collapsed': flag,
    'comparing': flag, 'plot_only': flag, 'baseline': text, 'physical': flag, 'lanes': lanes, 'ranges': lane_ranges,
    'range': time_range, 'cursor': tick_number, 'preview': optional(text), 'second': optional(tick_number),
    'selection': optional(lambda value: isinstance(value, list) and len(value) == 2
                          and value[0] in ('column', 'component') and (value[1] is None or text(value[1]))),
    'split': lambda value: isinstance(value, list) and len(value) == 2
    and all(type(size) is int and 0 <= size < 100000 for size in value),
    'run': optional(lambda value: isinstance(value, dict) and text(value.get('scenario'))
                    and isinstance(value.get('baseline'), (str, type(None))) and 'settings' in value),
}


def check_session(state):
    wrong = [name for name, valid in SESSION_PARTS.items() if name not in state or not valid(state[name])]
    if wrong:
        raise ValueError(f'it is damaged ({", ".join(wrong)})')


def write_svg(path, views, title, description):
    """The visible parts of graphics views, one below the other, as vectors."""
    from PySide6.QtSvg import QSvgGenerator

    sizes = [view.viewport().size() for view in views]
    size = QSize(max(part.width() for part in sizes), sum(part.height() for part in sizes))
    generator = QSvgGenerator()
    generator.setFileName(str(path))
    generator.setSize(size)
    generator.setViewBox(QRect(0, 0, size.width(), size.height()))
    generator.setTitle(title)
    generator.setDescription(description)
    painter = QPainter()
    if not painter.begin(generator):
        raise OSError('the picture could not be written')
    painter.fillRect(0, 0, size.width(), size.height(), theme.qcolor('base'))
    top = 0
    for view, part in zip(views, sizes):
        view.render(painter, QRectF(0, top, part.width(), part.height()), view.viewport().rect())
        top += part.height()
    painter.end()


class Workspace:
    # -- construction -----------------------------------------------------------------

    def _build_workspace_actions(self):
        self.act_config = self._action('Run configuration...', 'settings', 'See what the next run builds and judges',
                                       None, lambda: self.show_run_configuration())
        self.act_info = self._action('Project information...', 'open', 'What the project is and where it lies', None,
                                     lambda: self.show_project_information())
        self.act_save_session = self._action('Save session', 'save', 'Keep the layout, the view and the shown result',
                                             None, lambda: self.save_session())
        self.act_restore_session = self._action('Restore session', 'open', 'Bring back the saved session of this '
                                                'project', None, lambda: self.restore_session())
        self.act_svg_scope = self._action('Export Scope as SVG...', 'export', 'Export the visible curves as a vector '
                                          'picture', None, lambda: self.export_svg(SCOPE))
        self.act_svg_system = self._action('Export System as SVG...', 'export', 'Export the visible system as a vector '
                                           'picture', None, lambda: self.export_svg(CONNECTIONS))
        self.act_problems = self._action('Problems', 'mismatch', 'Errors of the build and the simulation, and test '
                                         'failures', None, lambda: self.toggle_details('problems'))
        self.act_build_log = self._action('Build log', 'log', 'What was printed before the replay', None,
                                          lambda: self.toggle_details('build'))
        self.act_history = self._action('Run history', 'outdated', 'The recorded results of this project', None,
                                        lambda: self.toggle_details('history'))

    def _build_preset_box(self):
        box = self.preset_box = QComboBox()
        box.addItems(PRESETS)
        box.insertSeparator(len(PRESETS))
        box.addItem(RESET)
        box.setPlaceholderText('Layout')
        box.setCurrentIndex(-1)
        box.setAccessibleName('Workspace layout')
        box.setToolTip('Layout: Default (system and curves), Analysis (curves), Debug (system and execution trace), '
                       'Test (test case and recorded result)')
        box.activated.connect(lambda index: self.apply_preset(box.itemText(index)))
        return box

    # -- layout presets ---------------------------------------------------------------

    def apply_preset(self, name):
        if name == RESET:
            self.reset_layout()
            name = 'Default'
        if name == 'Test':
            self._open_test_layout()
        elif not self.editing or self._close_editor():
            if self._result_shown:
                view = PRESET_VIEWS[name]
                self.scope.show_view(view)
                self._keep_view_choice(view)
        self._show_preset()

    def _open_test_layout(self):
        if self.editing or self.project is None or self.engine.running or legacy(self.data):
            return
        scenario = self.scenario()
        if scenario is not None and is_test_case(scenario):
            self.edit_test_case()
        else:
            self.new_test_case()

    def _show_preset(self):
        """The box names the layout that is on the screen."""
        if self.editing:
            name = 'Test'
        elif self._result_shown:
            name = next((name for name, view in PRESET_VIEWS.items() if view == self.scope.shown_view), None)
        else:
            name = None
        self.preset_box.setCurrentIndex(PRESETS.index(name) if name else -1)

    def _offer_workspace(self):
        """What of the workspace can be used now."""
        running, project = self.engine.running, self.project is not None
        busy = 'a run is active; stop it with Shift+F5' if running else None
        closed = None if project else 'open a project first'
        no_result = None if self.run_data is not None else 'run a scenario first'
        self.preset_action.setVisible(project)
        unsupported = 'a legacy manifest runs on the command line only' if project and legacy(self.data) else None
        for index, name in enumerate(PRESETS):
            reason = closed or busy or unsupported if name == 'Test' else \
                None if self._result_shown else 'run a scenario first'
            item = self.preset_box.model().item(index)
            item.setEnabled(reason is None)
            item.setToolTip('' if reason is None else f'Not available: {reason}.')
        self._available(self.act_config, closed or busy)
        self._available(self.act_info, closed)
        self._available(self.act_save_session, closed or busy)
        saved = project and (self._session_folder() / 'session.json').is_file()
        self._available(self.act_restore_session, closed or busy or (None if saved else 'no session was saved yet'))
        for action in (self.act_problems, self.act_build_log, self.act_history):
            self._available(action, closed)
        self._offer_exports(no_result)

    def _offer_exports(self, no_result=None):
        no_result = no_result or (None if self.run_data is not None else 'run a scenario first')
        view = self.scope.shown_view
        curves = view in (SCOPE, CONNECTIONS) and self.scope.shown_columns()
        self._available(self.act_svg_scope, no_result or (None if curves else 'no curve is on the screen'))
        self._available(self.act_svg_system, no_result or (
            None if view in (CONNECTIONS, EXECUTION) else 'the system is not on the screen'))

    def _view_shown(self, _name):
        self._show_preset()
        self._offer_exports()

    # -- a signal ---------------------------------------------------------------------

    def signal_menu(self, key):
        """What can be done with a signal, wherever it was clicked."""
        run = self.run_data
        column = run.by_key.get(key) if run is not None else None
        menu = QMenu(self)
        if column is not None:
            pinned = self.scope.lane_of(key) is not None and key != self.scope.preview
            menu.addAction('Remove from Scope' if pinned else 'Add to Scope',
                           lambda: self._toggle_signal(key, not pinned))
        if key in self.watch_list.pins:
            menu.addAction('Remove from Watch', lambda: self.watch_list.remove(key))
        else:
            menu.addAction('Add to Watch', lambda: self.add_to_watch(key))
        if column is None:
            return menu
        menu.addAction('Show in System', lambda: self.show_in_system(key))
        menu.addAction('Trace source', lambda: self.trace_source(key))
        consumers = menu.addMenu('Show consumers')
        readers = list(dict.fromkeys(column.readers))
        for reader in readers:
            # triggered passes its checked state first.
            consumers.addAction(reader).triggered.connect(lambda _=False, reader=reader: self.show_consumer(reader))
        if not readers:
            consumers.addAction('No component reads it').setEnabled(False)
        menu.addSeparator()
        tick, physical = self.scope.cursor, self.scope.physical
        sample = run.sample(column, tick)
        value = converted(column, sample.logged, physical) if column.kind == 'logged' else \
            sample.physical if physical else sample.raw
        path = f'{column.writer}.{column.signal or column.name}' if column.writer else column.name
        for label, copied in (('Copy name', column.name), ('Copy value', enum_text(column, value) or '\u2014'),
                              ('Copy path', path)):
            menu.addAction(label).triggered.connect(
                lambda _=False, copied=copied: QApplication.clipboard().setText(copied))
        return menu

    def show_signal_menu(self, key, position):
        menu = self.signal_menu(key)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.popup(position)

    def add_to_watch(self, key):
        self.show_panel('watch')
        self.watch_list.add(key)

    def show_in_system(self, key):
        self.select(key)
        self.scope.show_view(CONNECTIONS)
        self.connections.show_column(key)

    def trace_source(self, key):
        """The way of the difference to a signal; without one, the execution trace beside the system."""
        run = self.scope.run_data if self.run_data is not None else None
        column = run.by_key.get(key) if run is not None else None
        if column is None:
            return
        self.select(key)
        self.scope.show_view(TRACE if run.marks(column) else EXECUTION)

    def show_consumer(self, instance):
        self.scope.show_view(CONNECTIONS)
        self.inspector.show_component(instance)
        self.connections.show_component(instance)

    def _watch_changed(self):
        self.scope.watched = list(self.watch_list.pins)
        self.scope.show_execution()
        if self.project is not None:
            self.settings.setValue(self._key('watch'), json.dumps(self.watch_list.pins))
            self.settings.setValue(self._key('watch_collapsed'), 'yes' if self.watch_list.collapsed else 'no')
            self.settings.sync()

    def _toggle_watch_window(self):
        floating = not self.watch_dock.isFloating()
        self.watch_dock.setFloating(floating)
        if floating:
            self.watch_dock.resize(max(self.watch_dock.width(), 420), max(self.watch_dock.height(), 260))
            self.watch_dock.show()
            self._keep_docks_on_screen()

    def _keep_docks_on_screen(self):
        """A panel that was left on a screen that is not there any more comes back to the first one."""
        for dock in (self.suite_dock, self.signal_dock, self.inspector_dock, self.watch_dock):
            if not dock.isFloating():
                continue
            frame = dock.frameGeometry()
            shared = [screen.availableGeometry().intersected(frame) for screen in QApplication.screens()]
            if not any(part.width() >= 80 and part.height() >= 40 for part in shared):
                area = QApplication.primaryScreen().availableGeometry()
                dock.resize(min(dock.width(), area.width()), min(dock.height(), area.height()))
                dock.move(area.topLeft())

    def _screen_removed(self, _screen):
        QTimer.singleShot(0, self, self._keep_on_screen)
        QTimer.singleShot(0, self, self._keep_docks_on_screen)

    # -- the difference -----------------------------------------------------------------

    def _show_strip(self):
        run = self.scope.run_data if self._result_shown and self.run_data is not None else None
        column = None
        # The views hold the result itself or a copy of it, which shares its values.
        if run is not None and self._differences and run.entries is self.run_data.entries:
            column = self.inspector.column
            if column is None or not run.marks(column):
                column = self._differences[self._position][1]
        self.strip.show_column(run, column, self.scope.cursor, self.scope.physical)
        self._trim_verdict()

    def _trim_verdict(self):
        """The strip says where and by how much a result differs; the bar above does not say it a second time. What
        only the sentence tells, such as when a result was recorded, stays."""
        context = self.run_context or {}
        doubled = (not self.strip.isHidden() and self.verdict.state in ('FAIL', 'CHANGED')
                   and not context.get('recorded') and not context.get('saved'))
        self.verdict.sentence.setVisible(not doubled)
        self.verdict.word.setToolTip(self.verdict.sentence.full if doubled else '')

    def visit_difference(self, key, tick):
        """A differing sample in the curves and in the inspector, without changing the zoom more than needed."""
        if self.scope.shown_view == OVERVIEW:
            self.scope.show_view(self.view_choice())
        self.scope.show_preview(key)
        self.select(key)
        self.scope.set_cursor(tick, follow=True)
        self._reveal(key)

    # -- problems, the next run and totals ----------------------------------------------

    def _show_problems(self):
        errors, failures = list(self._errors), []
        run = self.run_data
        shown = self.run_context['scenario'] if run is not None else self._failed_scenario
        if run is not None:
            if run.verdict == 'ERROR':
                lines = [line for line in run.messages if line.startswith('ERROR')] or [self.sentence(run)]
                errors += [(line, lambda line=line: self.show_log(line)) for line in lines]
            for tick, column, kind in self._differences:
                what = 'its expected value' if kind == MISMATCH else 'the baseline'
                failures.append((f'{column.label} differs from {what} at {run.time_ms(tick)} ms',
                                 lambda key=column.key, tick=tick: self.visit_difference(key, tick)))
        for test in [*self.suite.tests.values(), *self.suite.files.values()]:
            # Plot only, a failed comparison is not told; an error is.
            if test.path == shown or test.outdated or self.suite.panel.word(test.verdict) not in FAILED:
                continue
            open_test = lambda name=test.name: self.suite.show(name)  # noqa: E731
            if test.verdict == 'ERROR':
                headline = (test.failure or {}).get('headline') or 'ERROR'
                errors.append((f'{test.path.name}: {headline}', open_test))
            else:
                failures.append((f'{test.path.name}: {test.verdict}', open_test))
        files = [(text, lambda: self.open_details('history'))
                 for text in (self._record_problem, *self._history_problems) if text]
        note = 'Test failures are hidden: plot-only display mode.' if self.plot_only else ''
        self.problems.set_problems(errors, failures, files, note)
        label = f'Problems ({self.problems.count})'
        self.status.buttons['problems'].setText(label)

    def _show_workspace_status(self):
        entries = list((self.suite.tests or self.suite.files).values())
        ran = [test for test in entries if test.result or test.attempt]
        current = [test for test in ran if test.attempt or not test.outdated]
        verdicts = [self.suite.panel.word(test.verdict) for test in current]
        self.status.show_totals((sum(verdict in PASSED for verdict in verdicts),
                                 sum(verdict in FAILED for verdict in verdicts),
                                 verdicts.count('NOT CHECKED'), len(ran) - len(current)),
                                'error' if self.plot_only else 'failed')
        for button in self.status.buttons.values():
            button.setVisible(self.project is not None)
        if self.project is None:
            self.status.show_next('')
        elif legacy(self.data):
            self.status.show_next('Next run: not possible here, legacy manifest')
        else:
            scenario = self.scenario()
            settings = self.run_settings
            log = bool(settings.warmup_ms and scenario is not None and not takes_warmup(scenario))
            parts = ['Display: plot only' if self.plot_only else '',
                     f'Next run: {scenario.name if scenario else "no scenario"}',
                     f'compare with {self._comparison_text()}',
                     settings_summary(settings, log, scenario is None or is_test_case(scenario))]
            said = '  \u00b7  '.join(filter(None, parts))
            self.status.show_next(said, f'{said}\nSettings > Run configuration shows all of it.')
        self._show_problems()

    def configuration(self):
        """(name, value) of everything that the next run is made of."""
        scenario, settings, run = self.scenario(), self.run_settings, self.run_data
        same = run is not None and self.run_context['scenario'] == scenario
        return [('Project', str(self.project)),
                ('Scenario', str(scenario) if scenario else 'none'),
                ('Compare with', self._comparison_text()),
                ('Step / duration', f'{run.tick_ms} ms / {run.duration_ms} ms in the shown result' if same
                 else 'known after the first run'),
                ('Warm-up', f'{settings.warmup_ms} ms' if settings.warmup_ms else 'no run setting'),
                ('Comparison policy', settings.policy or 'exact'),
                ('Compiler arguments', ' '.join(settings.cflags) or 'none'),
                ('Tolerances', ', '.join(settings.tolerances) or 'no run setting'),
                ('Time tolerance', f'{settings.time_tolerance_ms} ms' if settings.time_tolerance_ms
                 else 'no run setting')]

    def _facts(self, title, what, rows, run=None):
        from studio.dialogs import FactsDialog

        dialog = FactsDialog(title, what, rows, run, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        if run is not None:
            dialog.accepted.connect(run.trigger)
        dialog.open()
        return dialog

    def show_run_configuration(self):
        if self.project is None:
            return None
        return self._facts('Run configuration', 'What the next run builds and judges.', self.configuration(),
                           self.act_run)

    def show_project_information(self):
        if self.project is None:
            return None
        kind, state = readiness(self.data, self.scenario())
        return self._facts('Project information', '', [
            ('Name', project_title(self.project)), ('File', str(self.project)), ('Project', kind),
            ('Readiness', state), ('Scenarios', str(len(self.scenario_paths))),
            ('Test folder', str(self.suite.folder or 'none'))])

    # -- recorded results -------------------------------------------------------------

    def _history(self):
        return History(project_folder(self.project) / 'history')

    def _show_history(self):
        """List the recorded results, and say what of them cannot be used."""
        entries, problems = [], []
        if self.project is not None:
            try:
                entries, problems = self._history().read()
            except ValueError as exc:
                problems = [str(exc)]
        self._history_problems = problems
        self.history.set_entries(entries, problems, self.plot_only)
        self._show_problems()

    def _record_result(self, pending, run):
        """Keep a copy of the result of a single run; a history that cannot be written does not change the run."""
        self._record_problem = None
        try:
            history = self._history()
            entry = history.add(pending['result'], pending['scenario'], run.verdict, pending['settings'],
                                pending.get('baseline'), sha=run.sha)
            pending['record'] = history.folder / entry['file']
        except (OSError, ValueError) as exc:
            self._record_problem = f'The result was not recorded in the history: {exc}'
            self.output.append_output(f'\n{self._record_problem}\n')
        self._show_history()

    def _select_scenario(self, path):
        if self.scenario() == path or not path.is_file():
            return
        if path in self.scenario_paths or self.suite.test_of(path) is not None:
            self.fill_scenarios(str(path))
        else:
            self.add_scenario(path)

    def open_recorded(self, entry):
        """Show a result of the history again. Nothing runs."""
        if self.engine.running or self.project is None:
            return False
        try:
            history = self._history()
            file = history.path(entry)
            run = Run.load(file)
            if run.sha != entry['sha256']:
                raise ValueError('the recorded result changed while it was read')
            scenario = Path(entry['scenario'])
            if run.metadata['scenario']['name'] != scenario.name:
                raise ValueError('the result belongs to another scenario')
            context = {'scenario': scenario, 'settings': settings_value(entry['settings']),
                       'baseline': entry['baseline'], 'record': file, 'recorded': entry['time']}
        except (OSError, ValueError) as exc:
            self.message(f'The recorded result cannot be opened: {exc}')
            return False
        if not self._close_editor():
            return False
        self._select_scenario(scenario)
        self._errors = []
        self.show_run(run, context)
        self.enable()
        return True

    # -- sessions -----------------------------------------------------------------------

    def _session_folder(self):
        return project_folder(self.project) / 'session'

    def _session_state(self):
        self._keep_view()
        view, context = self.view_state, self.run_context if self.run_data is not None else None
        return {
            'theme': self.theme_choice(), 'view': self.scope.shown_view, 'hidden': sorted(self.hidden),
            'docks': base64.b64encode(bytes(self.saveState())).decode(), 'split': self.scope.splitter.sizes(),
            'scenario': str(self.scenario() or ''), 'suite': str(self.suite.folder or ''),
            'watch': self.watch_list.pins, 'watch_collapsed': self.watch_list.collapsed,
            'comparing': self.comparing, 'plot_only': self.plot_only, 'baseline': self.baseline_folder,
            'physical': self.scope.physical,
            'lanes': view['lanes'], 'ranges': view.get('ranges') or [], 'range': view['range'],
            'cursor': view['cursor'], 'preview': view.get('preview'),
            'second': self.scope.second if context else None,
            'selection': list(self.inspector.target) if context and self.inspector.target else None,
            'run': context and {'scenario': str(context['scenario']), 'baseline': context.get('baseline'),
                                'settings': context['settings']}}

    def save_session(self):
        """Keep what is on the screen, with a copy of the shown result."""
        if self.engine.running or self.project is None:
            return False
        result, sha = None, None
        if self.run_data is not None:
            sha = self.run_context.get('sha')
            result = next((Path(file) for file in (self.run_context.get('record'), self.run_context.get('file'))
                           if file and Path(file).is_file()), None)
            if result is None:
                self.message('No session was saved: the file of the shown result is gone. Run again first.')
                return False
        try:
            copy = save_session(self._session_folder(), self.project, self._session_state(), result, sha)
        except (OSError, ValueError) as exc:
            self.message(f'Cannot save the session, an earlier one is unchanged: {exc}')
            return False
        if copy is not None:
            # A later save copies from this one, which stays longer than the history keeps a result.
            self.run_context['record'] = copy
        self.enable()
        self.statusBar().showMessage('Session saved', 4000)
        return True

    def restore_session(self):
        """Bring the saved session back; one that does not fit changes nothing."""
        if self.engine.running or self.project is None:
            return False
        try:
            saved, state, result, sha = load_session(self._session_folder(), self.project)
            check_session(state)
            scenario = Path(state['scenario']) if state['scenario'] else None
            if scenario is not None and not scenario.is_file():
                raise ValueError(f'the scenario {scenario.name} is gone')
            folder = Path(state['suite']).resolve() if state['suite'] else None
            if folder is not None and folder != self.suite.folder:
                self.suite.check_folder(folder)
            run, context = None, None
            if state['run'] is not None:
                if result is None:
                    raise ValueError('its recorded result is gone')
                run = Run.load(result)
                if run.sha != sha:
                    raise ValueError('its recorded result changed while it was read')
                of = Path(state['run']['scenario'])
                if run.metadata['scenario']['name'] != of.name:
                    raise ValueError('its result belongs to another scenario')
                context = {'scenario': of, 'settings': settings_value(state['run']['settings']),
                           'baseline': state['run']['baseline'], 'record': result, 'recorded': saved}
            docks = QByteArray(base64.b64decode(state['docks'], validate=True))
        except (OSError, ValueError, binascii.Error) as exc:
            self.message(f'The session cannot be restored: {exc}')
            return False
        if not self._close_editor():
            return False
        # The folder of tests first: without it nothing else is changed.
        if folder != self.suite.folder and not (self.suite.close() if folder is None
                                                else self.suite.open(folder, quiet=True)):
            self.message('The session cannot be restored: its test folder cannot be opened.')
            return False
        self._apply_session(state, run, context, scenario, docks)
        return True

    def _apply_session(self, state, run, context, scenario, docks):
        if state['theme'] != self.theme_choice():
            self.set_theme(state['theme'])
        self.baseline_folder = state['baseline']
        self.comparing = state['comparing'] and bool(state['baseline'])
        # Before the result is drawn.
        self._mark_plot_only(state['plot_only'])
        self._show_history()
        self._keep_hidden(set(state['hidden']) & self.panel_names())
        self._errors, self._failed_scenario = [], None
        if run is None:
            # A session without a result leaves none of before on the screen.
            self.run_data, self.watch, self.run_context, self.outdated, self.error = None, None, None, [], None
            self._clear_views()
        else:
            self._select_scenario(context['scenario'])
        self.set_view({'lanes': state['lanes'], 'ranges': state['ranges'], 'range': state['range'],
                       'cursor': state['cursor'], 'preview': state['preview']})
        if run is not None:
            self.show_run(run, context)
        if scenario is not None:
            self._select_scenario(scenario)
        self.watch_list.set_pins(state['watch'])
        self.watch_list.set_collapsed(state['watch_collapsed'])
        if run is not None:
            self.restoreState(docks)
            self._apply_details()
            self._show_panels()
            self._keep_docks_on_screen()
            self.scope.set_physical(state['physical'])
            self.scope.show_view(state['view'])
            self.scope.splitter.setSizes(state['split'])
            self.scope.restore_preview(state['preview'])
            if state['range']:
                self.scope.set_x_range(*state['range'])
            self.scope.set_cursor(state['cursor'])
            self.scope.set_second(state['second'])
            if state['selection'] and state['selection'][1]:
                kind, name = state['selection']
                if kind == 'column':
                    self.inspector.show_column(name)
                else:
                    self.inspector.show_component(name)
        else:
            self._show_idle()
        self.check_outdated()
        self.save_state()
        self.enable()

    # -- vector pictures ----------------------------------------------------------------

    def export_svg(self, what):
        """The visible curves (SCOPE) or system (CONNECTIONS) as SVG."""
        action = self.act_svg_scope if what == SCOPE else self.act_svg_system
        self._offer_exports()
        if not action.isEnabled():
            return False
        run, scenario = self.run_data, self.run_context['scenario']
        name = 'scope' if what == SCOPE else 'system'
        path = self.ask_save(f'Export the {name}', str(self.project.parent / f'{name}.svg'), 'SVG pictures (*.svg)')
        if not path:
            return False
        views = [self.scope.view, self.scope.ruler] if what == SCOPE else [self.connections.view]
        verdict = ('comparison hidden, plot-only display' if self.plot_only and run.verdict in COMPARED
                   else f'verdict {run.verdict}')
        description = (f'{scenario.name}; cursor {run.time_ms(self.scope.cursor)} ms; {verdict}'
                       + (' (outdated)' if self.outdated else ''))

        def draw():
            self.scope.renew()
            self.connections.renew()

        def write(target):
            if theme.current() == 'light':
                write_svg(target, views, f'{APP_NAME} {name}', description)
                return
            # Pictures are for documents, which are light.
            try:
                with theme.using('light'), light_foreground():
                    draw()
                    write_svg(target, views, f'{APP_NAME} {name}', description)
            finally:
                draw()

        try:
            replace_file(path, write)
        except OSError as exc:
            self.message(f'Cannot write {path}: {exc}')
            return False
        return True
