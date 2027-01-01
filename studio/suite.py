"""The tests of a folder in the main window: a list with their verdicts, and the run of all or of some of them.

As for a single scenario, the command line runs and judges. It writes one result file per test, so a test that was
picked from the list is shown like any other result: its curves, its first difference and Debug here.
"""
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import time

from PySide6.QtCore import QObject, QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout, QHeaderView, QLineEdit, QMenu, QToolButton,
                               QTreeWidget, QTreeWidgetItem, QTreeWidgetItemIterator, QVBoxLayout, QWidget)

from sil_suite import GOOD, ORDER, RESULTS_FILE, find_tests
from studio import theme
from studio.icons import icon, set_icon
from studio.model import CHANGE, Run, column_key
from studio.session import (InputWatch, baseline_file, default_baseline_folder, default_test_folder, free_name, legacy, project_folder, replace_file, suite_arguments, writable_folder)
from studio.verdict import COMPARED, PLOT_ONLY, STYLES, ElidedLabel


NOT_RUN, OUTDATED = 'NOT RUN', 'OUTDATED'
NAME_ROLE, MARK_ROLE = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1
# The mark of the line that opens the curves of the run before a failed one.
EARLIER = ('', '', None)
ONLY_BAD_TIP = 'Hide the tests that passed or are unchanged'
# So few scenarios are found without a search.
FEW_TESTS = 6
# Results that a crashed window left behind are removed after this time; another window may still use younger ones.
KEPT_SECONDS = 7 * 24 * 3600
# So many characters of names fit on a command line of Windows with room to spare.
NAMES_LIMIT = 20_000


class ResultReader:
    """The lines that the engine has completed so far in its file of results."""

    def __init__(self, folder):
        self.path, self.position = folder / RESULTS_FILE, 0

    def read(self):
        try:
            with self.path.open('rb') as stream:
                stream.seek(self.position)
                data = stream.read()
        except OSError:
            return []
        data = data[:data.rfind(b'\n') + 1]
        self.position += len(data)
        return [json.loads(line) for line in data.splitlines()]


class Test:
    """One line of the list; result is what the engine says about it, None before it ran. The name is the path below the
    folder of tests, or the whole path of a scenario that is not in that folder."""

    def __init__(self, name, path, kind, problem):
        self.name, self.path, self.kind, self.problem = name, path, kind, problem
        self.clear()

    def clear(self):
        # file holds the values, settings are those of the run; watches tell whether the files are still the same.
        self.result, self.file, self.settings, self.watches, self.outdated = None, None, None, [], ''
        # A single run that ended without a result, after the run that result and file are of; see SuiteController.fail.
        self.attempt = None

    @property
    def verdict(self):
        """That of the latest run."""
        if self.attempt:
            return 'ERROR'
        return self.result['verdict'] if self.result else NOT_RUN

    @property
    def failure(self):
        """What the latest run said, as an attempt, if it gave nothing to look at; otherwise None."""
        if self.attempt or self.file is not None or not self.result or self.result['verdict'] != 'ERROR':
            return self.attempt
        lines = self.result['lines'] or ['ERROR']
        headline = lines[0].strip()
        return {'headline': headline, 'detail': lines[1].strip() if len(lines) > 1 else '', 'problem': headline,
                'output': '\n'.join(lines)}

    @property
    def good(self):
        """Only what passed with the files as they are now."""
        return self.verdict in GOOD and not self.outdated


def filtered_out(item):
    while item is not None:
        if item.isHidden():
            return True
        item = item.parent()
    return False


class TestTree(QTreeWidget):
    def keyPressEvent(self, event):
        current = self.currentItem()
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and current:
            self.itemClicked.emit(current, 0)
        elif event.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down) and current is not None and filtered_out(current):
            self._leave_hidden(current, -1 if event.key() == Qt.Key.Key_Up else 1)
        else:
            super().keyPressEvent(event)

    def _leave_hidden(self, current, way):
        """From a selection that the filter hides to the nearest line that is shown, first in the direction of the key."""
        iterator, items = QTreeWidgetItemIterator(self), []
        while iterator.value() is not None:
            items.append(iterator.value())
            iterator += 1
        here = items.index(current)
        before, after = items[:here][::-1], items[here + 1:]
        for item in (after + before if way > 0 else before + after):
            if item.data(0, NAME_ROLE) and not filtered_out(item):
                self.setCurrentItem(item)
                self.scrollToItem(item)
                return


class SuitePanel(QWidget):
    """The list. A line is a folder, a test or a signal that differs in a test."""

    # A test, and the signal of it that was picked, as (what, column key, time in ms) or None.
    picked = Signal(str, object)
    menu_wanted = Signal(str, object)

    def __init__(self, actions, menus, parent=None):
        """menus are (icon, text, tooltip, actions, None standing for a line between them)."""
        super().__init__(parent)
        self.title = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        buttons = QHBoxLayout()
        self.buttons = {}
        for name, action in actions.items():
            button = QToolButton()
            button.setDefaultAction(action)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setIconSize(QSize(16, 16))
            buttons.addWidget(button)
            self.buttons[name] = button
        buttons.addStretch(1)
        self.menus = {}
        for name, text, tip, entries in menus:
            button = set_icon(QToolButton(), name)
            button.setText(text)
            button.setToolTip(tip)
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setIconSize(QSize(16, 16))
            button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            menu = QMenu(button)
            menu.setToolTipsVisible(True)
            for entry in entries:
                menu.addAction(entry) if entry is not None else menu.addSeparator()
            button.setMenu(menu)
            buttons.addWidget(button)
            self.menus[text] = button
        self.search = QLineEdit()
        self.search.setPlaceholderText('Find a test, requirement or signal')
        self.search.setClearButtonEnabled(True)
        self.only_bad = QCheckBox('Not good only')
        self.only_bad.setToolTip(ONLY_BAD_TIP)
        find = QHBoxLayout()
        find.addWidget(self.search, 1)
        find.addWidget(self.only_bad)
        self.tree = TestTree()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels(['Test', 'Result'])
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.summary = ElidedLabel()
        # Said when the filter hides the test that is selected, or every test.
        self.notice = ElidedLabel()
        theme.set_tone(self.notice, 'warn')
        self.notice.hide()
        # Without a folder of tests there is no Run all; this says what it needs.
        self.folder_hint = set_icon(QToolButton(), 'open')
        self.folder_hint.setText('Test folder for Run all (Ctrl+F5)...')
        self.folder_hint.setToolTip('Run all runs the tests of a folder: choose it')
        self.folder_hint.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.folder_hint.setIconSize(QSize(16, 16))
        self.folder_hint.hide()
        # After the code or the project changed: the regression run is one click away.
        self.changed_hint = set_icon(QToolButton(), 'outdated')
        self.changed_hint.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.changed_hint.setIconSize(QSize(16, 16))
        self.changed_hint.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.GAP, theme.GAP, theme.GAP)
        layout.addLayout(buttons)
        layout.addWidget(self.folder_hint)
        layout.addWidget(self.changed_hint)
        layout.addWidget(self.title)
        layout.addLayout(find)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.notice)
        layout.addWidget(self.summary)
        self.items, self.folders, self.tests, self.files = {}, {}, {}, {}
        # Whether the tests lie in the folder beside the project, whose path tells nothing new.
        self.usual_folder = False
        # Plot only, a display mode: no line says how a comparison ended.
        self.plot_only = False
        # The line above the scenarios that are not in the folder of tests.
        self.others = None
        self._icons = {}
        # Walking through the list with a held key opens only the test on which it stops.
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self._pick)
        self.tree.currentItemChanged.connect(lambda *_: self.timer.start())
        self.tree.currentItemChanged.connect(lambda *_: self._show_notice())
        self.tree.itemClicked.connect(lambda *_: self.timer.start())
        self.tree.customContextMenuRequested.connect(self._menu)
        self.search.textChanged.connect(lambda _: self.filter())
        self.only_bad.toggled.connect(lambda _: self.filter())

    def _pick(self):
        item = self.tree.currentItem()
        if item is not None and item.data(0, NAME_ROLE):
            self.picked.emit(item.data(0, NAME_ROLE), item.data(0, MARK_ROLE))

    def _menu(self, position):
        item = self.tree.itemAt(position)
        if item is not None and item.data(0, NAME_ROLE):
            self.menu_wanted.emit(item.data(0, NAME_ROLE), self.tree.viewport().mapToGlobal(position))

    def _icon(self, state):
        if state not in self._icons:
            tone, name = STYLES[state]
            self._icons[state] = icon(name, tone)
        return self._icons[state]

    def set_plot_only(self, on):
        if on == self.plot_only:
            return
        self.plot_only = on
        self.only_bad.setEnabled(not on)
        self.only_bad.setToolTip('Not available: the comparison is hidden (plot only).' if on else ONLY_BAD_TIP)
        # Rebuilding the lines below a test must not count as choosing it.
        self.tree.blockSignals(True)
        self.renew()
        self.tree.blockSignals(False)

    def word(self, verdict):
        """The verdict as the list names it."""
        return PLOT_ONLY if self.plot_only and verdict in COMPARED else verdict

    def settled(self, test):
        """Whether there is nothing to look at. Plot only no test is: without its comparison none is called good, so
        that a failed one is never taken for it."""
        return test.good and not self.plot_only

    def renew(self):
        """Draw the icons again after the theme changed."""
        self._icons = {}
        for test in [*self.tests.values(), *self.files.values()]:
            item = self.items[test.name]
            item.takeChildren()
            self._fill(test)
        self.refresh()

    def set_tests(self, tests, files):
        """Build the list anew; tests are {name: Test} of the folder in their order, files the other scenarios."""
        name = self.current()
        self.tree.blockSignals(True)
        self.tree.clear()
        self.items, self.folders, self.tests, self.files, self.others = {}, {}, tests, files, None
        for test in tests.values():
            *folders, last = test.name.split('/')
            parent = self.tree.invisibleRootItem()
            for depth in range(len(folders)):
                key = '/'.join(folders[:depth + 1])
                if key not in self.folders:
                    self.folders[key] = QTreeWidgetItem(parent, [folders[depth]])
                    self.folders[key].setExpanded(True)
                parent = self.folders[key]
            item = self.items[test.name] = QTreeWidgetItem(parent, [last])
            item.setData(0, NAME_ROLE, test.name)
            self._fill(test)
        parent = self.tree.invisibleRootItem()
        if tests and files:
            parent = self.others = QTreeWidgetItem(parent, ['Other scenarios'])
            parent.setToolTip(0, 'Scenarios of the project that are not in the folder of tests')
            parent.setExpanded(True)
        names = [test.path.name for test in files.values()]
        for test in files.values():
            label = test.path.name if names.count(test.path.name) == 1 else f'{test.path.name} ({test.path.parent.name})'
            item = self.items[test.name] = QTreeWidgetItem(parent, [label])
            item.setData(0, NAME_ROLE, test.name)
            self._fill(test)
        self.tree.blockSignals(False)
        for button in self.buttons.values():
            button.setVisible(bool(tests))
        self.title.setVisible(bool(tests) and not self.usual_folder)
        for widget in (self.search, self.only_bad):
            widget.setVisible(bool(tests) or len(files) > FEW_TESTS)
        if name in self.items:
            self.select(name)
        self.refresh()

    def update_test(self, test):
        self.tree.blockSignals(True)
        self._fill(test)
        self.tree.blockSignals(False)

    def _fill(self, test):
        item, result = self.items[test.name], test.result or {}
        stale = bool(test.outdated) and not test.attempt
        verdict = self.word(test.verdict)
        item.setIcon(0, self._icon(OUTDATED if stale else verdict))
        item.setText(1, f'{verdict} (outdated)' if stale else
                     verdict if test.result or test.attempt or test.name in self.tests else '')
        said = [] if self.plot_only and result.get('verdict') in COMPARED else result.get('lines', [])[:8]
        lines = [test.name, f'Last run failed: {test.attempt["headline"]}' if test.attempt else '',
                 result.get('description', ''),
                 f'Requirement: {result["requirement"]}' if result.get('requirement') else '',
                 'Draft: nobody has approved what it expects' if result.get('draft') else '',
                 f'Outdated: {test.outdated}' if test.outdated else '', test.problem, *said]
        item.setToolTip(0, '\n'.join(filter(None, lines)))
        item.setToolTip(1, item.toolTip(0))
        # (mark, the two texts, state of the icon, tooltip) of every line below the test.
        children = []
        if test.attempt and test.file:
            children.append((EARLIER, ['Earlier result', self.word(result['verdict'])], OUTDATED,
                             'Show the curves of the run before the failed one'))
        for entry in result.get('marks', ()) if not self.plot_only and (not test.attempt or test.file) else ():
            what = 'differs from the baseline' if entry['what'] == CHANGE else 'is not as expected'
            children.append((
                (entry['what'], column_key(entry['kind'], entry['name']), entry['first_ms']),
                [f'{entry["name"]} (earlier)' if test.attempt else entry['name'], f'{entry["first_ms"]} ms'],
                'CHANGED' if entry['what'] == CHANGE else 'FAIL',
                f'{entry["name"]} {what} in {entry["ticks"]} tick{"s" * (entry["ticks"] != 1)}, '
                f'first at {entry["first_ms"]} ms'))
        shown = [[item.child(row).text(0), item.child(row).text(1)] for row in range(item.childCount())]
        if [texts for _, texts, _, _ in children] != shown \
                or [mark for mark, _, _, _ in children] \
                != [item.child(row).data(0, MARK_ROLE) for row in range(item.childCount())]:
            current = self.tree.currentItem()
            if current is not None and current.parent() is item:
                self.tree.setCurrentItem(item)
            item.takeChildren()
            for mark, texts, icon_state, tip in children:
                child = QTreeWidgetItem(item, texts)
                child.setIcon(0, self._icon(icon_state))
                child.setData(0, NAME_ROLE, test.name)
                child.setData(0, MARK_ROLE, mark)
                child.setToolTip(0, tip)
            item.setExpanded(True)

    def refresh(self):
        """What depends on more than one test."""
        for key, item in self.folders.items():
            inside = [test for name, test in self.tests.items() if name.startswith(f'{key}/')]
            if self.plot_only:
                errors = sum(test.verdict == 'ERROR' and (bool(test.attempt) or not test.outdated) for test in inside)
                item.setText(1, f'{errors} ERROR' if errors else f'{len(inside)} test{"s" * (len(inside) != 1)}')
                item.setIcon(0, self._icon('ERROR' if errors else PLOT_ONLY))
                continue
            good = sum(test.good for test in inside)
            item.setText(1, f'{good} of {len(inside)} good')
            ran = all(test.result or test.attempt for test in inside)
            item.setIcon(0, self._icon('PASS' if good == len(inside) else 'FAIL' if ran else NOT_RUN))
        shown, word = (self.tests, 'test') if self.tests else (self.files, 'scenario')
        # A test counts once: by its latest run if that failed, otherwise as outdated or by its verdict.
        counts = Counter(self.word(test.verdict) for test in shown.values() if test.attempt or not test.outdated)
        outdated = sum(bool(test.outdated) and not test.attempt for test in shown.values())
        parts = [f'{counts[verdict]} {verdict}' for verdict in (*ORDER, PLOT_ONLY, NOT_RUN) if counts[verdict]]
        self.summary.set_text(f'{len(shown)} {word}{"s" * (len(shown) != 1)}'
                              + ''.join(f'{", " if place else ": "}{part}' for place, part in enumerate(
                                  [*parts, *([f'{outdated} outdated'] if outdated else [])])))
        self.filter()

    def filter(self):
        # A hidden field filters nothing: nobody could see why, or change it.
        shown = not self.search.isHidden()
        words = self.search.text().casefold().split() if shown else ()
        only_bad = shown and self.only_bad.isChecked()
        for name, item in self.items.items():
            test = self.tests.get(name) or self.files[name]
            result = test.result or {}
            text = ' '.join([name, result.get('description', ''), result.get('requirement', ''),
                             *(mark['name'] for mark in (() if self.plot_only else result.get('marks', ())))]).casefold()
            item.setHidden(only_bad and self.settled(test) or not all(word in text for word in words))
        if self.others is not None:
            self.others.setHidden(all(self.items[name].isHidden() for name in self.files))
        for key, folder in self.folders.items():
            folder.setHidden(all(item.isHidden() for name, item in self.items.items() if name.startswith(f'{key}/')))
        self._show_notice()

    def _show_notice(self):
        current, text = self.current(), ''
        word = 'test' if self.tests else 'scenario'
        if self.items and all(item.isHidden() for item in self.items.values()):
            text = f'No {word} matches the filter.'
        elif current in self.items and self.items[current].isHidden():
            text = f'The selected {word} {current if self.tests else Path(current).name} is hidden by the filter.'
        self.notice.set_text(text)
        self.notice.setVisible(bool(text))

    def current(self):
        item = self.tree.currentItem()
        return item.data(0, NAME_ROLE) if item is not None else None

    def select(self, name):
        """Mark a test without opening it."""
        item = self.items.get(name)
        self.tree.blockSignals(True)
        if item is None:
            self.tree.setCurrentItem(None)
        elif self.current() != name:
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item)
        self.tree.blockSignals(False)
        self._show_notice()


class SuiteController(QObject):
    """The folder of tests that the window has open, and its runs."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.folder, self.tests = None, {}
        # Whether the user closed the folder of tests of this project.
        self.left = False
        # The folder that the baseline of an accept run becomes.
        self.accepted_name = None
        # {name: Test} of the scenarios that are not in the folder.
        self.files = {}
        # What the active run has, and the report of the last run if it covers all tests.
        self.active, self.report = None, None
        # How the scope was left for each test, because each has its own signals to look at.
        self.views, self.count = {}, 0
        self.panel = SuitePanel({'all': window.act_suite_run, 'bad': window.act_suite_bad}, (
            ('new', 'Add', 'New test cases and scenarios, or those of a folder',
             (window.act_test, window.act_log, window.act_browse, None, window.act_suite_open)),
            ('more', '', 'The folder of tests', (window.act_suite_open, window.act_suite_next, window.act_suite_accept,
                                                 window.act_suite_report,
                                                 None, window.act_suite_close))))
        self.panel.picked.connect(self.show)
        self.panel.folder_hint.clicked.connect(lambda: window.act_suite_open.trigger())
        self.panel.changed_hint.clicked.connect(lambda: window.act_suite_run.trigger())
        self.panel.menu_wanted.connect(self._menu)
        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self.check)
        self.timer.start()
        # Tells other windows of the same project that these results are in use.
        self.alive = QTimer(self)
        self.alive.setInterval(3600 * 1000)
        self.alive.timeout.connect(self.touch_results)
        self.alive.start()

    # -- the folder -------------------------------------------------------------------

    def open(self, folder, quiet=False):
        """Show the tests of a folder. quiet is for one that was open before and may be gone."""
        folder = Path(folder).resolve()
        try:
            tests = self._find(folder)
        except (OSError, ValueError) as exc:
            if not quiet:
                self.window.message(str(exc))
            return False
        if not self.close():
            return False
        self.folder, self.tests, self.left = folder, tests, False
        self.panel.title.set_text(str(folder))
        self.panel.usual_folder = folder == default_test_folder(self.window.project).resolve()
        self.set_files(self.window.scenario_paths)
        self.window.clear_unrun_result()
        self.window.show_lists()
        self.window.enable()
        return True

    def check_folder(self, folder):
        """Raise OSError or ValueError where open would fail, without changing anything."""
        self._find(Path(folder).resolve())

    def close(self):
        """Leave the folder; the scenarios of the project stay in the list. Whether the user let the test case go that is
        edited, if it is one of the folder."""
        editor = self.window.case_editor
        if editor is not None and self.test_of(editor.path) is not None and not self.window._close_editor():
            return False
        # What a failed run has said stays true without the folder: for the scenarios that stay in the list, and for a
        # result of the run before that is on the screen.
        failures = {str(test.path): test.failure for test in self.tests.values() if test.failure}
        shown = self.test_of(self.window.run_context['scenario']) if self.window.run_data is not None else None
        if shown is not None and shown.attempt:
            self.window.run_context['failed'] = shown.attempt
        self.folder, self.tests, self.report, self.views = None, {}, None, {}
        self.panel.changed_hint.hide()
        if self.window.scenario() is not None and self.window.scenario() not in self.window.scenario_paths:
            # A test of the folder; without a result on the screen the window goes back to a scenario of the project.
            self.window.fill_scenarios()
            self.window.scenario_chosen()
        else:
            self.set_files(self.window.scenario_paths)
        for path in failures.keys() & self.files.keys():
            self.files[path].attempt = failures[path]
            self.panel.update_test(self.files[path])
        self.panel.refresh()
        self.window.enable()
        self.remove_results()
        return True

    def leave(self):
        """Close the folder because the user wants it; it is then not opened with the project again."""
        if self.close():
            self.left = True
            self.window.save_state()

    def forget(self):
        """Drop everything that belongs to the open project."""
        self.folder, self.tests, self.files, self.report, self.views, self.left = None, {}, {}, None, {}, False
        self.panel.set_tests({}, {})
        self.panel.folder_hint.hide()
        self.panel.changed_hint.hide()
        self.remove_results()

    def set_files(self, paths):
        """List these scenarios beside the tests of the folder; their results stay."""
        inside = {test.path for test in self.tests.values()}
        self.files = {str(path): self.files.get(str(path)) or Test(str(path), path, '', '')
                      for path in paths if path not in inside}
        # The lines stay while the same tests are listed: one of them may just be clicked.
        if self.panel.tests is not self.tests or list(self.panel.files) != list(self.files):
            self.panel.set_tests(self.tests, self.files)
        self.panel.files = self.files
        # A project with several scenarios looks as if it could run them all.
        self.panel.folder_hint.setVisible(self.folder is None and len(self.files) > 1)
        self.mark(self.window.scenario())

    def mark(self, path):
        """Show in the list which test is selected."""
        test = self.entry_of(path)
        if test is None or self.panel.current() != test.name:
            self.panel.select(test.name if test else None)

    def _find(self, folder):
        found, _ = find_tests(folder, self.window.project, quick=True)
        return {name: Test(name, path, kind, problem) for name, path, kind, problem in found}

    def rescan(self):
        """Take up tests that were added, renamed or deleted; the results of the others stay."""
        if self.folder is None or self.active:
            return
        try:
            found = self._find(self.folder)
        except (OSError, ValueError) as exc:
            self.panel.summary.set_text(str(exc))
            return
        if [(test.name, test.kind, test.problem) for test in found.values()] \
                != [(test.name, test.kind, test.problem) for test in self.tests.values()]:
            for name, test in found.items():
                if name in self.tests:
                    old = self.tests[name]
                    old.kind, old.problem = test.kind, test.problem
                    found[name] = old
            self.tests, self.report = found, None
            self.set_files(self.window.scenario_paths)
        self.check()

    def check(self):
        """Mark the results that belong to other files or settings than those of now."""
        if self.active or not (self.tests or self.files):
            return
        key, seen, changed = self.window.settings_key(), {}, False
        for test in [*self.tests.values(), *self.files.values()]:
            if test.result is None:
                continue
            files = []
            for watch in test.watches:
                if id(watch) not in seen:
                    seen[id(watch)] = [path.name for path in watch.changed()]
                files += seen[id(watch)]
            reasons = [f'{", ".join(files[:3])} changed since the run'] if files else []
            reasons += ['the run settings changed'] if test.settings != key else []
            text = '; '.join(reasons)
            if text != test.outdated:
                test.outdated, changed = text, True
                self.panel.update_test(test)
        if changed:
            self.panel.refresh()
            self.window.enable()
        self._show_changed_code()

    def _show_changed_code(self):
        """Offer the run of all tests when files that all of them share have changed, as a new code generation does."""
        shared = {id(test.watches[0]): test.watches[0] for test in self.tests.values() if len(test.watches) == 2}
        names = list(dict.fromkeys(path.name for watch in shared.values() for path in watch.changed()))
        button = self.panel.changed_hint
        button.setVisible(bool(names) and self.active is None)
        if names:
            button.setText(f'Code changed ({len(names)} file{"s" * (len(names) != 1)}): run all tests')
            button.setToolTip('Changed since the last run:\n' + '\n'.join(names[:20])
                              + ('\n...' if len(names) > 20 else '') + '\n\nRun all tests again (Ctrl+F5)')

    def test_of(self, path):
        return next((test for test in self.tests.values() if test.path == path), None) if path else None

    def entry_of(self, path):
        """The line of a test or of another scenario of the project."""
        return self.test_of(path) or (self.files.get(str(path)) if path else None)

    def not_good(self):
        return [test.name for test in self.tests.values() if not self.panel.settled(test)]

    # -- running ----------------------------------------------------------------------

    def _results_folder(self):
        """A new folder for the results of one run, below that of the project."""
        base = project_folder(self.window.project)
        for old in base.glob('tests-*'):
            try:
                if not old.name.startswith(f'tests-{os.getpid()}-') and time.time() - old.stat().st_mtime > KEPT_SECONDS:
                    shutil.rmtree(old, ignore_errors=True)
            except OSError:
                pass
        while True:
            self.count += 1
            folder = base / f'tests-{os.getpid()}-{self.count}'
            if not folder.exists():
                folder.mkdir(parents=True)
                return folder

    def touch_results(self):
        if self.window.project is not None:
            for folder in project_folder(self.window.project).glob(f'tests-{os.getpid()}-*'):
                try:
                    os.utime(folder)
                except OSError:
                    pass

    def remove_results(self):
        """Delete the folders of results that no test of the list uses any more."""
        if self.window.project is None:
            return
        files = [test.file for test in [*self.tests.values(), *self.files.values()]] + [self.report]
        used = {folder for file in files if file for folder in file.parents}
        for folder in project_folder(self.window.project).glob(f'tests-{os.getpid()}-*'):
            if folder not in used:
                shutil.rmtree(folder, ignore_errors=True)

    def run(self, names=None, save_baseline=None):
        """Run these tests, or all of them for None; return whether the run started. save_baseline is a new folder that
        takes the outputs of all of them as their baselines."""
        window = self.window
        if window.engine.running or self.folder is None or legacy(window.data) or not window._close_editor():
            return False
        self.rescan()
        if names is None or len(names) >= len(self.tests) or sum(map(len, names)) + 9 * len(names) > NAMES_LIMIT:
            names = None
        chosen = [test for name, test in self.tests.items() if names is None or name in names]
        if not chosen:
            window.message(f'{self.folder} has no test case and no scenario.')
            return False
        baseline = window.baseline_folder if window.comparing and not save_baseline else None
        if baseline and not any(baseline_file(Path(baseline, test.name).parent, test.path).is_file()
                                for test in self.tests.values()):
            if not window.confirm(f'{baseline} holds no baseline of any test of this folder.',
                                  'Compare with nothing and run'):
                return False
            window.compare_with(None)
            baseline = None
        window.save_state()
        try:
            folder = self._results_folder()
        except OSError as exc:
            window.message(f'Cannot prepare the run: {exc}')
            return False
        report = folder / 'report.html' if names is None else None
        arguments = suite_arguments(window.project, self.folder, folder / 'r', window.run_settings,
                                    {test.kind for test in chosen}, baseline=baseline,
                                    save_baseline=save_baseline, only=names, report=report)
        for test in chosen:
            test.clear()
            self.panel.update_test(test)
        self.active = {'reader': ResultReader(folder / 'r'), 'chosen': [test.name for test in chosen], 'done': 0,
                       'ended': False, 'watch': None, 'folder': folder, 'report': report,
                       'settings': window.settings_key(), 'picked': False, 'save': save_baseline}
        self.report = None
        self.panel.changed_hint.hide()
        self.panel.refresh()
        window.start_engine(arguments, {'suite': self.folder})
        return True

    def accept(self):
        """Record the outputs of every test as the baseline that the next code is compared with."""
        window = self.window
        if window.engine.running or self.folder is None or not window.save_edited():
            return False
        base = default_baseline_folder(window.project)
        start = free_name(base / time.strftime('%Y-%m-%d')).name
        changed = sum(test.verdict == 'CHANGED' for test in self.tests.values())
        what = f'{changed} test{"s" * (changed != 1)} changed since the last baseline. ' if changed else ''
        name = window.ask_text('Accept as baseline', f'{what}The outputs of all tests become the reference for the next '
                               'code.\nName of this state, such as that of the release:', start)
        if not name:
            return False
        folder = base / name
        if Path(name).name != name or name in ('.', '..'):
            window.message(f'{name} cannot be the name of a folder.')
            return False
        if folder.exists():
            window.message(f'{folder} exists already, and a baseline is never replaced; choose another name.')
            return False
        # It gets its name when it is complete; what a crash leaves behind says what it is.
        part = free_name(base / f'{name} (unfinished)')
        if not writable_folder(part):
            window.message(f'Nothing can be written to {part}.')
            return False
        self.accepted_name = folder
        if self.run(save_baseline=part):
            return True
        part.rmdir()
        return False

    def _accepted(self, folder, stopped):
        """Compare the next runs with the baselines that were just recorded, and name the tests without one."""
        missing = [name for name, test in self.tests.items()
                   if not baseline_file(Path(folder, name).parent, test.path).is_file()]
        target = self.accepted_name
        if len(missing) == len(self.tests) or stopped:
            self.window.message(f'The baseline {target.name} is not used: '
                                + ('the run did not end.' if stopped else 'no test gave outputs to record.'))
            # Made for this run alone; what it holds is not the state of all tests.
            shutil.rmtree(folder, ignore_errors=True)
            return
        try:
            folder.rename(target)
        except OSError as exc:
            self.window.message(f'The baseline stays in {folder}, because it cannot be renamed: {exc}')
            target = folder
        self.window.use_baseline(target)
        if missing:
            self.window.message(f'{len(missing)} of {len(self.tests)} tests have no baseline in {target.name}. A failed '
                                'run gives none, because it would hold the fault.\n\n' + '\n'.join(missing[:10])
                                + ('\n...' if len(missing) > 10 else ''))

    def stop_text(self):
        """How far the active run is."""
        return f'{self.active["done"]} of {len(self.active["chosen"])} tests'

    def progress(self):
        """Take over what the engine has finished."""
        active, before = self.active, self.active['done']
        for item in active['reader'].read():
            if 'inputs' in item:
                active['watch'] = InputWatch(self.window.project, item['inputs'])
            elif 'end' in item:
                active['ended'] = True
            elif item['name'] in self.tests:
                test = self.tests[item['name']]
                test.result, test.settings = item, active['settings']
                test.file = active['folder'] / 'r' / item['result'] if item['result'] else None
                # The files of the program are the same for all tests, the log, DBC and baseline are its own.
                test.watches = [active['watch'], InputWatch(self.window.project, item['files_used'])]
                active['done'] += 1
                self.panel.update_test(test)
        if active['done'] != before:
            self.panel.refresh()

    def finished(self, stopped):
        """The engine has ended: show the test that needs a look first."""
        self.progress()
        active, self.active = self.active, None
        window = self.window
        if active['ended'] and active['report'] and active['report'].is_file():
            self.report = active['report']
        self.remove_results()
        if active['save']:
            self._accepted(active['save'], stopped or not active['ended'])
        self.check()
        chosen = [self.tests[name] for name in active['chosen'] if name in self.tests]
        ran = [test for test in chosen if test.result]
        if not active['ended'] and not stopped:
            window.show_error(self.folder)
            return
        current = self.tests.get(self.panel.current())
        if not (active['picked'] and current in ran):
            # The one that was looked at stays, if it is one of those that need a look; a test without expected values
            # comes after those that failed.
            # Plot only, the choice must not tell which comparison failed: after errors the list order stands.
            plot_only = self.panel.plot_only
            bad = sorted((test for test in ran if not self.panel.settled(test)),
                         key=lambda test: test.verdict in COMPARED if plot_only else ORDER.index(test.verdict) > 2)
            current = current if current in bad else next(iter(bad or ran), None)
        if current is None:
            window.show_stopped(self.folder)
            return
        good = sum(test.good for test in ran)
        window._keep_last_run(f'{good} of {len(chosen)} tests good', f'{len(chosen)} tests run, plot only')
        self.panel.select(current.name)
        self.show(current.name)

    # -- one test ---------------------------------------------------------------------

    def show(self, name, mark=None):
        """Show the result of a test, at a signal that differs if one is given."""
        window, test = self.window, self.tests.get(name) or self.files.get(name)
        if test is None or window.engine.running and not self.active:
            self.mark(window.scenario())
            return
        if self.active:
            if test.result is None or test.attempt:
                return
            self.active['picked'] = True
        if not window.leave_editor(test.path):
            self.mark(window.scenario())
            return
        window.choose_scenario(test.path)
        if test.attempt and mark is None:
            self._keep_view()
            window.show_attempt(test.path, test.attempt)
            return
        if test.result is None:
            window.scenario_chosen()
            return
        if test.file is None:
            self._keep_view()
            window.show_problem(test.path, test.verdict, test.result['lines'])
            return
        context = window.run_context
        if window.run_data is None or context.get('file') != test.file:
            try:
                run = Run.load(test.file)
            except ValueError as exc:
                window.show_problem(test.path, 'ERROR', [f'The result cannot be read: {exc}'])
                return
            self._keep_view()
            if window.view_owner != test.path:
                window.set_view(self.views.get(test.path))
            window.show_run(run, {'scenario': test.path, 'settings': test.settings, 'file': test.file})
        else:
            window.check_outdated()
            # It may have been opened while the run went on, when the bar told how far that is.
            window.refresh_verdict()
        if mark is not None and mark != EARLIER:
            what, key, first_ms = mark
            if key in window.run_data.by_key:
                window.open_mark(key, what, window.run_data.tick_at(first_ms))
        window.enable()

    def _keep_view(self):
        window = self.window
        if window.run_data is not None:
            self.views[window.run_context['scenario']] = window.take_view()

    def fail(self, path, attempt):
        """Keep what a single run that gave no result said, beside the result of the run before."""
        test = self.entry_of(path)
        if test is None:
            return
        if test.name in self.tests:
            self.report = None
        test.attempt = attempt
        self.panel.update_test(test)
        self.panel.refresh()

    def adopt(self, path, run, file):
        """Keep the result of a single run; return the file that holds it, or None."""
        test = self.entry_of(path)
        if test is None:
            return None
        test.attempt = None
        try:
            folder = self._results_folder()
            target = folder / file.name
            os.replace(file, target)
        except OSError:
            return None
        old = test.result or {}
        if test.name in self.tests:
            # The report was made by a run of all tests and does not know of this one.
            self.report = None
        test.result = {**{key: old.get(key, '') for key in ('description', 'requirement', 'draft')},
                       'verdict': run.verdict, 'lines': run.messages,
                       'marks': [{'what': what, 'kind': column.kind, 'name': column.name, 'first_ms': run.time_ms(tick),
                                  'ticks': len(run.marked_ticks(column, what))}
                                 for tick, column, what in run.differences()]}
        test.file, test.settings = target, self.window.settings_key()
        test.watches, test.outdated = [InputWatch(self.window.project, run.metadata['inputs'])], ''
        self.remove_results()
        self.panel.update_test(test)
        self.panel.refresh()
        self.panel.select(test.name)
        return target

    def next_bad(self):
        """Go to the next test that is not good, after the last one to the first."""
        names = [test.name for test in self.tests.values()
                 if (test.result or test.attempt) and not self.panel.settled(test)]
        if not names:
            return
        order = list(self.tests)
        here = order.index(self.panel.current()) if self.panel.current() in self.tests else -1
        name = next((name for name in names if order.index(name) > here), names[0])
        self.panel.select(name)
        self.show(name)

    def _menu(self, name, position):
        window, test = self.window, self.tests.get(name) or self.files[name]
        self.panel.timer.stop()
        self.panel.select(name)
        self.show(name)
        menu = QMenu(self.panel)
        run = menu.addAction(icon('run'), 'Run this test', lambda: self.run([name]) if name in self.tests else window.run())
        run.setEnabled(not window.engine.running)
        shown = window.scenario() == test.path
        for action in (window.act_debug, window.act_view_test, window.act_edit_test, window.act_export_test,
                       window.act_edit_log):
            if shown and action.isEnabled():
                menu.addAction(action)
        menu.addAction('Open the file', lambda: window.open_scenario(test.path))
        menu.exec(position)
        menu.deleteLater()

    def save_report(self, target):
        """Copy the report of the last run of all tests."""
        replace_file(target, lambda temporary: shutil.copyfile(self.report, temporary))
