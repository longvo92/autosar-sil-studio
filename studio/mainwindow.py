"""The main window. It runs the command line, reads the result file and shows it; it judges nothing itself."""
from dataclasses import replace
import json
import os
from pathlib import Path
import time
import traceback

from PySide6.QtCore import QByteArray, QEvent, QSettings, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (QAbstractButton, QApplication, QDockWidget, QFileDialog, QFrame, QInputDialog, QMainWindow, QMenu,
                               QMessageBox, QLabel, QScrollArea, QSizePolicy, QStackedWidget, QTabWidget,
                               QToolBar, QToolButton, QVBoxLayout, QWidget)

from sil_casetable import case_bytes, read_case
from studio import APP_NAME, theme
from studio.app import apply_style, system_theme
from studio.commands import CommandBox, Commands, Found
from studio.icons import icon, renew_icons, set_icon
from studio.inspector import Inspector
from studio.model import CHANGE, MISMATCH, Run, number_text
from studio.panels import AssumptionsPanel, HistoryPanel, OutputPanel, ProblemsPanel
from studio.runner import EngineProcess
from studio.scope import CONNECTIONS, DEFAULT_WIDTH, MIN_LANE_HEIGHT, SCOPE, VIEW_SHARE, WIDTHS, Scope
from studio.session import (REPLAY_STARTED, TOOLS_ADVICE, InputWatch, RunSettings, add_recent, baseline_file, convert_arguments,
                            debug_arguments, debug_workspace, default_baseline_folder, default_test_folder, drop_kind, elapsed_text,
                            error_locations, error_summary, export_csv, find_baselines, find_file, find_scenarios,
                            find_vscode, free_name, home_folder, is_log_scenario, is_test_case, lane_ranges, lanes, legacy,
                            milliseconds, newest_log_inputs, open_vscode, project_folder, project_id, project_title,
                            read_project, readiness, replace_file, run_arguments, run_phase, scenario_problems, settings_summary,
                            stored, takes_warmup, texts, tick_number, time_range, valid_last_run, valid_log_inputs,
                            viewable,
                            writable_folder)
from studio.signals import ALL, DIFFERENT, SignalList
from studio.start import OneClick, ReadyPage, StartPage
from studio.statusline import StatusLine
from studio.strip import FailureStrip
from studio.suite import SuiteController
from studio.values import converted
from studio.verdict import COMPARED, PLOT_ONLY, PLOT_SENTENCE, ElidedLabel, VerdictBar
from studio.workspace import PROJECT_DETAILS, Workspace


DEFAULT_LANES, MARKED_LANES = 4, 6
DROPS = 'a project file (JSON), a codegen folder, a CAN log (BLF) or a scenario (CSV or JSON)'
BUSY = 'a run is active; stop it with Shift+F5'
RECORDS = 'Run again and record the outputs as the baseline of this scenario'
# The tabs of the bottom area as they are stored and named on the bar at the lower edge, and the number that opens them
# with Ctrl. Ctrl+1 shows the signals that differ and Ctrl+2 the connections.
DETAILS = (('assumptions', 'Assumptions', 3), ('log', 'Log', 4))
# The tabs that the buttons of the status line open.
STATUS_DETAILS = (('problems', 'Problems'), ('build', 'Build log'), ('history', 'Run history'))
# The width of a folder name in the text of the Compare with button.
FOLDER_WIDTH = 130
# The width of the lists on the left, without and with a folder of tests, which shows the signals that differ.
LIST_WIDTH, SUITE_WIDTH = 300, 340
# The width that the names of the project and of the scenario take at most in the toolbar.
PROJECT_WIDTH, SCENARIO_WIDTH = 170, 230
# The height of the bars at the upper and at the lower edge of the window.
BAR_HEIGHT = 34
# The parts of the window that the user can hide, with the words of their menu.
PANELS = {'tests': 'Tests', 'signals': 'Signals', 'inspector': 'Inspector', 'toolbar': 'Toolbar', 'verdict': 'Verdict'}
# What is hidden until the user asks for it: the list of changes and the system show the same values.
HIDDEN = ('inspector',)
# Stored instead of a folder of tests after the user closed it, so that it is not opened again.
NO_FOLDER = '-'
# The exit code of the command line that belongs to every verdict of a result.
EXIT_CODES = {'PASS': 0, 'UNCHANGED': 0, 'FAIL': 1, 'CHANGED': 1, 'ERROR': 1, 'NOT CHECKED': 3}


class ActionButton(QToolButton):
    """A button of an action on a surface of its own color, so that its icon needs another color than in a menu."""

    def __init__(self, role='accent_text'):
        super().__init__()
        self.role = role

    def setDefaultAction(self, action):
        super().setDefaultAction(action)
        self._draw_icon()

    def actionEvent(self, event):
        super().actionEvent(event)
        self._draw_icon()

    def _draw_icon(self):
        if self.defaultAction() is not None:
            set_icon(self, self.defaultAction().property('iconName'), self.role)


class Scrolled(QScrollArea):
    """Scrolls its widget up and down where there is too little height, but is never narrower than it."""

    def __init__(self, widget, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(widget)

    def minimumSizeHint(self):
        hint = super().minimumSizeHint()
        bar = self.verticalScrollBar().sizeHint().width()
        hint.setWidth(max(hint.width(), self.widget().minimumSizeHint().width() + bar))
        return hint


class MainWindow(Workspace, QMainWindow):
    # A run ended and the window shows its outcome.
    run_finished = Signal()
    # Paths that were dropped; handled after the drop event, because the source waits for it.
    dropped = Signal(list)

    def __init__(self, home=None):
        super().__init__()
        self.home = Path(home) if home else home_folder()
        self.home.mkdir(parents=True, exist_ok=True)
        self.settings = QSettings(str(self.home / 'settings.ini'), QSettings.Format.IniFormat)
        apply_style(QApplication.instance(), self.theme_choice())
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
        # Whether runs compare with a baseline, the folder of it, and the folders that were used in this project.
        self.comparing, self.baseline_folders = False, []
        # The scenario that the kept lanes, time range and cursor were chosen for.
        self.view_owner = None
        # The scenarios of the project beside those of the folder of tests, and the selected one of either.
        self.scenario_paths, self._scenario = [], None
        # What the button of the verdict bar does.
        self._step = None
        self.help_dialog, self.case_editor = None, None
        # The entries of a result, the key of a signal and where its difference starts; see Workspace._origin.
        self._origin_of = None, None, None
        # The signals that differ in the shown result, and the one of them that was shown last.
        self._differences, self._position = [], 0
        # The errors of the last run that gave no result, as (text, what goes to it), and its scenario.
        self._errors, self._failed_scenario = [], None
        # What of the recorded results cannot be used, and why the last one was not recorded.
        self._history_problems, self._record_problem = [], None
        # Plot only, a display mode: results are shown without any comparison.
        self.plot_only = False

        self.engine = EngineProcess(self)
        self.engine.output.connect(self._output)
        self.engine.finished.connect(self._finished)

        self.setWindowTitle(APP_NAME)
        self.setDockNestingEnabled(True)
        self.setContentsMargins(theme.GAP, 0, theme.GAP, theme.GAP)
        # Whether the result and its docks are on the screen, and the dock layout to show them with.
        self._result_shown, self._layout = False, None
        # The layout with the docks that a test case hides while it is in front, and whether one is.
        self._bench_layout, self._editor_front = None, False
        self._phase, self._started = None, 0.0
        self.hidden = set(stored(self.settings.value('studio/hidden_2', ''), list(HIDDEN), texts)) & PANELS.keys()
        self._build_actions()
        self._build_toolbar()
        self.status = StatusLine(self)
        self.setStatusBar(self.status)
        self._build_views()
        self.watch_timer = QTimer(self)
        self.watch_timer.setInterval(1500)
        self.watch_timer.timeout.connect(self.check_outdated)
        self.watch_timer.start()
        self.progress_timer = QTimer(self)
        self.progress_timer.setInterval(500)
        self.progress_timer.timeout.connect(self._show_progress)
        self.resize(1280, 800)
        self._restore_window()
        self._show_idle()
        self.show_lists()
        self.enable()
        self._accept_drops()
        QApplication.styleHints().colorSchemeChanged.connect(self._system_theme_changed)
        QApplication.instance().screenRemoved.connect(self._screen_removed)

    def panel_names(self):
        return set(PANELS)

    # -- what is hidden ------------------------------------------------------------------

    def _build_panel_actions(self):
        self.act_panels = {}
        for name, text in PANELS.items():
            action = self.act_panels[name] = QAction(text, self)
            action.setToolTip(f'Show or hide: {text}')
            action.triggered.connect(lambda shown, name=name: self.show_panel(name, shown))
        self.act_details = QAction('Assumptions and log', self)
        self.act_details.setToolTip('Show or hide the area below the scope')
        self.act_details.triggered.connect(
            lambda shown: self.open_details(self._open_details or 'assumptions') if shown else self.close_details())
        for action in (*self.act_panels.values(), self.act_details):
            action.setCheckable(True)
        self.act_show_all = QAction('Show everything', self)
        self.act_show_all.setToolTip('Bring back every hidden part of the window')
        self.act_show_all.triggered.connect(lambda: self._keep_hidden(set()))
        self.panel_actions = [*self.act_panels.values(), self.act_details, self.act_show_all]

    def show_panel(self, name, shown=True):
        """Show or hide a part of the window from now on, also in the next session."""
        self._keep_hidden(self.hidden - {name} if shown else self.hidden | {name})

    def _keep_hidden(self, names):
        if names != self.hidden:
            self.hidden = names
            self.settings.setValue('studio/hidden_2', json.dumps(sorted(names)))
            self.settings.sync()
        self._show_panels()

    def _show_panels(self):
        """Every part of the window that belongs to the screen, except those that the user has hidden."""
        beside = self._result_shown and not self.editing
        belongs = {'tests': self.project is not None, 'signals': beside, 'inspector': beside, 'toolbar': True,
                   # Without a result the verdict is there only when it has something to tell.
                   'verdict': self.project is not None and (self._result_shown or self.verdict.state != 'NOT RUN')}
        for name, widget in (('tests', self.suite_dock), ('signals', self.signal_dock),
                             ('inspector', self.inspector_dock), ('toolbar', self.toolbar),
                             ('verdict', self.verdict_toolbar)):
            widget.setVisible(belongs[name] and name not in self.hidden)
            self.act_panels[name].setVisible(belongs[name])
            self.act_panels[name].setChecked(name not in self.hidden)
        self.act_details.setVisible(self._result_shown)
        self.act_show_all.setVisible(bool(self.hidden - set(HIDDEN)))
        self.setContentsMargins(theme.GAP, theme.GAP if 'toolbar' in self.hidden else 0, theme.GAP, theme.GAP)
        self._title_docks()

    def createPopupMenu(self):
        """What a right click on a bar or on the title of a panel offers."""
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addActions(self.panel_actions[:-1])
        menu.addSeparator()
        menu.addAction(self.act_show_all)
        return menu

    def contextMenuEvent(self, event):
        super().contextMenuEvent(event)
        if not event.isAccepted():
            # Also on a free place: with the bars hidden there may be nothing else to click on.
            self.createPopupMenu().popup(event.globalPos())
            event.accept()

    # -- the look -----------------------------------------------------------------------

    def theme_choice(self):
        choice = self.settings.value('studio/theme', 'system')
        return choice if choice in theme.CHOICES else 'system'

    def _theme_menu(self, parent):
        menu = QMenu('Theme', parent)
        group = QActionGroup(menu)
        self.theme_actions = {}
        for choice, text in (('system', 'Theme of Windows'), ('light', 'Light theme: Industrial Neutral'),
                             ('dark', 'Dark theme: Soft Graphite')):
            action = self.theme_actions[choice] = menu.addAction(text)
            action.setCheckable(True)
            action.setChecked(choice == self.theme_choice())
            group.addAction(action)
            action.triggered.connect(lambda _=False, chosen=choice: self.set_theme(chosen))
        return menu

    def width_choice(self, name):
        try:
            width = int(self.settings.value(f'studio/{name}_width', DEFAULT_WIDTH))
        except (TypeError, ValueError):
            return DEFAULT_WIDTH
        return width if width in WIDTHS else DEFAULT_WIDTH

    def _width_menu(self, name, title, parent):
        """The widths of the curves ('line') or of the cursors ('cursor')."""
        menu = QMenu(title, parent)
        group = QActionGroup(menu)
        for width in WIDTHS:
            action = self.width_actions[name, width] = menu.addAction(f'{title}: {width} px')
            action.setCheckable(True)
            action.setChecked(width == self.width_choice(name))
            group.addAction(action)
            action.triggered.connect(lambda _=False, chosen=width: self.set_width(name, chosen))
        return menu

    def set_width(self, name, width):
        self.settings.setValue(f'studio/{name}_width', width)
        self.settings.sync()
        self.width_actions[name, width].setChecked(True)
        self.scope.set_widths(**{name: width})

    def set_theme(self, choice):
        self.settings.setValue('studio/theme', choice)
        self.settings.sync()
        self.theme_actions[choice].setChecked(True)
        apply_style(QApplication.instance(), choice)
        self.renew()

    def _system_theme_changed(self, *_):
        if self.theme_choice() == 'system' and system_theme(QApplication.instance()) != theme.current():
            self.set_theme('system')

    def renew(self):
        """Give everything that does not follow the palette by itself the colors of the theme."""
        renew_icons([*self.findChildren(QAction), *self.findChildren(QAbstractButton)])
        self.verdict.renew()
        self.scope.renew()
        self.output.colors.rehighlight()
        self.build_log.colors.rehighlight()
        self.ready.log.colors.rehighlight()
        self.start.set_recent(self.recent_projects(), self.last_run)
        self.suite.panel.renew()
        if self.run_data is not None:
            self.signals.set_run(self.scope.run_data)
            self._lanes_changed()
            self.connections.renew()
            self.inspector.renew()
            self.signals.highlight(self.inspector.target[1] if self.inspector.column is not None else None)
            self._show_strip()
        if self.case_editor is not None:
            self.case_editor.renew()
        self.enable()

    # -- construction -----------------------------------------------------------------

    def _action(self, text, name, tip, shortcut, slot, role='accent'):
        action = set_icon(QAction(text, self), name, role)
        self._tips[action] = f'{tip} ({shortcut})' if shortcut else tip
        action.setToolTip(self._tips[action])
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        # A held key must not run, stop or ask again and again; only walking through the differences goes on.
        action.setAutoRepeat(shortcut == 'F4')
        action.triggered.connect(slot)
        self.addAction(action)
        return action

    def _build_actions(self):
        # The tooltip of every action while it is available.
        self._tips = {}
        self._build_panel_actions()
        self.act_open = self._action('Open project...', 'open', 'Open a project', 'Ctrl+O', lambda: self.ask_open())
        self.act_new = self._action('New from codegen folder...', 'new', 'Create a project from generated code',
                                    'Ctrl+N', lambda: self.new_project())
        self.act_log = self._action('New from CAN log...', 'log', 'Create a scenario from a CAN log', 'Ctrl+L',
                                    lambda: self.new_log_scenario())
        self.act_edit_log = self._action('Edit log scenario...', 'log', 'Change the log, DBC or definitions files of the '
                                         'selected scenario', 'Ctrl+Shift+L', lambda: self.edit_log_scenario())
        self.act_convert = self._action('Log to test case...', 'new', 'Write the inputs of the selected log scenario as a '
                                        'test case, to change them and to add what is expected', None,
                                        lambda: self.convert_log())
        self.act_test = self._action('New test case...', 'new', 'Write a test case as a table of steps', 'Ctrl+T',
                                     lambda: self.new_test_case())
        self.act_edit_test = self._action('Edit test case...', 'new', 'Change the steps of the selected test case',
                                          'Ctrl+Shift+T', lambda: self.edit_test_case())
        self.act_view_test = self._action('View test case...', 'new', 'Read the steps of the selected test case in words',
                                          'Ctrl+Shift+V', lambda: self.view_test_case())
        self.act_export_test = self._action('Export test case...', 'export', 'Write the selected test case as CSV for a '
                                         'spreadsheet, or a CSV one as JSON', None, lambda: self.export_test_case())
        self.act_browse = self._action('Browse for a scenario...', 'open', 'Add a scenario file from another folder', None,
                                       lambda: self.browse_scenario())
        self.act_run = self._action('Run', 'run', 'Build if needed and run the scenario', 'F5', self._run_pressed)
        self.act_stop = self._action('Stop', 'stop', 'Stop the run', 'Shift+F5', lambda: self.engine.stop())
        # No button of its own: the inspector has one next to what it stops at.
        self.act_debug = self._action('Debug here', 'debug', 'Stop in VS Code', 'F9', lambda: self.debug_here())
        self.act_save = self._action('Save as baseline', 'save', RECORDS, 'Ctrl+B', lambda: self.save_baseline())
        self.act_compare = self._action('Compare with', 'compare', 'Choose what runs are compared with', 'Ctrl+M',
                                        lambda: self.open_compare_menu())
        self.act_plot_only = self._action('Plot only (display mode)', 'compare', 'Show the curves without any '
                                          'comparison: no verdict, expected values or differences. Runs compare and '
                                          'record as before', None,
                                          lambda: self.set_plot_only(self.act_plot_only.isChecked()))
        self.act_plot_only.setCheckable(True)
        self.act_csv = self._action('Export CSV...', 'export', 'Export the signals of the scope', 'Ctrl+E',
                                    lambda: self.export_csv())
        self.act_png = self._action('Export picture...', 'export', 'Export the scope as a picture', 'Ctrl+Shift+E',
                                    lambda: self.export_png())
        self.act_settings = self._action('Run settings...', 'settings',
                                         'Warm-up, comparison policy and compiler arguments', 'Ctrl+,',
                                         lambda: self.edit_settings())
        self.act_commands = self._action('Commands', 'search', 'Find a command, test or signal by its name', 'Ctrl+K',
                                         lambda: self.show_commands())
        self.act_help = self._action('Help', 'help', 'How to read the verdict and find a fault', 'F1',
                                     lambda: self.show_help())
        self.act_reset_layout = self._action('Reset layout', 'settings', 'Put every part of the window back where it was '
                                             'at the start', None, lambda: self.reset_layout())
        self.act_suite_open = self._action('Choose test folder...', 'open', 'List the test cases and scenarios of a folder '
                                           'and its subfolders', 'Ctrl+Shift+O', lambda: self.choose_suite())
        self.act_suite_run = self._action('Run all', 'run', 'Build if needed and run every test of the folder',
                                          'Ctrl+F5', lambda: self.suite.run())
        self.act_suite_bad = self._action('Run not good', 'run', 'Run the tests again that did not pass, did not run or '
                                          'are outdated', 'Ctrl+Shift+F5', lambda: self.suite.run(self.suite.not_good()))
        self.act_suite_next = self._action('Next test that is not good', 'mismatch', 'Show the result of the next test '
                                           'that is not good', 'F8', lambda: self.suite.next_bad())
        self.act_suite_accept = self._action('Accept as baseline...', 'save', 'Run every test again and record the outputs '
                                              'as the baseline that the next code is compared with', None,
                                              lambda: self.suite.accept())
        self.act_suite_report = self._action('Save report...', 'export', 'Save the report of the last run of all tests '
                                             'as one HTML file', None, lambda: self.save_report())
        self.act_suite_close = self._action('Close test folder', 'stop', 'Hide the list of tests', None,
                                            lambda: self.suite.leave())
        self.act_next = self._action('Next difference', 'mismatch', 'Show the next signal that differs', 'F4',
                                     lambda: self.next_difference())
        self._build_workspace_actions()

    def _tool_button(self):
        return self._dress(QToolButton())

    def _dress(self, button):
        # As the buttons that the toolbar makes itself.
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.setIconSize(QSize(18, 18))
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        button.setAutoRaise(True)
        return button

    def _menu_button(self, text, name, tip):
        button = self._tool_button()
        button.setText(f'{text} \u25be')
        set_icon(button, name, 'header_text')
        button.setToolTip(tip)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        menu.setToolTipsVisible(True)
        button.setMenu(menu)
        return button, menu

    def _build_toolbar(self):
        bar = QToolBar('Toolbar')
        bar.setObjectName('toolbar')
        # The style sheet names the bar, and Qt has already asked for its margins without that name.
        bar.style().unpolish(bar)
        bar.style().polish(bar)
        bar.setMovable(False)
        bar.setIconSize(QSize(18, 18))
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.brand = QLabel('ASW SIL')
        self.brand.setObjectName('brand')
        bar.addWidget(self.brand)
        self.project_button, self.project_menu = self._menu_button(
            'Project', 'open', 'Recent projects, open, new from codegen folder')
        self.project_menu.aboutToShow.connect(self._fill_project_menu)
        bar.addWidget(self.project_button)
        self.scenario_label = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.scenario_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.scenario_label.setObjectName('toolbarScenario')
        self.scenario_action = bar.addWidget(self.scenario_label)
        self.command_box = CommandBox(self.act_commands.toolTip(), self.act_commands.trigger)
        # The style gives a toolbar the same margin on all sides; this one needs room above and below alone.
        self.command_box.setFixedHeight(BAR_HEIGHT)
        bar.addWidget(self.command_box)
        self.screen_action = bar.addWidget(self._build_screen_switch())
        self.compare_button, self.compare_menu = self._menu_button('Compare with: nothing', 'compare', '')
        self.compare_menu.aboutToShow.connect(self._fill_compare_menu)
        self.compare_action = bar.addWidget(self.compare_button)
        self.more_button, menu = self._menu_button('Settings', 'settings',
                                                   'Scenario, export, session, run settings, look and help')
        menu.aboutToShow.connect(self._fill_more_menu)
        self._more_line = menu.addSeparator()
        for action in (self.act_csv, self.act_png, self.act_svg_scope, self.act_svg_system):
            menu.addAction(action)
        menu.addSeparator()
        for action in (self.act_settings, self.act_config, self.act_build_log, self.act_history, self.act_save_session,
                       self.act_restore_session):
            menu.addAction(action)
        self.view_menu = menu.addMenu('View')
        self.theme_menu = self._theme_menu(self.view_menu)
        self.view_menu.addMenu(self.theme_menu)
        self.width_actions = {}
        self.width_menus = [self._width_menu('line', 'Line width', self.view_menu),
                            self._width_menu('cursor', 'Cursor width', self.view_menu)]
        for widths in self.width_menus:
            self.view_menu.addMenu(widths)
        self.view_menu.addSeparator()
        self.view_menu.addActions(self.panel_actions)
        self.view_menu.addAction(self.act_reset_layout)
        menu.addSeparator()
        menu.addAction(self.act_help)
        bar.addWidget(self.more_button)
        # One button for both; each action keeps its shortcut.
        self.run_button = self._dress(ActionButton('run_text'))
        # The runs of a folder of tests, offered beside Run while there is one.
        self.run_menu = QMenu(self.run_button)
        self.run_menu.setToolTipsVisible(True)
        self.run_button.setProperty('primary', True)
        self.run_button.setProperty('run', True)
        self.run_button.setAutoRaise(False)
        self.run_button.setDefaultAction(self.act_run)
        self.run_button.setMinimumWidth(84)
        # It turns into Stop at once, so the second click of a double click would end the run.
        self.run_button.installEventFilter(OneClick(self.run_button))
        self.run_action = bar.addWidget(self.run_button)
        self.addToolBar(bar)
        self.toolbar = bar

        self.addToolBarBreak()
        verdict_bar = QToolBar('Verdict')
        verdict_bar.setObjectName('verdict')
        verdict_bar.setMovable(False)
        self.verdict = VerdictBar()
        self.verdict.acted.connect(lambda: self._step and self._step())
        frame = QWidget()
        inside = QVBoxLayout(frame)
        inside.setContentsMargins(0, 0, 0, theme.GAP)
        inside.setSpacing(theme.TIGHT)
        inside.addWidget(self.verdict)
        # The second line of the verdict, in the place of its sentence.
        self.strip = FailureStrip()
        self.strip.visited.connect(self.visit_difference)
        self.verdict.texts.addWidget(self.strip)
        verdict_bar.addWidget(frame)
        self.addToolBar(verdict_bar)
        self.verdict_toolbar = verdict_bar

    def _dock(self, title, name, widget, area):
        dock = QDockWidget(title, self)
        dock.setObjectName(name)
        # Before the dock takes the widget, because Qt then asks once for what the style depends on.
        widget.setProperty('panel', True)
        widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        dock.setWidget(widget)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        self.addDockWidget(area, dock)
        return dock

    def _build_views(self):
        self.signals = SignalList()
        self.signals.toggled.connect(self._toggle_signal)
        self.signals.selected.connect(self.follow)
        self.signals.opened.connect(self.open_signal)
        self.scope = Scope()
        self.scope.set_widths(self.width_choice('line'), self.width_choice('cursor'))
        self.scope.cursor_changed.connect(self._cursor_changed)
        self.scope.lanes_changed.connect(self._lanes_changed)
        self.scope.column_picked.connect(self._show_connections)
        self.scope.trace_view.board.picked.connect(self.select)
        self.scope.changes.picked.connect(self.select)
        self.scope.changes.opened.connect(self.open_in_scope)
        self.scope.changes.debug_button.setDefaultAction(self.act_debug)

        self.assumptions = AssumptionsPanel()
        self.connections = self.scope.connections
        self.connections.opened.connect(self.open_in_scope)
        self.scope.view_chosen.connect(self._keep_view_choice)
        self.scope.view_shown.connect(self._view_shown)
        self.signals.menu_wanted.connect(self.show_signal_menu)
        self.connections.menu_wanted.connect(self.show_signal_menu)
        self._restore_split()
        self.inspector = Inspector(self.scope)
        self.inspector.changed.connect(self._inspector_moved)
        self.inspector.followed.connect(self.follow)
        self.inspector.travelled.connect(self._show_travelled)
        self.inspector.debug.connect(self.debug_here)
        self.inspector.sections_chosen.connect(self._keep_sections)
        self.inspector.trace_wanted.connect(self.trace_source)
        self.problems = ProblemsPanel()
        # Later: going there may rebuild the list whose line is being activated.
        self.problems.activated.connect(lambda go: QTimer.singleShot(0, self, go))
        self.build_log = OutputPanel()
        self.build_log.setPlaceholderText('What was printed before the replay of the last run appears here.')
        self.history = HistoryPanel()
        self.history.opened.connect(lambda entry: QTimer.singleShot(0, self, lambda: self.open_recorded(entry)))
        self.connections.picked.connect(self.follow)
        self.connections.component_picked.connect(self.inspector.show_component)
        self.scope.trace_view.board.component_picked.connect(self.inspector.show_component)
        self.connections.travel.connect(self.inspector.travel)
        self.inspector.set_open_sections(stored(self.settings.value('studio/open_sections', ''), [], texts))
        self.output = OutputPanel()
        self.start = StartPage(self.act_open, self.act_new)
        self.start.opened.connect(self.open_project)
        self.start.removed.connect(self._remove_recent)
        self.ready = ReadyPage(self.compare_menu)
        self.ready.pressed.connect(lambda: (self.act_stop if self.engine.running else self.act_run).trigger())
        self.ready.new_log.connect(self.act_log.trigger)
        self.ready.edit_log.connect(
            lambda: (self.act_edit_test if self.act_edit_test.isEnabled() else self.act_edit_log).trigger())
        self.ready.browse.connect(self.browse_scenario)
        self.ready.settings_pressed.connect(self.act_settings.trigger)
        self.center = QStackedWidget()
        for page in (self.start, self.ready, self.scope):
            self.center.addWidget(page)
        # Either the result or the table of a test case, which stays as it is while the result is looked at.
        self.bench = QWidget()
        place = QVBoxLayout(self.bench)
        place.setContentsMargins(0, 0, 0, 0)
        place.addWidget(self.center)
        self.setCentralWidget(self.bench)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.details = {'assumptions': self.assumptions, 'log': self.output, 'problems': self.problems,
                        'build': self.build_log, 'history': self.history}
        for name, title in (*((name, title) for name, title, _ in DETAILS), *STATUS_DETAILS):
            self.tabs.addTab(self.details[name], title)
        # The bar at the lower edge chooses the tab.
        self.tabs.tabBar().hide()

        self.setCorner(Qt.Corner.BottomLeftCorner, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        self.suite = SuiteController(self)
        for area in (Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea):
            self.setTabPosition(area, QTabWidget.TabPosition.North)
        self.suite_dock = self._dock('Tests', 'tests', self.suite.panel, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.signal_dock = self._dock('Signals', 'signals', self.signals, Qt.DockWidgetArea.LeftDockWidgetArea)
        self.splitDockWidget(self.suite_dock, self.signal_dock, Qt.Orientation.Vertical)
        for dock in (self.suite_dock, self.signal_dock):
            for moved in (dock.topLevelChanged, dock.dockLocationChanged):
                # Not at once: Qt is still moving the dock.
                moved.connect(lambda *_: QTimer.singleShot(0, self, self._title_docks))
        self._title_docks()
        # The name of the dock in stored layouts is that of the panel that it replaced. The inspector scrolls where the
        # window is too low for it.
        self.inspector.setProperty('panel', True)
        self.inspector.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.inspector_dock = self._dock('Inspector', 'values', Scrolled(self.inspector),
                                         Qt.DockWidgetArea.RightDockWidgetArea)
        # The build log and the history are in the menu.
        self.status.add_panel_button('problems', self.act_problems)
        self.bottom_dock = self._dock('Details', 'details', self.tabs, Qt.DockWidgetArea.BottomDockWidgetArea)
        self.bottom_dock.setTitleBarWidget(QWidget())
        self.bottom_dock.setFeatures(QDockWidget.DockWidgetFeature.NoDockWidgetFeatures)
        self._build_details()
        self._shortcut('Ctrl+F', self, self.focus_search)
        self.folder_key = self._shortcut('Ctrl+F5', self, self.choose_suite_and_run)
        self.folder_key.setEnabled(False)
        escape = self._shortcut('Escape', self.tabs, self.close_details)
        escape.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)

    def _title_docks(self):
        """Tests and Signals that the user has put into tabs are named by the tabs and dragged by them. Otherwise each
        needs a title bar for that."""
        for dock in (self.suite_dock, self.signal_dock):
            other = 'signals' if dock is self.suite_dock else 'tests'
            alone = (dock.isFloating() or not self.tabifiedDockWidgets(dock)
                     or self._result_shown and other in self.hidden)
            bar = dock.titleBarWidget()
            if alone == (bar is not None):
                dock.setTitleBarWidget(None if alone else QWidget())
                if bar is not None:
                    bar.deleteLater()

    def _shortcut(self, keys, parent, slot):
        shortcut = QShortcut(QKeySequence(keys), parent)
        shortcut.setAutoRepeat(False)
        shortcut.activated.connect(slot)
        return shortcut

    def _build_details(self):
        """The buttons of the verdict bar that open the area below, and the keys."""
        self.detail_buttons = {'assumptions': self.verdict.assumptions_button, 'log': self.verdict.log_button}
        self._shortcut('Ctrl+1', self, self.show_differences)
        self._shortcut('Ctrl+2', self, self.show_connections)
        for name, title, number in DETAILS:
            button = self.detail_buttons[name]
            button.setToolTip(f'{title} (Ctrl+{number}); Escape closes the area')
            button.clicked.connect(lambda _=False, chosen=name: self.toggle_details(chosen))
            self._shortcut(f'Ctrl+{number}', self, lambda chosen=name: self.toggle_details(chosen))
        # The tab that was open last, or nothing: the area is closed until it is asked for.
        name = self.settings.value('studio/details', '')
        self._open_details = name if isinstance(name, str) and name in self.details else ''

    def _size_docks(self):
        width, height = self.width(), self.height()
        left = max(LIST_WIDTH if self.suite.folder is None else SUITE_WIDTH, min(int(width * 0.18), 330))
        right = max(340, min(int(width * 0.22), 500))
        self.resizeDocks([self.signal_dock, self.inspector_dock], [left, right], Qt.Orientation.Horizontal)
        # A folder of tests is a list to work with, a single scenario is not.
        tests = height * 2 // 5 if self.suite.folder is None else height // 2
        self.resizeDocks([self.suite_dock, self.signal_dock], [tests, height - tests], Qt.Orientation.Vertical)
        if not self.bottom_dock.isHidden():
            self.resizeDocks([self.bottom_dock], [max(200, int(height * 0.29))], Qt.Orientation.Vertical)

    # -- screens ----------------------------------------------------------------------

    def _show_screen(self, page):
        """The start and the ready screen stand alone; the docks belong to a result."""
        result = page is self.scope
        docks = (self.signal_dock, self.inspector_dock)
        if self._result_shown and not result:
            self._layout = self._dock_layout()
        show = result and not self._result_shown
        self._result_shown = result
        if not result:
            for widget in (*docks, self.bottom_dock):
                widget.hide()
        self.center.setCurrentWidget(page)
        if show and self.editing:
            # Beside the test case there is no room for the docks, which would be squeezed and stay so.
            self._hide_docks(self._layout)
        elif show:
            restored = self._layout is not None and self.restoreState(self._layout)
            self.bottom_dock.hide()
            # A stored layout may know nothing of the list of tests.
            self.show_lists()
            if not restored:
                self.layout().activate()
                self._size_docks()
                # The first result of a project is about its signals, that of a folder about its tests.
                (self.signal_dock if self.suite.folder is None else self.suite_dock).raise_()
            self._keep_docks_on_screen()
        self._show_panels()
        self._show_detail_buttons()
        if not result:
            self.strip.hide()
            self._trim_verdict()
        if show:
            self.scope.show_view(self.view_choice())
        # The page before a result has this choice itself, and the first page has nothing to run or compare.
        self.compare_action.setVisible(result)
        self.run_action.setVisible(page is not self.start)

    # -- the bottom area --------------------------------------------------------------

    def _details_belong(self, name):
        """Assumptions and log belong to a result; problems and history also to a project without one."""
        return self._result_shown or name in PROJECT_DETAILS and self.project is not None

    def open_details(self, name):
        """Open the bottom area on one of its tabs."""
        if not self._details_belong(name):
            return
        if name == 'history':
            self._show_history()
        self._keep_details(name)
        self._apply_details()

    def close_details(self):
        if self.bottom_dock.isHidden():
            return
        focused = self.focusWidget()
        inside = focused is not None and self.tabs.isAncestorOf(focused)
        name = self._open_details
        self._keep_details('')
        self._apply_details()
        if inside and name:
            # The button that opens the tab: of the verdict bar, or of the status line.
            button = self.detail_buttons.get(name) or self.status.buttons.get(name)
            (button if button is not None and button.isVisible() else self.center.currentWidget()).setFocus()

    def toggle_details(self, name):
        if not self.bottom_dock.isHidden() and self.tabs.currentWidget() is self.details[name]:
            self.close_details()
        else:
            self.open_details(name)
        self._show_detail_buttons()

    def _keep_details(self, name):
        self._open_details = name
        self.settings.setValue('studio/details', name)
        self.settings.sync()

    def _apply_details(self):
        """Show the bottom area as it was left."""
        name = self._open_details
        if not name or not self._details_belong(name):
            self.bottom_dock.hide()
        else:
            self.tabs.setCurrentWidget(self.details[name])
            if self.bottom_dock.isHidden():
                self.bottom_dock.show()
                self.resizeDocks([self.bottom_dock], [max(200, int(self.height() * 0.29))], Qt.Orientation.Vertical)
        self._show_detail_buttons()

    def _show_detail_buttons(self):
        """Which of the tabs is open."""
        self.verdict.log_button.setVisible(self._result_shown)
        for name, button in self.detail_buttons.items():
            button.setChecked(not self.bottom_dock.isHidden() and self.tabs.currentWidget() is self.details[name])
        self.act_details.setChecked(not self.bottom_dock.isHidden())

    def focus_search(self):
        if self.editing:
            self.case_editor.signals_button.click()
            return
        if self._result_shown:
            self.show_panel('signals')
            # The list may be behind that of the tests, or float in a window of its own.
            self.signal_dock.raise_()
            self.signals.window().activateWindow()
            self.signals.search.setFocus()
            self.signals.search.selectAll()

    def view_choice(self):
        """The view above the changes of the tick: the curves, or the system."""
        # A key of its own: in earlier versions the system had the curves below it.
        return CONNECTIONS if self.settings.value('studio/view_2') == CONNECTIONS else SCOPE

    def _keep_view_choice(self, name):
        # The trace is a look at one fault, not the way every result is to be shown.
        if name in (SCOPE, CONNECTIONS):
            self.settings.setValue('studio/view_2', name)
            self.settings.sync()

    def open_in_scope(self, key):
        """The curve of a signal of the system view, with the cursor where it is."""
        self.scope.show_view(SCOPE)
        self._bring(key, self.scope.cursor)

    def show_connections(self):
        # The key also works where no result is shown; the next one would then open without its curves.
        if self.scope.isVisible():
            self.scope.show_view(CONNECTIONS)

    def show_differences(self):
        """The signals that differ, in the list."""
        if self._result_shown and not self.editing:
            self.show_panel('signals')
            self.signal_dock.raise_()
            self.signals.window().activateWindow()
            self.signals.set_mode(DIFFERENT if self.signals.different and self.signals.mode() != DIFFERENT else ALL)
            self.signals.tree.setFocus()

    def open_signal(self, key):
        """Go to the first tick in which a signal differs."""
        found = next(((tick, kind) for tick, column, kind in self._differences if column.key == key), None)
        if found is not None:
            self.open_mark(key, found[1], found[0])

    def _dock_layout(self):
        """The layout of the docks; while they are hidden, the one that they will be shown with."""
        if self.editing and self._result_shown:
            return self._bench_layout or self._layout
        return self.saveState() if self._result_shown and self.isVisible() else self._layout

    @property
    def editing(self):
        """Whether a test case is in front. An open one stays behind the result while that is looked at."""
        return self.case_editor is not None and self._editor_front

    def _hide_docks(self, layout):
        """Give the test case and its result the room of the signals and the inspector; layout is the one to go back to,
        or None for that of a first result."""
        self._bench_layout = layout
        self._show_panels()
        width = LIST_WIDTH if self.suite.folder is None else SUITE_WIDTH
        self.resizeDocks([self.suite_dock], [width], Qt.Orientation.Horizontal)

    def _set_state(self, state, scenario, sentence, step=None, assumptions=None, tip=None):
        """step is (text, tooltip, what it does) of the button that offers the next action."""
        if self.plot_only and state in COMPARED:
            state, sentence, step, tip = PLOT_ONLY, PLOT_SENTENCE, None, None
        self._step = step[2] if step else None
        self.verdict.show_state(state, scenario, sentence, step and step[:2], assumptions, tip)
        self._trim_verdict()
        self._show_panels()
        self._show_status()

    def _folder_name(self, folder):
        """A baseline folder as the user knows it: from the project folder if it is below, otherwise in full."""
        try:
            relative = Path(folder).resolve().relative_to(self.project.parent)
        except ValueError:
            return str(Path(folder))
        return str(relative) if relative.parts else 'the project folder'

    def _short_folder_name(self, folder):
        """For a button: a folder outside the project is named by its last two parts; the tooltip has the path."""
        name = self._folder_name(folder)
        if not Path(name).is_absolute():
            return name
        return f'\u2026{os.sep}{os.sep.join(Path(name).parts[-2:])}'

    def _baseline_is_missing(self):
        """The comparison is on and its folder has nothing for the selected scenario."""
        return bool(self.comparing and self.scenario() is not None
                    and not self._baseline_file(self.baseline_folder, self.scenario()).is_file())

    def _below(self, scenario):
        """The folder of a test inside its suite, which the baselines of a suite repeat; '' for any other scenario."""
        test = self.suite.test_of(scenario)
        return str(Path(test.name).parent) if test else ''

    def _baseline_file(self, folder, scenario):
        return baseline_file(Path(folder, self._below(scenario)), scenario)

    def _show_comparison(self):
        """The choice of Compare with, as the text of its button in the toolbar."""
        name = 'nothing'
        if self.comparing and self.project is not None:
            name = self.compare_button.fontMetrics().elidedText(
                self._short_folder_name(self.baseline_folder), Qt.TextElideMode.ElideMiddle, FOLDER_WIDTH)
            if self._baseline_is_missing():
                name += ' (no baseline)'
        self.compare_button.setText('Display: plot only \u25be' if self.plot_only and self.project is not None
                                    else f'Compare with: {name} \u25be')

    def _comparison_text(self):
        if not self.comparing:
            return 'nothing'
        missing = '  (no baseline of this scenario there)' if self._baseline_is_missing() else ''
        return self._folder_name(self.baseline_folder) + missing

    def _update_ready(self):
        if self.project is None:
            return
        self.ready.show_project(self.project, self.scenario(), self._comparison_text(),
                                self.compare_button.isEnabled(), self.compare_button.toolTip())
        self._show_run_settings()
        kind, state = readiness(self.data, self.scenario())
        entry = self.suite.entry_of(self.scenario())
        failed = entry.failure if entry is not None and state == 'Ready to run' else None
        if failed:
            # That the project can run says nothing about the scenario.
            said = failed['headline']
            # The headline of one unknown column names it already.
            if failed['detail'] and not said.startswith('The column '):
                said += f': {failed["detail"]}'
            state = (f'The project can run here, but {self.scenario().name} failed its last run: {said}. '
                     'Fix it and press Run (F5).')
        self.ready.show_readiness(kind, state, bool(failed))
        edit = self.act_edit_test if self.act_edit_test.isEnabled() else self.act_edit_log
        self.ready.show_edit(edit if edit.isEnabled() else None)
        running = self.engine.running
        self.ready.show_action(self.act_stop if running else self.act_run,
                               'Stop  (Shift+F5)' if running else 'Run  (F5)')

    def _show_run_settings(self):
        """Name on the ready page the settings that are not at their defaults."""
        settings, scenario = self.run_settings, self.scenario()
        log = bool(settings.warmup_ms and scenario is not None and not takes_warmup(scenario))
        details = [f'warm-up: {settings.warmup_ms} ms' if settings.warmup_ms and not log else '',
                   f'comparison policy: {settings.policy}' if settings.policy else '',
                   *(f'compiler argument: {flag}' for flag in settings.cflags)]
        test = scenario is None or is_test_case(scenario)
        if test:
            details += [f'tolerance: {text}' for text in settings.tolerances]
            details.append(f'time tolerance: {settings.time_tolerance_ms} ms' if settings.time_tolerance_ms else '')
        self.ready.show_run_settings(settings_summary(settings, log, test), '\n'.join(filter(None, details)))

    # -- messages ---------------------------------------------------------------------

    def confirm(self, text, accept):
        """A question with one way on, named by accept, and Cancel."""
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME, text, parent=self)
        button = box.addButton(accept, QMessageBox.ButtonRole.AcceptRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is button

    def message(self, text, title=APP_NAME):
        """A message that the user has to acknowledge."""
        QMessageBox.warning(self, title, text)

    def ask_folder(self, title, start):
        return QFileDialog.getExistingDirectory(self, title, start)

    def ask_text(self, title, text, start):
        found, accepted = QInputDialog.getText(self, title, text, text=start)
        return found.strip() if accepted else ''

    def ask_file(self, title, start, filters):
        return QFileDialog.getOpenFileName(self, title, start, filters)[0]

    def ask_save(self, title, start, filters):
        return QFileDialog.getSaveFileName(self, title, start, filters)[0]

    # -- project ----------------------------------------------------------------------

    def recent_projects(self):
        """The paths of the projects that were opened, newest first."""
        # Another window may have opened one since; its entry must not be lost with the next write.
        self.settings.sync()
        return stored(self.settings.value('recent/projects', ''), [], texts)

    def _set_recent(self, paths):
        self.settings.setValue('recent/projects', json.dumps(paths))
        self.settings.sync()
        if self.project is None:
            self.start.set_recent(paths, self.last_run)

    def last_run(self, path):
        """What the last run of a project gave, as a sentence. It is history: the files may have changed since."""
        found = stored(self.settings.value(f'projects/{project_id(path)}/last_run', ''), {}, valid_last_run)
        if not found:
            return ''
        said = found['text']
        if self.settings.value(f'projects/{project_id(path)}/plot_only') == 'yes':
            plain = found.get('plain')
            said = plain if isinstance(plain, str) else 'Last run not shown, plot only'
        return f'{said}, {found["time"]}'

    def _keep_last_run(self, text, plain=None):
        """plain is said instead of text in plot-only display, which names no outcome of a comparison."""
        self.settings.setValue(self._key('last_run'), json.dumps(
            {'text': text, 'plain': plain or text, 'time': time.strftime('%Y-%m-%d %H:%M')}))

    def _remove_recent(self, *remove):
        self._set_recent([path for path in self.recent_projects() if path not in remove])

    def _fill_project_menu(self):
        menu = self.project_menu
        menu.clear()
        recent = self.recent_projects()
        missing = [path for path in recent if not Path(path).is_file()]
        for path in recent:
            # Long names are cut in the middle, where they differ least; the tooltip has the whole path.
            title, folder = (menu.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, width)
                             for text, width in ((project_title(path), 300), (str(Path(path).parent), 340)))
            mark = ' (missing)' if path in missing else ''
            entry = menu.addAction(f'{title}{mark}   {folder}'.replace('&', '&&'))
            reason = BUSY if self.engine.running else 'the file is missing' if mark else None
            entry.setEnabled(reason is None)
            entry.setToolTip(path if reason is None else f'{path}\nNot available: {reason}.')
            entry.setData(path)
            entry.triggered.connect(lambda _=False, chosen=path: self.open_project(chosen))
        if missing:
            menu.addAction('Remove missing projects from this list').triggered.connect(
                lambda _=False: self._remove_recent(*missing))
        if recent:
            menu.addSeparator()
        menu.addAction(self.act_open)
        menu.addAction(self.act_new)
        menu.addAction(self.act_info)

    def ask_open(self):
        start = str(self.project.parent) if self.project else str(self.settings.value('recent/folder', ''))
        path = self.ask_file('Open a project', start, 'Project files (*.json);;All files (*)')
        if path:
            self.open_project(path)

    def open_project(self, path, fresh=False):
        """fresh says that the file was just created: what was stored for an earlier one at this path is dropped."""
        if self.engine.running:
            return False
        path = Path(path).resolve()
        try:
            data = read_project(path)
        except ValueError as exc:
            self.message(str(exc))
            return False
        if not self._close_editor():
            return False
        self.save_state()
        if fresh:
            self.settings.remove(f'projects/{project_id(path)}')
        # With the results, which are kept below the folder of the earlier project.
        self.suite.forget()
        self.project, self.data = path, data
        self.scenario_paths, self._scenario = [], None
        # Leaves the result of the earlier project, so that its layout is taken before the new one is read.
        self._show_screen(self.ready)
        self.show_lists()
        self.settings.setValue('recent/folder', str(path.parent))
        self._set_recent(add_recent(self.recent_projects(), path))
        self.run_data, self.watch, self.run_context, self.error, self.outdated = None, None, None, None, []
        self._errors, self._failed_scenario, self._record_problem = [], None, None
        self._load_state()
        self._clear_views()
        self.output.clear()
        self.build_log.clear()
        self._show_history()
        self.setWindowTitle(f'{path.name} - {path.parent.name} - {APP_NAME}')
        self._show_idle()
        self.enable()
        return True

    def _key(self, name):
        return f'projects/{project_id(self.project)}/{name}'

    def _load_state(self):
        def value(name, default=''):
            return self.settings.value(self._key(name), default)

        def text(name):
            found = value(name)
            return found if isinstance(found, str) else ''

        warmup = text('warmup')
        self.run_settings = RunSettings(warmup if milliseconds(warmup) else '', text('policy'),
                                        stored(value('cflags'), [], texts), stored(value('tolerances'), [], texts),
                                        text('time_tolerance') if milliseconds(text('time_tolerance')) else '')
        self.baseline_folder = text('baseline')
        self.comparing = value('compare') == 'yes' and bool(self.baseline_folder)
        self.baseline_folders = stored(value('baseline_folders'), [], texts)
        if self.baseline_folder:
            self._remember_folder(self.baseline_folder)
        self.extra_scenarios = stored(value('extra_scenarios'), [], texts)
        self.view_state = {'lanes': stored(value('lanes'), None, lanes),
                           'ranges': stored(value('lane_ranges'), [], lane_ranges),
                           'range': stored(value('range'), None, time_range),
                           'cursor': stored(value('cursor'), 0, tick_number)}
        self.scope.set_physical(value('units') != 'raw')
        # Before the list of tests is filled.
        self._mark_plot_only(value('plot_only') == 'yes')
        # Keys of their own: a layout of an earlier window does not fit this one.
        layout = self.settings.value(self._key('result_layout_4'))
        if isinstance(layout, QByteArray):
            self._layout = layout
        folder = text('suite')
        if not folder and default_test_folder(self.project).is_dir():
            # The tests that lie beside the project need not be looked for.
            folder = str(default_test_folder(self.project))
        if folder in ('', NO_FOLDER) or not self.suite.open(folder, quiet=True):
            self.suite.close()
        self.fill_scenarios(value('scenario'))

    def save_state(self):
        if self.project is None:
            return
        self._keep_view()
        values = {'warmup': self.run_settings.warmup_ms, 'policy': self.run_settings.policy,
                  'cflags': json.dumps(self.run_settings.cflags),
                  'tolerances': json.dumps(self.run_settings.tolerances),
                  'time_tolerance': self.run_settings.time_tolerance_ms, 'baseline': self.baseline_folder,
                  'compare': 'yes' if self.comparing else 'no', 'plot_only': 'yes' if self.plot_only else 'no',
                  'baseline_folders': json.dumps(self.baseline_folders),
                  'extra_scenarios': json.dumps(self.extra_scenarios), 'lanes': json.dumps(self.view_state['lanes']),
                  'lane_ranges': json.dumps(self.view_state.get('ranges') or []),
                  'range': json.dumps(self.view_state['range']), 'cursor': json.dumps(self.view_state['cursor']),
                  'units': 'physical' if self.scope.physical else 'raw',
                  'scenario': str(self.scenario() or ''), 'suite': str(self.suite.folder or (NO_FOLDER if self.suite.left else ''))}
        for name, value in values.items():
            self.settings.setValue(self._key(name), value)
        # Where the docks are; before the window was shown there is nothing to keep.
        if self.isVisible() and self._dock_layout() is not None:
            self.settings.setValue(self._key('result_layout_4'), self._dock_layout())
        self.settings.sync()

    def _restore_split(self):
        """The heights of the view and of the changes as they were left; anything else than two sizes is ignored."""
        sizes = stored(self.settings.value('studio/changes_split', ''), None,
                       lambda value: isinstance(value, list) and len(value) == 2
                       and all(type(size) is int and 0 < size < 100000 for size in value))
        self.scope.splitter.setSizes(sizes or [VIEW_SHARE * 10, (100 - VIEW_SHARE) * 10])

    def _keep_on_screen(self):
        """A window that was left on a screen that is not there any more comes back to the first one."""
        frame = self.frameGeometry()
        for screen in QApplication.screens():
            shared = screen.availableGeometry().intersected(frame)
            if shared.width() >= 120 and shared.height() >= 60:
                return
        area = QApplication.primaryScreen().availableGeometry()
        self.resize(min(self.width(), area.width()), min(self.height(), area.height()))
        self.move(area.topLeft())

    def reset_layout(self):
        """Docks, hidden parts and the split of the result as in a new installation; nothing of a project."""
        self.settings.remove('studio/layout_4')
        self.settings.remove('studio/changes_split')
        if self.project is not None:
            self.settings.remove(self._key('result_layout_4'))
        # Also the one that a test case would bring back when it is closed.
        self._layout, self._bench_layout = None, None
        self._keep_hidden(set(HIDDEN))
        self._restore_split()
        if self._result_shown:
            left, right = Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea
            for dock, area in ((self.suite_dock, left), (self.signal_dock, left), (self.inspector_dock, right)):
                dock.setFloating(False)
                self.addDockWidget(area, dock)
                dock.show()
            self.splitDockWidget(self.suite_dock, self.signal_dock, Qt.Orientation.Vertical)
            self._show_panels()
            if not self.editing:
                self.layout().activate()
                self._size_docks()
        self.settings.sync()

    def _restore_window(self):
        geometry = self.settings.value('window/geometry')
        layout = self.settings.value('studio/layout_4')
        if isinstance(geometry, QByteArray):
            self.restoreGeometry(geometry)
            self._keep_on_screen()
        if isinstance(layout, QByteArray):
            self._layout = layout

    def closeEvent(self, event):
        # Taken before the test case closes, whose docks come back with a size that is not theirs yet.
        layout = self._dock_layout()
        if not self._close_editor():
            event.ignore()
            return
        if self.engine.running:
            self.engine.stop()
            self.engine.process and self.engine.process.waitForFinished(10000)
        if self.isVisible():
            self.settings.setValue('window/geometry', self.saveGeometry())
            if layout is not None:
                self.settings.setValue('studio/layout_4', layout)
            if self.scope.isVisible():
                self.settings.setValue('studio/changes_split', json.dumps(self.scope.splitter.sizes()))
            self.save_state()
        self.suite.forget()
        self.settings.sync()
        super().closeEvent(event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.check_outdated()
            self.suite.rescan()
            if self.project is None:
                self.start.set_recent(self.recent_projects(), self.last_run)

    # -- drop -------------------------------------------------------------------------

    def _accept_drops(self):
        """Take dropped files on the whole window, also over widgets that accept drops of their own."""
        self.setAcceptDrops(True)
        self.dropped.connect(self.open_dropped, Qt.ConnectionType.QueuedConnection)
        for widget in [self, *self.findChildren(QWidget)]:
            if widget.acceptDrops():
                widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        kind = event.type()
        if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop) and event.mimeData().hasUrls():
            if self.engine.running or QApplication.activeModalWidget() is not None:
                event.ignore()
            else:
                event.acceptProposedAction()
                if kind == QEvent.Type.Drop:
                    self.dropped.emit([url.toLocalFile() for url in event.mimeData().urls()])
            return True
        return super().eventFilter(watched, event)

    def open_dropped(self, paths):
        """Do with a dropped path what its kind asks for."""
        if self.engine.running:
            return
        if len(paths) != 1 or not paths[0]:
            self.message(f'Drop one item at a time: {DROPS}.')
            return
        path = Path(paths[0])
        try:
            kind = drop_kind(path)
        except ValueError as exc:
            self.message(str(exc))
            return
        if kind == 'project':
            self.open_project(path)
        elif kind == 'folder':
            self.new_project(path)
        elif kind is None:
            self.message(f'{path.name} cannot be used here; drop {DROPS}.')
        elif self.project is None:
            self.message(f'Open a project first, then drop {path.name} again.')
        elif kind == 'log':
            self.new_log_scenario(path)
        else:
            self.add_scenario(path)

    # -- scenarios --------------------------------------------------------------------

    def fill_scenarios(self, chosen=''):
        """List the scenarios of the project and select one, or the first one if there is no such."""
        self.scenario_paths, self._scenario = [], None
        if self.project is not None:
            self.scenario_paths = find_scenarios(self.project, self.data, self.extra_scenarios)
            path = Path(chosen) if chosen else None
            known = path in self.scenario_paths or self.suite.test_of(path) is not None
            self._scenario = path if known else next(iter(self.scenario_paths), None)
        self.suite.set_files(self.scenario_paths)
        self._show_names()

    def scenario(self):
        return self._scenario

    def _show_names(self):
        """The project and the scenario in the toolbar, and the scenario in the list."""
        name = project_title(self.project) if self.project else 'Project'
        self.project_button.setText(f'{self.project_button.fontMetrics().elidedText(name, Qt.TextElideMode.ElideMiddle, PROJECT_WIDTH)} \u25be')
        self.project_button.setToolTip('Recent projects, open, new from codegen folder'
                                       + (f'\n{self.project}' if self.project else ''))
        text = self._scenario.name if self._scenario else ''
        self.scenario_label.set_text(text)
        self.scenario_label.setToolTip(str(self._scenario or ''))
        self.scenario_label.setFixedWidth(min(self.scenario_label.fontMetrics().horizontalAdvance(text) + 4,
                                              SCENARIO_WIDTH))
        self.suite.mark(self._scenario)

    def add_scenario(self, path):
        """Offer a scenario file in the list and select it."""
        path = str(Path(path).resolve())
        if path not in self.extra_scenarios:
            self.extra_scenarios.append(path)
        if not self.leave_editor(path):
            self.fill_scenarios(str(self.scenario() or ''))
            return
        self.fill_scenarios(path)
        self._scenario_changed()

    def browse_scenario(self):
        path = self.ask_file('Choose a scenario', str(self.project.parent), 'Scenarios (*.csv *.json);;All files (*)')
        if path:
            self.add_scenario(path)

    def _scenario_changed(self):
        if self.scenario() is None:
            return
        if self.run_data is None and self.error is None and not self.engine.running:
            self._show_idle()
        else:
            self.check_outdated()
        self.enable()

    # -- running ----------------------------------------------------------------------

    def _available(self, action, reason):
        """Enable an action, or disable it and say why in its tooltip."""
        action.setEnabled(reason is None)
        action.setToolTip(self._tips[action] if reason is None else f'{self._tips[action]}\nNot available: {reason}.')

    def _fill_more_menu(self):
        """Only what the scenario can do is offered at the top."""
        menu = self.more_button.menu()
        offered = (self.act_edit_log, self.act_convert, self.act_view_test, self.act_edit_test, self.act_export_test)
        for action in offered:
            menu.removeAction(action)
        for action in offered:
            if action.isEnabled():
                menu.insertAction(self._more_line, action)

    def _offer_runs(self):
        """With a folder of tests Run is split: its arrow names which run of the folder is meant."""
        split = self.suite.folder is not None and not self.engine.running
        if split and not self.run_menu.actions():
            self.run_menu.addActions([self.act_run, self.act_suite_run, self.act_suite_bad, self.act_suite_accept])
        if (self.run_button.menu() is not None) == split:
            return
        self.run_button.setMenu(self.run_menu if split else None)
        self.run_button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup if split
                                     else QToolButton.ToolButtonPopupMode.DelayedPopup)
        self.run_button.style().unpolish(self.run_button)
        self.run_button.style().polish(self.run_button)

    def _show_status(self):
        state = 'Running' if self.engine.running else \
            'Cannot run here' if self.project is not None and legacy(self.data) else 'Ready' if self.verdict.state in ('NO PROJECT', 'NOT RUN') \
            else self.verdict.state
        self.status.show_status(state, self.run_data, self.scope.cursor)

    def enable(self):
        # The verdict, the list and the page before a run name the scenario; here it is only named when another one than
        # that of the result is chosen.
        self.scenario_action.setVisible(self._result_shown and self._scenario is not None
                                        and self._scenario.name != self.verdict.scenario.full)
        running, project = self.engine.running, self.project is not None
        busy = BUSY if running else None
        closed = None if project else 'open a project first'
        no_scenario = None if not project or self.scenario() else 'the project has no scenario'
        for action in (self.act_open, self.act_new):
            self._available(action, busy)
        for action in (self.act_log, self.act_test, self.act_settings, self.act_compare):
            self._available(action, closed or busy)
        unsupported = 'a legacy manifest runs on the command line only' if project and legacy(self.data) else None
        self._available(self.act_run, closed or busy or unsupported or (None if self.editing else no_scenario))
        self._available(self.act_save, closed or busy or unsupported or no_scenario)
        for action in (self.act_edit_log, self.act_convert):
            self._available(action, closed or busy or no_scenario
                            or (None if is_log_scenario(self.scenario()) else 'the scenario is not a log scenario'))
        self._available(self.act_suite_open, closed or busy)
        no_suite = closed or busy or (None if self.suite.folder else 'choose a test folder first')
        self._available(self.act_suite_run, no_suite or unsupported)
        bad = len(self.suite.not_good())
        self.act_suite_bad.setText(f'Run not good ({bad})' if bad else 'Run not good')
        self._available(self.act_suite_bad, no_suite or unsupported or (None if bad else 'all tests are good'))
        self._available(self.act_suite_next, no_suite or (
            None if any((test.result or test.attempt) and not self.suite.panel.settled(test)
                        for test in self.suite.tests.values()) else 'nothing to look at'))
        self._available(self.act_suite_close, no_suite)
        self._available(self.act_suite_accept, no_suite or unsupported or (
            None if self.suite.tests else 'the test folder is empty'))
        # Run all is not offered without a folder; its key asks for one.
        self.folder_key.setEnabled(project and not (running or unsupported or self.suite.folder))
        self._available(self.act_suite_report, no_suite or (
            None if self.suite.report else 'a report needs a complete run of all tests, and none of them alone after it'))
        self._available(self.act_edit_test, closed or busy or no_scenario
                        or (None if is_test_case(self.scenario()) else 'the scenario is not a test case'))
        for action in (self.act_view_test, self.act_export_test):
            # They read the file and nothing else, so a run does not matter.
            self._available(action, None if self.editing else closed or no_scenario
                            or (None if is_test_case(self.scenario()) else 'the scenario is not a test case'))
        self.compare_button.setEnabled(not (closed or busy))
        self._show_comparison()
        where = f'\nBaseline folder: {self.baseline_folder}' if self.comparing and project else ''
        if self.plot_only and project:
            where += f'\nDisplay mode: plot only. Runs still compare with {self._comparison_text()}.'
        self.compare_button.setToolTip(self.act_compare.toolTip() + where)
        self._available(self.act_plot_only, closed or busy)
        self._available(self.act_stop, None if running else 'no run is active')
        action, other = (self.act_stop, self.act_run) if running else (self.act_run, self.act_stop)
        # A button that holds a second action would offer it in a menu.
        self.run_button.removeAction(other)
        # Green is for Run alone; Stop looks as other buttons do.
        self.run_button.role = 'header_text' if running else 'run_text'
        if self.run_button.property('run') == running:
            self.run_button.setProperty('run', not running)
            self.run_button.style().unpolish(self.run_button)
            self.run_button.style().polish(self.run_button)
        self.run_button.setDefaultAction(action)
        self._offer_runs()
        self._available(self.act_browse, closed or busy)
        no_result = None if self.run_data is not None else 'run a scenario first'
        empty = no_result or (None if self.scope.shown_columns() else 'no signal is in the scope')
        for action in (self.act_csv, self.act_png):
            self._available(action, empty)
        self._available(self.act_next, no_result or (None if self._differences else
                        'the comparison is hidden (plot only)' if self.plot_only else 'nothing differs'))
        blocked = busy or ('the result is outdated; press F5 to run again first' if self.outdated else None)
        self.inspector.set_blocked(blocked)
        name, text = self.inspector.debug_target()
        self.act_debug.setEnabled(self.run_data is not None and blocked is None and name is not None)
        if no_result or blocked:
            self.act_debug.setToolTip(f'Debug here (F9): {no_result or blocked}')
        else:
            self.act_debug.setToolTip(f'Stop in VS Code where {text}, at the cursor or the last time before it (F9)'
                                      if name else f'Debug here (F9): {text}')
        self._update_ready()
        self._offer_workspace()
        self._show_status()
        self._show_workspace_status()

    def run(self, save_baseline=None):
        if (self.engine.running or self.project is None or legacy(self.data) or not self.save_edited()
                or self.scenario() is None):
            return False
        scenario = self.scenario()
        if save_baseline is None and self._baseline_is_missing():
            # Said before the run, which could only end with an error.
            if not self.confirm(f'{self._folder_name(self.baseline_folder)} holds no baseline of {scenario.name}, so '
                                'this run cannot be compared with it.', 'Compare with nothing and run'):
                return False
            self.compare_with(None)
        self.save_state()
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
        below = self._below(scenario)
        baseline = Path(self.baseline_folder, below) if self.comparing and not save_baseline else None
        arguments = run_arguments(self.project, scenario, result, self.run_settings, baseline=baseline,
                                  save_baseline=save_baseline and Path(save_baseline, below))
        pending = {'scenario': scenario, 'result': result, 'settings': self.settings_key(),
                   'baseline': baseline and str(baseline)}
        if save_baseline:
            pending['save'], pending['save_folder'] = self._baseline_file(save_baseline, scenario), Path(save_baseline)
        self.start_engine(arguments, pending)
        return True

    def start_engine(self, arguments, pending):
        """Start a run; pending says what it is for."""
        self.scope.playback.pause()
        self.output.clear()
        self.build_log.clear()
        self._errors, self._record_problem = [], None
        self.output.append_output('> sil.py ' + ' '.join(f'"{a}"' if ' ' in str(a) else str(a) for a in arguments)
                                  + '\n')
        self.pending, self.error = pending, None
        if 'result' in pending:
            # What the run says is on the other screen; the test case waits behind it.
            self.show_result_screen()
        self._phase, self._started = run_phase(''), time.monotonic()
        self.engine.start(arguments)
        # A shown result stays on the screen; its bar says that a run is active.
        if self.run_data is None:
            self.ready.show_running()
            self._show_screen(self.ready)
        self._show_progress()
        self.progress_timer.start()
        self.enable()

    def _show_progress(self):
        if not self.pending or not {'result', 'suite'} & self.pending.keys():
            return
        elapsed = elapsed_text(time.monotonic() - self._started)
        if 'suite' in self.pending:
            # The first test may be long after the build.
            elapsed = f'{self.suite.stop_text()}  \u00b7  {elapsed}'
            self.ready.show_progress(self._phase, elapsed)
            self._set_state('RUNNING', self.pending['suite'].name, self.ready.progress.text())
            return
        self.ready.show_progress(self._phase, elapsed)
        self._set_state('RUNNING', self.pending['scenario'].name, self.ready.progress.text())

    # -- debugging --------------------------------------------------------------------

    def debug_here(self, name=None):
        """Build the debug program for name, or for what the inspector shows, at the cursor, then open VS Code."""
        if name is None:
            name, _ = self.inspector.debug_target()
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
        self._set_state('RUNNING', scenario.name, 'Preparing the debug session...')
        self.engine.start(arguments)
        self.enable()
        return True

    def _debug_prepared(self, code, stopped):
        self._show_verdict()
        workspace = debug_workspace(self.project)
        failed = not stopped and (code or not workspace.is_file())
        # An area that the user has closed is opened only for a failure.
        if failed or not self.bottom_dock.isHidden():
            self.open_details('log')
        if stopped:
            self.output.append_output('\nThe debug session was not prepared: stopped.\n')
            return
        if failed:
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

    def settings_key(self):
        return (self.run_settings.warmup_ms, self.run_settings.policy, tuple(self.run_settings.cflags),
                tuple(self.run_settings.tolerances), self.run_settings.time_tolerance_ms)

    def _output(self, text):
        self.output.append_output(text)
        if self.pending and 'suite' in self.pending:
            self.suite.progress()
        if self.pending and {'result', 'suite'} & self.pending.keys() and self._phase != 'replay':
            phase = run_phase(self.engine.output_text())
            if phase != self._phase:
                self._phase = phase
                self._show_progress()

    def _finished(self, code, stopped):
        self.progress_timer.stop()
        pending, self.pending = self.pending, None
        if {'result', 'suite'} & pending.keys():
            self._show_build_log()
        saved = pending.get('save')
        if saved is not None and saved.is_file():
            # Saving compares with nothing; the folder is offered for the next comparison.
            self.baseline_folder, self.comparing = str(pending['save_folder']), False
            self._remember_folder(pending['save_folder'])
            self.save_state()
            pending['saved'] = saved
        if 'debug' in pending:
            self._debug_prepared(code, stopped)
        elif 'convert' in pending:
            self._log_converted(pending['convert'], code, stopped)
        elif 'suite' in pending:
            if stopped:
                self.output.append_output('\nThe run was stopped.\n')
            try:
                self.suite.finished(stopped)
            except Exception as exc:  # as below: the window must not stay at RUNNING
                self.output.append_output(f'\n{traceback.format_exc()}')
                self.show_error(pending['suite'], f'The results cannot be shown: {type(exc).__name__}: {exc}')
        elif stopped:
            self.output.append_output('\nThe run was stopped.\n')
            if self.run_data is None:
                self._show_idle()
                self.ready.show_stopped()
                self._set_state('STOPPED', pending['scenario'].name, 'The run was stopped before it ended.',
                                self._run_again())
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
            if run is not None and run.metadata['scenario']['name'] != pending['scenario'].name:
                problem = f'The result belongs to the scenario {run.metadata["scenario"]["name"]}; run again.'
                run = None
            if run is not None and EXIT_CODES[run.verdict] != code:
                problem = f'The engine ended with code {code} although the result says {run.verdict}; see Output.'
                run = None
            if run is not None:
                # Before the folder of tests takes the file away.
                self._record_result(pending, run)
                kept = self.suite.adopt(pending['scenario'], run, pending['result'])
                if kept is not None:
                    pending['file'] = kept
            try:
                # All of it is in memory now.
                pending['result'].unlink(missing_ok=True)
            except OSError:
                pass
            if run is not None:
                self._keep_last_run(f'{run.verdict}: {pending["scenario"].name}', f'Run of {pending["scenario"].name}, '
                                    'plot only' if run.verdict in COMPARED else None)
                try:
                    self.show_run(run, pending)
                    if self.case_editor is not None and self.case_editor.path == pending['scenario']:
                        self.case_editor.show_result(self._shown_run(run))
                        self._show_step(look=False)
                except Exception as exc:  # whatever it is, the window must not stay at RUNNING
                    self.output.append_output(f'\n{traceback.format_exc()}')
                    run, problem = None, f'The result cannot be shown: {type(exc).__name__}: {exc}'
                    # At once: whatever follows, the run has ended.
                    self._set_state('ERROR', pending['scenario'].name, problem)
            if run is None:
                detail = self.show_error(pending['scenario'], problem)
                self.suite.fail(pending['scenario'], {'problem': problem, 'output': self.output.toPlainText(),
                                                      'headline': self.error, 'detail': detail})
            elif 'save' in pending and run.verdict == 'FAIL' and 'saved' not in pending:
                self.message('No baseline was saved, because the run failed: it would hold the fault.')
            if run is not None and run.verdict == 'ERROR':
                # An error of the simulation, unlike a failed test, is brought up; the stored choice stays.
                self._open_details = 'problems'
                self._apply_details()
        # A test that was clicked meanwhile was not selected.
        self.suite.mark(self.scenario())
        self.enable()
        self.run_finished.emit()

    def _show_build_log(self):
        """What the output says before the replay started."""
        output = self.output.toPlainText()
        replay = REPLAY_STARTED.search(output)
        self.build_log.setPlainText(output[:replay.start()] if replay else output)

    def show_error(self, scenario, problem=None):
        headline, lines = error_summary(self.output.toPlainText())
        headline = problem or headline
        self.run_data, self.watch, self.run_context, self.outdated = None, None, None, []
        self.error = headline
        self._clear_views()
        line = lines[0].split(' [')[0] if lines else None
        locations = [] if problem else error_locations(lines) or error_locations([headline])
        location = locations[0] if locations else None
        found = None if problem or location or scenario.is_dir() else scenario_problems(self.output.toPlainText())
        if location is not None:
            # A relative path of a message means the project folder.
            file = find_file(location.file, self.project.parent)
            location = replace(location, file=str(file)) if file else None
        note = f'The run of {scenario.name} did not produce a result.'
        tip = None
        if found:
            headline = found[0]
            self.error = headline
            if is_log_scenario(scenario):
                step = 'Edit log scenario...', 'Replace a wrong log, DBC or definitions file', self.edit_log_scenario
            elif is_test_case(scenario):
                step = 'Edit test case...', 'Correct the marked cells', self.edit_test_case
            else:
                step = 'Open scenario', f'Open {scenario}', lambda: self.open_scenario(scenario)
        elif location is None:
            step = ('Show log', 'Go to the message in the output', lambda: self.show_log(line))
            if headline.endswith(TOOLS_ADVICE):
                headline = headline.removesuffix(TOOLS_ADVICE).strip()
                note += f' {TOOLS_ADVICE}'
        else:
            headline, tip = location.short, f'{location.place}\n{location.message}'
            if len(locations) > 1:
                headline = f'{len(locations)} errors, first: {headline}'
            step = ('Open file', f'Open {location.file} at line {location.line}',
                    lambda: self.open_location(location))
            note += ' The output below stands at the line of the error.'
        go = (lambda: self.open_location(location)) if location is not None else (lambda: self.show_log(line))
        self._errors, self._failed_scenario = [(f'{scenario.name}: {self.error}', go)], scenario
        self._set_state('ERROR', scenario.name, headline, step, tip=tip)
        self._show_screen(self.ready)
        self.ready.show_error(note, self.output.toPlainText(), line, found[1] if found else ())
        self.tabs.setCurrentWidget(self.output)
        if line is not None:
            self.output.show_line(line)
        # The first problem of the scenario, which the headline may only count.
        return ' '.join(filter(None, found[1][0][:2])) if found and found[1] else ''

    # -- a folder of tests --------------------------------------------------------------

    def choose_suite(self):
        start = self.suite.folder or self.project.parent
        folder = self.ask_folder('Folder with test cases and scenarios', str(start))
        if folder and self.suite.open(folder):
            self.save_state()
            return True
        return False

    def choose_suite_and_run(self):
        """Ctrl+F5 before there is a folder of tests. Cancel leaves everything as it is."""
        if self.choose_suite():
            self.suite.run()

    def show_attempt(self, path, attempt):
        """Show again what the last run of a test said, which gave no result."""
        self.output.clear()
        self.output.append_output(attempt['output'])
        self.show_error(path, attempt['problem'])
        self.enable()

    def clear_unrun_result(self):
        """A folder that was just opened has not run: what a single run of one of its tests left on the screen goes."""
        if self.run_data is not None:
            shown = self.run_context['scenario']
        else:
            shown = self.scenario() if self.error is not None else None
        if shown is None or self.suite.test_of(shown) is None:
            return
        self._keep_view()
        self.run_data, self.watch, self.run_context, self.outdated, self.error = None, None, None, [], None
        self._clear_views()
        self._show_idle()
        self.enable()

    def show_lists(self):
        """The list of tests stays on every screen of a project, because a test without a result has none of its own."""
        self._show_panels()
        if self.project is not None and not self._result_shown:
            width = LIST_WIDTH if self.suite.folder is None else SUITE_WIDTH
            self.resizeDocks([self.suite_dock], [width], Qt.Orientation.Horizontal)

    def choose_scenario(self, path):
        """Select a test or a scenario of the list."""
        if self.scenario() != path:
            self.fill_scenarios(path)

    def scenario_chosen(self):
        """After choose_scenario for a test without a result: as if it was selected in the list of scenarios."""
        if self.error is not None:
            self.error = None
            self._show_idle()
        self._scenario_changed()

    def show_problem(self, path, verdict, lines):
        """Show a test that has no values to look at, with what the engine said about it."""
        self.run_data, self.watch, self.run_context, self.outdated = None, None, None, []
        self._clear_views()
        self.error = lines[0] if lines else verdict
        if is_test_case(path):
            step = 'Edit test case...', 'Correct the marked cells', self.edit_test_case
        else:
            step = 'Open the file', f'Open {path}', lambda: self.open_scenario(path)
        if not self.engine.running:
            self._set_state(verdict, path.name, self.error, step, tip='\n'.join(lines))
        self._show_screen(self.ready)
        self.ready.show_error(f'{path.name} has no values to look at.', '\n'.join(lines))
        self.enable()

    def show_stopped(self, folder):
        """The run of a folder was stopped before its first test ended."""
        if self.run_data is None:
            self._show_idle()
            self.ready.show_stopped()
            self._set_state('STOPPED', folder.name, 'The run was stopped before a test ended.')
        else:
            self.check_outdated()
            self._show_verdict()

    def take_view(self):
        """The lanes, time range and cursor of the shown result."""
        self._keep_view()
        return self.view_state

    def set_view(self, view):
        """What the next result is shown with; None lets it choose its own signals."""
        self.inspector.set_run(None)
        self.run_data = None
        self.view_state = view or {'lanes': None, 'range': None, 'cursor': 0}

    def save_report(self):
        target = self.ask_save('Save the report to', str(self.project.parent / f'{self.suite.folder.name}.html'),
                               'Reports (*.html)')
        if not target:
            return
        target = Path(target)
        target = target if target.suffix else target.with_suffix('.html')
        try:
            self.suite.save_report(target)
            self.open_path(target)
        except OSError as exc:
            self.message(f'Cannot save or open the report: {exc}')

    def show_log(self, line=None):
        """Bring the output into view, at a line of it if one is given."""
        if self.center.currentWidget() is self.ready:
            self.ready.show_output()
            log = self.ready.log
        else:
            self.open_details('log')
            log = self.output
        if line is not None:
            log.show_line(line)
        log.setFocus()

    def open_location(self, location):
        """Show a file of a message in VS Code at its line, otherwise with the program that Windows assigned."""
        file = Path(location.file)
        if not file.is_file():
            self.message(f'{file} is not there any more.')
            return
        program = find_vscode()
        try:
            if program is not None:
                open_vscode(program, '-g', location.place)
            else:
                self.open_path(viewable(file))
        except OSError as exc:
            self.message(f'Cannot open {file}: {exc}')

    def open_scenario(self, path):
        try:
            self.open_path(viewable(path))
        except OSError as exc:
            self.message(f'Cannot open {path}: {exc}')

    def open_path(self, path):
        """Hand a folder, or a file that can only be shown, to the program that Windows assigned to it."""
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            raise OSError(f'no program is assigned to {path}')

    def _clear_views(self):
        self.scope.blockSignals(True)
        self.scope.clear()
        self.scope.blockSignals(False)
        self.signals.set_run(None)
        self.inspector.set_run(None)
        self._differences = []
        self.assumptions.set_run(None)
        self.connections.set_run(None)
        self.strip.show_column(None, None)
        self._trim_verdict()
        self.scope.show_changes()
        self._show_detail_buttons()

    def _show_idle(self):
        if self.project is None:
            self.verdict.show_state('NO PROJECT', '', 'Open a project to start.')
            self.start.set_recent(self.recent_projects(), self.last_run)
            self._show_screen(self.start)
            return
        scenario = self.scenario()
        if scenario is None:
            self.verdict.show_state('NOT RUN', '', 'The project has no scenario yet.')
        else:
            self.verdict.show_state('NOT RUN', scenario.name, 'Press Run (F5) to build and replay the scenario.')
        self._show_screen(self.ready)
        self._update_ready()
        self.ready.show_idle(scenario)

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
                               [column for column in written if not column.readers and not column.unread], written, signals):
                if candidates:
                    chosen = candidates[:MARKED_LANES if candidates is not signals else DEFAULT_LANES]
                    break
        return [[column.key] for column in chosen]

    def _keep_view(self):
        if self.run_data is not None:
            # What was only looked at is not part of the view that is stored.
            preview = self.scope.preview
            self.view_state = {'lanes': [lane for lane in self.scope.lane_keys() if preview not in lane],
                               'ranges': [y_range for lane, y_range in zip(self.scope.lane_keys(),
                                                                           self.scope.fixed_ranges())
                                          if preview not in lane],
                               'range': list(self.scope.x_range), 'cursor': self.scope.cursor, 'preview': preview}

    def show_run(self, run, context):
        """Show a result; context tells what it was made with."""
        self.show_result_screen()
        previous = self.inspector.target[1] if self.inspector.column is not None else None
        self.inspector.set_run(None)
        self._keep_view()
        self.run_data, self.error = run, None
        self.run_context, self.view_owner = context, context['scenario']
        # What a saved copy of this result has to match.
        context['sha'] = run.sha
        self.watch = InputWatch(self.project, run.metadata['inputs'])
        self._show_screen(self.scope)
        view = self._fill_views(run)
        self.outdated = []
        self._apply_details()
        first = view.first(MISMATCH) or view.first(CHANGE)
        if first:
            self._bring(first[1].key, first[0])
        else:
            shown = self.scope.shown_columns()
            if previous in run.by_key:
                self.select(previous)
            elif shown:
                self.select(shown[0].key)
        self.check_outdated()
        self._show_verdict()

    def _fill_views(self, run):
        """Give every view the result, with the lanes, time range and cursor of view_state; return what they were
        given."""
        view = self._shown_run(run)
        self.inspector.set_run(None)
        self._differences, self._position = view.differences(), 0
        lanes = self.view_state['lanes']
        known = lanes and any(key in view.by_key for lane in lanes for key in lane)
        x_range = self.view_state['range']
        if x_range and x_range[1] >= view.duration_ms - view.tick_ms and x_range[0] <= 0:
            x_range = None
        self.signals.set_run(view)
        self.assumptions.set_run(view)
        self.connections.set_run(view)
        self.scope.set_run(view, lanes if known or lanes == [] else self.default_lanes(view), x_range,
                           self.view_state['cursor'], self.view_state.get('ranges') if known else None)
        self.inspector.set_run(view)
        self.scope.show_preview(self.view_state.get('preview'))
        self._cursor_changed()
        return view

    def sentence(self, run, offered=None):
        """One sentence that explains the verdict; offered is a folder with a baseline that was not used."""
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
            wanted = run.wanted_text(column, tick, '' if sample.expected is None else
                                     column.enum.get(int(sample.expected), number_text(sample.expected)))
            wanted = f', expected {wanted}' if wanted else ''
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
            if any('judged' in item for item in run.metadata['expected']):
                text = f'All checks of {count} signal{"s" if count != 1 else ""} passed'
            if run.warmup_ms:
                text += f'; ticks before {run.warmup_ms} ms are not judged'
            if baseline.get('verdict') == 'UNCHANGED':
                text += '; same outputs as the baseline'
            return text + '.'
        if run.warmup_ms >= run.duration_ms:
            return 'Nothing was compared: the warm-up covers the whole run.'
        if run.baseline_info:
            return 'Nothing was compared: the baseline holds no output that this run has as well.'
        if offered:
            return 'Nothing was compared: the scenario has no expected values and no baseline was used.'
        return 'Nothing was compared: the scenario has no expected values, and there is no baseline of it yet.'

    def _run_again(self):
        return 'Run again', 'Build if needed and run the scenario (F5)', lambda: self.run()

    def _difference_text(self):
        return f'Next difference ({self._position + 1} of {len(self._differences)})', \
            'Show the next signal that differs (F4)'

    def _next_step(self, run, offered):
        """(text, tooltip, what it does) of the button that a current result offers, or None."""
        if run.verdict in ('FAIL', 'CHANGED'):
            if self._differences:
                return (*self._difference_text(), self.next_difference)
            # Signals that were added or removed have no tick to go to.
        if run.verdict in ('FAIL', 'ERROR'):
            line = 'ERROR' if run.verdict == 'ERROR' else None
            return 'Show log', 'Show the output of the engine', lambda: self.show_log(line)
        if run.verdict != 'NOT CHECKED':
            return None
        if run.warmup_ms >= run.duration_ms:
            if not self.run_settings.warmup_ms:
                return None
            return 'Run settings...', 'The warm-up is one of them (Ctrl+,)', lambda: self.edit_settings()
        if offered:
            return (f'Compare with {self._short_folder_name(offered)}',
                    f'Run again and compare with the baseline in {offered}', lambda: self.compare_with(offered))
        return 'Save as baseline', f'{RECORDS} (Ctrl+B)', lambda: self.save_baseline()

    def _offered_baseline(self, run):
        """A folder with a baseline of the shown scenario that the run did not compare with, or None."""
        if run.verdict != 'NOT CHECKED' or run.baseline_info:
            return None
        try:
            found = find_baselines(self.project, self.run_context['scenario'], self.baseline_folders,
                                   self._below(self.run_context['scenario']))
        except ValueError as exc:
            self.output.append_output(f'\nERROR: {exc}\n')
            return None
        chosen = Path(self.baseline_folder).resolve() if self.baseline_folder else None
        return chosen if chosen in found else found[0] if found else None

    def _show_verdict(self):
        if self.pending and 'suite' in self.pending:
            # The bar tells how far the other tests are.
            return
        run = self.run_data
        name = self.run_context['scenario'].name
        # A result of the history or of a session says when it was made.
        recorded = self.run_context.get('recorded')
        origin = f'Recorded {recorded}. ' if recorded else ''
        proof = f'Result SHA-256 {self.run_context["sha"]}' if recorded and self.run_context.get('sha') else ''
        # Plot only, the outcome of a comparison is not told; errors and missing expected values still are.
        masked = self.plot_only and run.verdict in COMPARED
        if self.outdated:
            failed = self._failed_attempt()
            what = 'result' if masked else f'{run.verdict} result'
            sentence = (f'History: this {what} is from before the last run, which ended with an error: '
                        f'{failed["headline"]}.' if failed else
                        f'This {what} is of an earlier state: {"; ".join(self.outdated)}.')
            sentence = f'{origin}{sentence} Press F5 to run again.'
            self._set_state('OUTDATED', name, sentence, self._run_again(), run.assumptions,
                            f'{sentence}\n{proof}' if proof else None)
            return
        offered = self._offered_baseline(run)
        sentence, tip = (PLOT_SENTENCE if masked else self.sentence(run, offered)), None
        saved = self.run_context.get('saved')
        if saved is not None:
            if run.verdict == 'NOT CHECKED':
                sentence = 'Nothing was compared in this run.'
            sentence = f'Baseline saved in {self._folder_name(saved.parent)}. {sentence}'
            tip = f'{saved}\n{sentence}'
        sentence = origin + sentence
        if proof:
            tip = f'{tip or sentence}\n{proof}'
        self._set_state(PLOT_ONLY if masked else run.verdict, name, sentence,
                        None if masked else self._next_step(run, offered), run.assumptions, tip)

    def _failed_attempt(self):
        """The failed run after that of the shown result, or None."""
        entry = self.suite.entry_of(self.run_context['scenario'])
        # The context keeps it for a result whose test has left the list with its folder.
        return (entry.attempt if entry is not None else None) or self.run_context.get('failed')

    def refresh_verdict(self):
        """Offer what fits now, after the choice of Compare with changed."""
        if self.run_data is not None and not self.engine.running:
            self._show_verdict()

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
        if self.settings_key() != self.run_context['settings']:
            reasons.append('the run settings changed')
        editor = self.case_editor
        if editor is not None and editor.path == self.run_context['scenario'] and editor.document.dirty:
            reasons.append('the test case has changes that are not saved')
        if self._failed_attempt():
            reasons.append('the last run ended with an error')
        if reasons != self.outdated:
            self.outdated = reasons
            self._show_verdict()
            self.enable()

    # -- navigation -------------------------------------------------------------------

    def _cursor_changed(self):
        if self.scope.run_data is None:
            return
        if self.scope.band and self.scope.isAncestorOf(QApplication.focusWidget()):
            # The user moves the cursor in the drawing; the table goes along.
            self.case_editor.show_time(self.scope.run_data.time_ms(self.scope.cursor))
        self.inspector.refresh()
        self.connections.refresh(self.scope.cursor, self.scope.physical)
        self.signals.show_values(self._value_at_cursor)
        self._show_strip()
        self._show_status()

    def _value_at_cursor(self, key):
        """(text, name of a color) of a signal for the list."""
        run, tick, physical = self.scope.run_data, self.scope.cursor, self.scope.physical
        column = run.by_key.get(key) if run is not None else None
        if column is None:
            return '', 'soft'
        sample = run.sample(column, tick)
        if column.kind == 'logged':
            value = converted(column, sample.logged, physical)
        else:
            value = sample.physical if physical else sample.raw
        role = 'bad' if tick in run.marked_ticks(column, MISMATCH) else \
            'change' if tick in run.marked_ticks(column, CHANGE) else 'soft'
        return ('' if value is None else sample.text or number_text(value, 6)), role

    def _lanes_changed(self):
        preview = self.scope.preview
        self.signals.set_checked([column.key for column in self.scope.shown_columns() if column.key != preview],
                                 preview)
        self._cursor_changed()
        self.enable()

    def _toggle_signal(self, key, checked):
        if checked:
            self.scope.add_column(key)
            self._reveal(key)
        else:
            self.scope.remove_column(key)

    def select(self, key):
        """Show a column in the inspector, and with it in the drawing."""
        self.inspector.show_column(key)

    def follow(self, key):
        """A signal that was chosen to be looked at is shown and plotted: in the preview lane, unless it is pinned."""
        self.scope.show_preview(key)
        self._reveal(key)
        self.select(key)

    def _reveal(self, key):
        """Scroll the scope to the lane of a column."""
        lane = self.scope.lane_of(key)
        if lane is not None:
            self.scope.scroll.ensureVisible(0, int(self.scope.lanes[lane].plot.sceneBoundingRect().center().y()), 0,
                                            MIN_LANE_HEIGHT)

    def _show_travelled(self):
        """Back and Forward take the curve along, so that it, the inspector and Debug here agree."""
        if self.inspector.column is not None:
            key = self.inspector.target[1]
            self.scope.show_preview(key)
            self._reveal(key)

    def _inspector_moved(self):
        kind, name = self.inspector.target
        if kind == 'column':
            self.connections.show_column(name)
        else:
            self.connections.show_component(name)
        self.signals.highlight(name if kind == 'column' else None)
        self.scope.set_current(name if kind == 'column' else None)
        self.connections.set_travel(self.inspector.can_travel(-1), self.inspector.can_travel(1))
        self._follow_position()
        self._show_strip()
        self.enable()

    def _follow_position(self):
        """The position of the button is that of the shown signal, or of the difference that was shown last."""
        column = self.inspector.column
        position = next((index for index, (_, other, _) in enumerate(self._differences) if other is column), None)
        if position is None:
            return
        self._position = position
        if self.verdict.state in ('FAIL', 'CHANGED'):
            self.verdict.set_action(self._difference_text())

    def _keep_sections(self, names):
        self.settings.setValue('studio/open_sections', json.dumps(names))
        self.settings.sync()

    def _show_connections(self, key):
        self.select(key)
        self.scope.show_view(CONNECTIONS)

    def _bring(self, key, tick):
        """The signal in the scope and in the inspector, the cursor on the tick and the tick in the middle."""
        self.show_result_screen()
        self.scope.show_preview(key)
        self.scope.set_cursor(tick)
        self.scope.center_on(tick)
        self._reveal(key)
        self.select(key)

    def open_mark(self, key, kind, tick):
        """Go to a difference: the signal in the scope, the cursor on its tick, its writer in the inspector."""
        if self.run_data is None:
            return
        self._bring(key, tick)

    def next_difference(self):
        """Bring the next of the differing signals into view, after the last one the first again."""
        if self.run_data is None or not self._differences:
            return
        self._position = (self._position + 1) % len(self._differences)
        tick, column, _ = self._differences[self._position]
        self._bring(column.key, tick)
        self._follow_position()

    # -- baselines --------------------------------------------------------------------

    def open_compare_menu(self):
        if self.compare_button.isEnabled():
            self.compare_menu.popup(self.compare_button.mapToGlobal(self.compare_button.rect().bottomLeft()))

    def _fill_compare_menu(self):
        menu = self.compare_menu
        menu.clear()
        scenario = self.scenario()

        def choice(text, chosen, tip, folder):
            entry = menu.addAction(text.replace('&', '&&'))
            entry.setCheckable(True)
            entry.setChecked(chosen)
            entry.setToolTip(tip)
            entry.setData(folder)
            entry.triggered.connect(lambda _=False: self.compare_with(folder))

        choice('Nothing', not self.comparing, 'Only the expected values of the scenario are judged', None)
        found, problem = [], None
        if scenario is not None:
            try:
                found = find_baselines(self.project, scenario, self.baseline_folders, self._below(scenario))
            except ValueError as exc:
                problem = str(exc)
        chosen = Path(self.baseline_folder).resolve() if self.comparing else None
        for folder in found:
            name = menu.fontMetrics().elidedText(self._folder_name(folder), Qt.TextElideMode.ElideMiddle, 420)
            choice(name, folder == chosen, str(folder), str(folder))
        if problem:
            menu.addAction(problem).setEnabled(False)
        other = menu.addAction('Other folder...')
        other.setEnabled(scenario is not None)
        other.setToolTip('Choose a folder that holds a baseline' if scenario
                         else 'Not available: the project has no scenario.')
        other.triggered.connect(lambda _=False: self.choose_baseline())
        menu.addSeparator()
        # Not one of the choices above: it changes what is shown, not what a run compares with.
        menu.addAction(self.act_plot_only)
        menu.addSeparator()
        menu.addAction(self.act_save)

    def _remember_folder(self, folder):
        key = os.path.normcase(os.path.abspath(folder))
        self.baseline_folders = [str(folder), *(other for other in self.baseline_folders
                                                if os.path.normcase(os.path.abspath(other)) != key)]

    def set_plot_only(self, on):
        """Plot only, a display mode: results are shown without any comparison. What runs compare with, what the engine
        says and what is recorded or exported as data stay as they are."""
        self.act_plot_only.setChecked(on)
        if on == self.plot_only:
            return
        self._mark_plot_only(on)
        if self.project is not None:
            self.settings.setValue(self._key('plot_only'), 'yes' if on else 'no')
            self.settings.sync()
            self._show_history()
        if self.run_data is not None:
            self._redraw_result()
        self.enable()
        self.refresh_verdict()

    def _mark_plot_only(self, on):
        """The flags of the display mode; whoever calls draws."""
        self.plot_only = on
        self.act_plot_only.setChecked(on)
        self.suite.panel.set_plot_only(on)
        for panel in (self.output, self.build_log, self.ready.log):
            panel.colors.plot_only = on
            panel.colors.rehighlight()

    def _shown_run(self, run):
        """What the views are given of a result: plot only, a copy without anything to compare with."""
        return run.without_comparison() if self.plot_only else run

    def _redraw_result(self):
        """Draw the shown result again in another display mode, with the view, cursors and selection as they are."""
        self._keep_view()
        second, target = self.scope.second, self.inspector.target
        self._fill_views(self.run_data)
        self.scope.set_second(second)
        if target is not None:
            kind, name = target
            if kind == 'column':
                self.select(name)
            else:
                self.inspector.show_component(name)
        if self.case_editor is not None and self.case_editor.result is not None:
            self.case_editor.show_result(self._shown_run(self.run_data))
            self._show_step(look=False)

    def compare_with(self, folder):
        """Compare runs with the baseline in a folder and run with that choice, or with nothing for None."""
        if self.engine.running or self.project is None:
            return False
        if folder is not None and not self.save_edited():
            return False
        self.comparing = folder is not None
        if folder is not None:
            self.baseline_folder = str(folder)
            self._remember_folder(folder)
        self.save_state()
        self.enable()
        if folder is None:
            self.refresh_verdict()
            return True
        return self.run()

    def use_baseline(self, folder):
        """Compare the next runs with the baselines of a folder; nothing runs now."""
        self.baseline_folder, self.comparing = str(folder), True
        self._remember_folder(folder)
        self.save_state()
        self.enable()

    def choose_baseline(self):
        if self.project is None or self.engine.running or not self.save_edited() or self.scenario() is None:
            return False
        folder = self.ask_folder('Folder with the baseline to compare with',
                                 self.baseline_folder or str(self.project.parent))
        if not folder:
            return False
        if not self._baseline_file(folder, self.scenario()).is_file():
            self.message(f'{folder} holds no baseline of {self.scenario().name}.')
            return False
        return self.compare_with(folder)

    def save_baseline(self):
        """Run again and record the outputs as the baseline of the scenario, next to the project if possible."""
        if self.engine.running or self.project is None or not self.save_edited() or self.scenario() is None:
            return False
        scenario = self.scenario()
        self.check_outdated()
        if (self.run_data is not None and not self.outdated and self.run_data.verdict == 'FAIL'
                and self.run_context['scenario'] == scenario):
            self.message(f'No baseline was saved: the expected values of {scenario.name} fail, and the engine records '
                         'no baseline of a failed run, which would hold the fault. Correct the code or the scenario '
                         'and run again first.')
            return False
        folder = default_baseline_folder(self.project)
        while True:
            if self._baseline_file(folder, scenario).exists():
                why = f'{baseline_file(folder, scenario).name} is there already and is never replaced'
            elif not writable_folder(folder):
                why = f'nothing can be written to {folder}'
            else:
                break
            chosen = self.ask_folder(f'Choose another folder for the baseline: {why}',
                                     str(folder if folder.is_dir() else self.project.parent))
            if not chosen:
                return False
            folder = Path(chosen)
        return self.run(save_baseline=str(folder))

    # -- export -----------------------------------------------------------------------

    def export_csv(self):
        if not self.scope.shown_columns():
            return
        # Taken before the dialog: a run may end while it is open.
        run, columns, physical = self.run_data, self.scope.shown_columns(), self.scope.physical
        path = self.ask_save('Export the visible signals', str(self.project.parent / 'signals.csv'),
                             'CSV files (*.csv)')
        if path:
            try:
                replace_file(path, lambda target: export_csv(run, columns, target, physical))
            except OSError as exc:
                self.message(f'Cannot write {path}: {exc}')

    def export_png(self):
        if not self.scope.shown_columns():
            return
        picture = self.scope.paper_image()
        path = self.ask_save('Export the scope', str(self.project.parent / 'scope.png'), 'PNG pictures (*.png)')

        def write(target):
            if not picture.save(str(target), 'PNG'):
                raise OSError('the picture could not be written')

        if path:
            try:
                replace_file(path, write)
            except OSError as exc:
                self.message(f'Cannot write {path}: {exc}')

    # -- dialogs ----------------------------------------------------------------------

    def new_project(self, root=None):
        from studio.dialogs import NewProjectDialog

        dialog = NewProjectDialog(self, root)
        dialog.exec()
        # The project is written before its schedule is shown, so closing the dialog there keeps it.
        if dialog.created:
            self.open_project(dialog.created, fresh=True)

    def new_log_scenario(self, log=None):
        from studio.dialogs import LogScenarioDialog

        if self.project is None:
            return
        dialog = LogScenarioDialog(self.project, self, log, self._log_inputs(), cflags=self.run_settings.cflags)
        if dialog.exec() and dialog.created:
            self._keep_log_inputs(dialog)
            self.add_scenario(dialog.created)

    def new_test_case(self):
        self._open_editor(None)

    def edit_test_case(self):
        if self.scenario() is not None:
            self._open_editor(self.scenario())

    def _read_test_case(self):
        """(name, content) of the test case in front of the user, with what is not saved yet; None if it cannot be read."""
        if self.case_editor is not None:
            editor = self.case_editor
            return (editor.path.name if editor.path else 'New test case'), editor.document.spec()
        path = self.scenario()
        if path is None:
            return None
        try:
            return path.name, read_case(path.read_bytes())
        except (OSError, ValueError) as exc:
            self.message(f'{path.name} cannot be shown as a table: {exc}. Correct it in a text editor.')
            return None

    def view_test_case(self):
        """Show the steps in words, in a window that may stay open beside the result."""
        from studio.case_view import CaseView

        found = self._read_test_case()
        if found is None:
            return
        view = CaseView(*found, self)
        view.export_wanted.connect(lambda: self._write_case(*found))
        view.show()

    def export_test_case(self):
        found = self._read_test_case()
        if found is not None:
            self._write_case(*found)

    def _write_case(self, name, spec):
        """Write a test case to another file, in the form that it does not have yet unless the user chooses otherwise."""
        folder = (self.scenario() or self.project).parent
        other = '.json' if Path(name).suffix.lower() == '.csv' else '.csv'
        kinds = [f'{title} (*{suffix})' for title, suffix in (('CSV test cases', '.csv'), ('JSON test cases', '.json'))]
        chosen = self.ask_save('Export the test case', str(free_name(folder / f'{Path(name).stem}{other}')),
                               ';;'.join(kinds if other == '.csv' else kinds[::-1]))
        if not chosen:
            return
        path = Path(chosen)
        if path.suffix.lower() not in ('.json', '.csv'):
            path = path.with_name(path.name + other)
        try:
            data = case_bytes(spec, path)
            replace_file(path, lambda target: Path(target).write_bytes(data))
        except (OSError, ValueError) as exc:
            self.message(f'Cannot write {path}: {exc}')

    def convert_log(self):
        """Write the inputs of the log scenario as a test case and open it."""
        scenario = self.scenario()
        if self.engine.running or scenario is None or not is_log_scenario(scenario):
            return False
        chosen = self.ask_save('Write the test case to', str(free_name(scenario.with_name(f'{scenario.stem}-test.json'))),
                               'Test cases (*.json)')
        if not chosen:
            return False
        target = Path(chosen).resolve()
        if target.suffix.lower() != '.json':
            target = target.with_name(f'{target.name}.json')
        if target.exists():
            self.message(f'{target.name} exists already and is never replaced; choose another name.')
            return False
        arguments = convert_arguments(self.project, scenario, target, self.run_settings.cflags)
        self.output.append_output('\n> sil.py ' + ' '.join(f'"{a}"' if ' ' in str(a) else str(a) for a in arguments)
                                  + '\n')
        self.pending = {'convert': target, 'scenario': scenario}
        self._set_state('RUNNING', scenario.name, 'Reading the log and writing the test case...')
        self.engine.start(arguments)
        self.enable()
        return True

    def _log_converted(self, target, code, stopped):
        if self.run_data is None:
            self.error = None
            self._show_idle()
        else:
            self._show_verdict()
        if stopped:
            # The file did not exist before, so whatever is there now is an unfinished part of this one.
            target.unlink(missing_ok=True)
            self.output.append_output('\nThe test case was not written: stopped.\n')
            return
        # What was held, limited or skipped in the log is said there, and nowhere in the test case.
        self.open_details('log')
        if code or not target.is_file():
            self.message(f'Cannot write the test case.\n\n{error_summary(self.engine.output_text())[0]}')
            return
        self.add_scenario(target)
        self._open_editor(target)

    def _open_editor(self, path):
        from studio.case_editor import CaseEditor

        if self.project is None:
            return
        editor = self.case_editor
        if editor is not None and editor.path == path:
            self.show_editor()
            return
        if not self._close_editor():
            return
        try:
            editor = CaseEditor(self.project, path, self, self.run_settings.cflags)
        except ValueError as exc:
            self.message(str(exc))
            return
        editor.message = self.message
        editor.folder = self.suite.folder or default_test_folder(self.project)
        editor.saved.connect(self._case_saved)
        editor.run_requested.connect(self._run_case)
        editor.dirty_changed.connect(self.check_outdated)
        editor.step_chosen.connect(self._show_step)
        editor.closed.connect(self._editor_closed)
        self.case_editor = editor
        editor.hide()
        self.bench.layout().addWidget(editor)
        context = self.run_context
        if self.run_data is not None and context and context.get('scenario') == path and not self.outdated:
            editor.show_result(self._shown_run(self.run_data))
        self.show_editor()

    def show_editor(self):
        """Bring the open test case to the front, at the step that holds at the cursor of its result."""
        editor = self.case_editor
        if editor is None:
            return
        if not self._editor_front:
            layout = self._dock_layout() if self._result_shown else None
            self._editor_front = True
            if self._result_shown:
                self._hide_docks(layout)
            self.scope.playback.pause()
            self.center.hide()
            editor.show()
            if self.run_data is not None and self.run_context.get('scenario') == editor.path:
                editor.show_time(self.run_data.time_ms(self.scope.cursor))
        editor.view.setFocus()
        self.enable()

    def show_result_screen(self):
        """Bring the result to the front. An open test case stays as it is, also with changes that are not saved."""
        if not self._editor_front:
            return
        self._editor_front = False
        # Its width would leave no room for the docks, so the window has to know at once that it is gone.
        self.case_editor.hide()
        self.center.show()
        QApplication.sendPostedEvents(self.bench, QEvent.Type.LayoutRequest)
        self.layout().activate()
        if self._result_shown:
            layout, self._bench_layout = self._bench_layout or self._layout, None
            if layout is not None:
                self.restoreState(layout)
            self.show_lists()
            self._apply_details()
            if layout is None:
                self.layout().activate()
                self._size_docks()
            self.scope.setFocus()
        self.enable()

    def _close_editor(self):
        """Close the test case; whether the user let it."""
        return self.case_editor is None or self.case_editor.close()

    def leave_editor(self, path):
        """Before another scenario is shown: close the test case that is edited; whether the user let it."""
        editor = self.case_editor
        same = editor is not None and editor.path is not None and editor.path.resolve() == Path(path).resolve()
        return same or self._close_editor()

    def _leave_other_editor(self):
        """Whoever looks at a result means its scenario, not another test case that is still open behind it: that one is
        closed, if the user lets it."""
        editor = self.case_editor
        return editor is None or self.editing or editor.path == self.scenario() or self._close_editor()

    def save_edited(self):
        """Before a run or a baseline: they take the test case as it is shown; whether it could be saved."""
        if not self._leave_other_editor():
            return False
        if self.case_editor is None:
            return True
        if not self.case_editor.ready_to_run():
            # Its marked cell has to be seen.
            self.show_editor()
            return False
        if self.scenario() != self.case_editor.path:
            self.add_scenario(self.case_editor.path)
        return True

    def _editor_closed(self):
        self.show_result_screen()
        editor, self.case_editor = self.case_editor, None
        editor.hide()
        self.bench.layout().removeWidget(editor)
        editor.deleteLater()
        self.scope.set_band()
        self.check_outdated()
        self.enable()

    def _show_step(self, look=True):
        """Shade the current step of the test case in its result, and look at its time or at its failure."""
        run, place = self.run_data, self.case_editor.place()
        if run is None or place is None or self.run_context.get('scenario') != self.case_editor.path:
            self.scope.set_band()
            return
        start, end, time = place
        self.scope.set_band(start, run.duration_ms if end is None else end)
        if look and not self.scope.isAncestorOf(QApplication.focusWidget()):
            tick = run.tick_at(time)
            # Every view would show the same values again.
            if tick != self.scope.cursor:
                self.scope.set_cursor(tick)

    def _run_pressed(self):
        """Run what is in front of the user: the test case that is edited, saved before, or else the selected one."""
        if not self._leave_other_editor():
            return
        if self.case_editor is not None:
            if not self.editing and not self.save_edited():
                return
            self.case_editor.run_button.click()
        else:
            self.run()

    def _case_saved(self, path):
        if self.engine.running:
            # The list is locked while a run is active; the file is offered as soon as it is free.
            self.extra_scenarios = list(dict.fromkeys([*self.extra_scenarios, str(path)]))
        elif self.scenario() != path:
            self.add_scenario(path)
        elif self.run_data is None:
            self.error = None
            self._show_idle()
        else:
            self.check_outdated()
        if self.suite.folder is None and not self.engine.running and path.parent == default_test_folder(self.project):
            # The first test of a project makes its folder of tests.
            self.suite.open(path.parent, quiet=True)
        self.suite.rescan()
        self.enable()

    def _run_case(self, path):
        if self.engine.running:
            self.message(f'The test case is saved. {BUSY[0].upper()}{BUSY[1:]}.')
            return
        if self.scenario() != path:
            self.add_scenario(path)
        self.run()

    def edit_log_scenario(self):
        from studio.dialogs import LogScenarioDialog

        try:
            dialog = LogScenarioDialog(self.project, self, scenario=self.scenario(), cflags=self.run_settings.cflags)
        except ValueError as exc:
            self.message(str(exc))
            return
        if dialog.exec() and dialog.created:
            self._keep_log_inputs(dialog)
            if self.run_data is None:
                # The message of the last run is about the files that were just replaced.
                self.error = None
                self._show_idle()
            else:
                self.check_outdated()
            self.enable()

    def _keep_log_inputs(self, dialog):
        self.settings.setValue(self._key('log_inputs'), json.dumps(dialog.inputs()))
        self.settings.sync()

    def _log_inputs(self):
        """What the last log scenario of the project used, to be proposed for the next one."""
        try:
            stored = json.loads(self.settings.value(self._key('log_inputs'), '') or 'null')
        except (TypeError, ValueError):
            stored = None
        if valid_log_inputs(stored):
            return stored
        return newest_log_inputs([str(path) for path in self.scenario_paths])

    def edit_settings(self):
        from studio.dialogs import RunSettingsDialog

        if self.project is None:
            return
        dialog = RunSettingsDialog(self.run_settings, self)
        if dialog.exec():
            self.run_settings = dialog.settings()
            self.save_state()
            self.check_outdated()
            self.suite.check()
            self.enable()

    def command_groups(self):
        """[(title, [action, ...]), ...] of what Ctrl+K offers, those of the look included."""
        groups = [
            ('Run and find', [self.act_run, self.act_stop, self.act_next, self.act_debug, self.act_save,
                              self.act_compare, self.act_plot_only, self.act_settings, self.act_config]),
            ('Projects and scenarios', [self.act_open, self.act_new, self.act_log, self.act_edit_log, self.act_convert,
                                        self.act_test, self.act_edit_test, self.act_view_test,
                                        self.act_export_test, self.act_browse, self.act_info,
                                        self.act_save_session, self.act_restore_session]),
            ('Test folder', [self.act_suite_open, self.act_suite_run, self.act_suite_bad, self.act_suite_next,
                             self.act_suite_accept, self.act_suite_report, self.act_suite_close]),
            ('Export, help and look', [self.act_csv, self.act_png, self.act_svg_scope, self.act_svg_system,
                                       self.act_problems, self.act_build_log, self.act_history, self.act_help,
                                       *self.theme_actions.values(), *self.width_actions.values(),
                                       *(action for action in self.panel_actions if action.isVisible())])]
        named = {action for _, actions in groups for action in actions}
        rest = [action for action in self.actions() if action.text() and action not in named | {self.act_commands}]
        return groups + ([('More', rest)] if rest else [])

    def commands(self):
        return [action for _, actions in self.command_groups() for action in actions]

    def found_by_search(self):
        """[(title, [Found, ...]), ...] of the tests and signals that Ctrl+K finds beside the commands."""
        groups = []
        # While a run is active another scenario cannot be chosen.
        entries = [] if self.engine.running else [*self.suite.tests.values(), *self.suite.files.values()]
        tests = []
        for entry in entries:
            item = self.suite.panel.items[entry.name]
            result = entry.result or {}
            tests.append(Found(entry.name if entry.name in self.suite.tests else item.text(0), item.text(1),
                               f'{entry.name} {result.get("description", "")} {result.get("requirement", "")}',
                               item.icon(0), lambda name=entry.name: self.suite.show(name)))
        if tests:
            groups.append(('Tests and scenarios', tests))
        run = self.scope.run_data if self._result_shown and self.run_data is not None else None
        if run is not None:
            picture = icon('log', 'soft')
            groups.append(('Signals of the shown result', [
                Found(column.label, column.writer or column.kind, f'{column.name} {column.writer or ""}', picture,
                      lambda key=column.key: self.go_to_signal(key)) for column in run.columns]))
        return groups

    def go_to_signal(self, key):
        """A signal that a search found: plotted and inspected, in a view with curves."""
        run = self.scope.run_data
        if not self._result_shown or self.run_data is None or run is None or key not in run.by_key:
            return
        if self.scope.shown_view not in (SCOPE, CONNECTIONS):
            self.scope.show_view(self.view_choice())
        self.show_result_screen()
        self.follow(key)

    def show_commands(self):
        dialog = Commands(self.command_groups(), self, self.found_by_search())
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.open_over(self.command_box.button if self.toolbar.isVisible() else None)
        return dialog

    def show_help(self):
        from studio.dialogs import HelpDialog

        if self.help_dialog is None:
            self.help_dialog = HelpDialog(self)
        self.help_dialog.show()
        self.help_dialog.raise_()
        self.help_dialog.activateWindow()
