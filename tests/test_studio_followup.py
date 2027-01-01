"""Regression tests of the Studio GUI follow-up: what the window says after a failed run, names that collide, the calls
of a tick, a filtered selection and the way to a test folder. Real runs on copies of the synthetic examples."""
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.test_studio_window import HAVE_QT, WindowCase, settle, wait, wait_until, write_project


EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'


def suite_case(path, wanted):
    """The input is 2.0, so that the program writes 2.1 from the first tick on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    steps = [{'time_ms': 0, 'set': {'In_Value': 2.0}}, {'time_ms': 100, 'expect': wanted}]
    path.write_text(json.dumps({'steps': steps}), encoding='utf-8')


class FollowUpCase(WindowCase):
    def example(self, name, folder):
        """A window with a copy of an example project."""
        self.folder = self.root / folder
        shutil.copytree(EXAMPLES / name, self.folder)
        window = self.window()
        self.assertTrue(window.open_project(self.folder / 'project.json'))
        return window

    def pick(self, window, item):
        window.suite.panel.tree.setCurrentItem(item)
        window.suite.panel.tree.itemClicked.emit(item, 0)
        wait_until(lambda: not window.suite.panel.timer.isActive(), 10)
        settle()

    def said(self, window):
        """The texts of the list of tests that can be seen, whichever widget holds them."""
        from PySide6.QtWidgets import QAbstractButton, QLabel

        panel = window.suite.panel
        return [getattr(widget, 'full', '') or widget.text() for kind in (QLabel, QAbstractButton)
                for widget in panel.findChildren(kind) if widget.isVisible()]

    def row(self, window, path):
        return window.suite.panel.items[window.suite.entry_of(path).name]


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestSteadyCursor(FollowUpCase):
    def places(self, window):
        """{a widget or a column of a table that can be seen: its place or width}."""
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QLabel, QTableView, QWidget

        found = {}
        for part in (window.inspector, window.scope.changes, window.strip, window.status):
            for widget in part.findChildren(QWidget):
                if widget.isVisible():
                    corner = widget.mapTo(window, QPoint(0, 0))
                    name = f'{type(widget).__name__} {id(widget)}'
                    # A label may have fewer lines, as long as what is below it stays.
                    height = 0 if isinstance(widget, QLabel) else widget.height()
                    found[name] = corner.x(), corner.y(), widget.width(), height
                    if isinstance(widget, QTableView):
                        found.update({(name, column): widget.columnWidth(column)
                                      for column in range(widget.horizontalHeader().count())})
        return found

    def test_nothing_moves_with_the_cursor(self):
        window = self.example('mapping', 'steady')
        window.add_scenario(self.folder / 'plug.json')
        self.run_scenario(window)
        run = window.scope.run_data
        window.show_panel('inspector')
        # It is expected in some ticks only, so its card and the lists below it came and went.
        window.inspector.show_column('signal:PP_Control_SpeedLimit')
        settle()
        buttons = set()
        for sweep in range(2):
            before = None
            for tick in range(run.ticks):
                window.scope.set_cursor(tick)
                settle()
                buttons.add(window.status.cursor.mapTo(window, window.status.cursor.rect().topLeft()).x())
                if sweep:
                    # The first time a longer text may still take the room that it keeps from then on.
                    places = self.places(window)
                    moved = {} if before is None else {key: (before.get(key), place) for key, place in places.items()
                                                       if before.get(key) != place}
                    self.assertEqual(moved, {}, f'tick {tick}')
                    before = places
        self.assertEqual(len(buttons), 1, 'The status line moves with the number in it')
        # The room is that of one signal: the next one, whose raw value is the physical one, has no empty line of it.
        self.assertTrue(window.inspector.details.isVisible())
        window.inspector.show_column('signal:RP_Vehicle_Enable')
        self.assertFalse(window.inspector.details.isVisible())

    def test_nothing_is_laid_out_again_on_the_way(self):
        """A widget that is shown and hidden within one move ends at its place, and flickers all the same."""
        from PySide6.QtCore import QEvent, QObject
        from PySide6.QtWidgets import QLabel, QWidget

        kinds = {QEvent.Type.Show, QEvent.Type.Hide, QEvent.Type.Move, QEvent.Type.Resize}
        seen = []

        class Listener(QObject):
            def eventFilter(self, widget, event):
                # A label of a card may get another height for a value with fewer lines.
                if event.type() in kinds and not (event.type() == QEvent.Type.Resize and isinstance(widget, QLabel)):
                    text = widget.text() if isinstance(widget, QLabel) else ''
                    seen.append((event.type().name, type(widget).__name__, text))
                return False

        for name, scenario, signal in (('composition', None, 'signal:shared'),
                                       ('mapping', 'plug.json', 'signal:PP_Control_SpeedLimit')):
            with self.subTest(name):
                window = self.example(name, f'events {name}')
                if scenario:
                    window.add_scenario(self.folder / scenario)
                self.run_scenario(window)
                window.inspector.show_column(signal)
                window.show_panel('inspector')
                settle()
                listener = Listener()
                for sweep in range(2):
                    if sweep:
                        for part in (window.inspector, window.scope.changes, window.strip, window.status):
                            for widget in (part, *part.findChildren(QWidget)):
                                widget.installEventFilter(listener)
                    for tick in range(window.scope.run_data.ticks):
                        window.scope.set_cursor(tick)
                        settle()
                self.assertEqual(sorted(set(seen)), [])

    def test_a_drag_moves_the_line_at_once_and_ends_on_the_last_value(self):
        project = write_project(self.root / 'drag')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window)
        scope, told = window.scope, []
        scope.set_cursor(0)
        scope.cursor_changed.connect(lambda: told.append(scope.cursor))
        for tick in range(1, 21):
            scope.drag_cursor('a', tick * 10, moving=True)
            scope.drag_cursor('a', tick * 10 + 1, moving=True)
            self.assertEqual(scope.lanes[0].cursors[0].value(), tick * 10)
        self.assertLess(len(told), 20)
        # The mouse stands still with its button held: the other views come after.
        wait_until(lambda: told[-1] == 20, 5)
        scope.drag_cursor('a', 210, moving=True)
        scope.drag_cursor('a', 220, moving=False)
        self.assertEqual(told[-1], 22)
        self.assertEqual(window.inspector.value.text(), '2.3')


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestLatestOutcome(FollowUpCase):
    def test_an_error_replaces_the_old_verdict_in_the_list_and_the_old_curves_are_history(self):
        window = self.example('mapping', 'latest')
        drive = (self.folder / 'drive.json').resolve()
        window.add_scenario(drive)
        baseline = self.root / 'latest baselines'
        self.run_scenario(window, save_baseline=baseline)
        # Choosing a folder to compare with runs at once.
        self.assertTrue(window.compare_with(baseline))
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'UNCHANGED')
        dbc, log = self.folder / 'vehicle.dbc', self.folder / 'drive.blf'
        for damaged, content in ((dbc, b'this is not a dbc {'), (log, log.read_bytes()[:40])):
            with self.subTest(damaged=damaged.name):
                good = damaged.read_bytes()
                damaged.write_bytes(content)
                self.assertEqual(self.run_scenario(window), 'ERROR')
                item = self.row(window, drive)
                self.assertEqual(item.text(1), 'ERROR')
                summary = window.suite.panel.summary.full
                self.assertIn('1 ERROR', summary)
                self.assertNotIn('outdated', summary)
                # The curves of the run before stay reachable, and say what they are.
                earlier = item.child(0)
                self.assertIsNotNone(earlier)
                self.assertIn('Earlier', earlier.text(0))
                self.pick(window, earlier)
                self.assert_state(window, 'OUTDATED')
                self.assertTrue(window.verdict.sentence.full.startswith('History'), window.verdict.sentence.full)
                self.assertIsNotNone(window.run_data)
                self.assertFalse(window.act_debug.isEnabled())
                self.assertEqual(self.row(window, drive).text(1), 'ERROR')
                # The line of the test shows the latest run again.
                self.pick(window, self.row(window, drive))
                self.assert_state(window, 'ERROR')
                self.assertIsNone(window.run_data)
                damaged.write_bytes(good)
                self.assertEqual(self.run_scenario(window), 'UNCHANGED')
                item = self.row(window, drive)
                self.assertEqual((item.text(1), item.childCount()), ('UNCHANGED', 0))
                self.assertEqual(window.outdated, [])

    def test_readiness_does_not_say_ready_beside_an_error_and_the_diagnostic_is_kept(self):
        project = write_project(self.root / 'readiness')
        unknown = project.parent / 'unknown.csv'
        unknown.write_text('time_ms,set.No_Such_Input\n0,1\n', encoding='utf-8')
        window = self.window()
        self.assertTrue(window.open_project(project))
        window.add_scenario(unknown)
        self.assertEqual(window.ready.readiness.text(), 'Ready to run')
        self.assertEqual(self.run_scenario(window), 'ERROR')
        state = window.ready.readiness.text()
        self.assertNotIn('Ready to run', state)
        self.assertIn('unknown.csv', state)
        self.assertIn('No_Such_Input', state)
        self.assertEqual(window.ready.problems.rowCount(), 1)
        good = (project.parent / 'good.csv').resolve()
        self.pick(window, self.row(window, good))
        self.assertEqual(window.ready.readiness.text(), 'Ready to run')
        self.pick(window, self.row(window, unknown.resolve()))
        self.assert_state(window, 'ERROR')
        self.assertIn('No_Such_Input', window.verdict.sentence.full)
        self.assertEqual(window.ready.problems.rowCount(), 1)
        self.assertNotIn('Ready to run', window.ready.readiness.text())
        self.assertTrue(window.act_run.isEnabled())
        shutil.copyfile(good, unknown)
        self.assertEqual(self.run_scenario(window), 'PASS')
        self.assertIsNone(window.suite.entry_of(unknown.resolve()).attempt)

    def test_readiness_of_a_test_that_a_run_of_its_folder_found_wrong(self):
        project = write_project(self.root / 'mixed suite')
        tests = project.parent / 'mixed'
        suite_case(tests / 'good.json', {'Out_Value': 2.1})
        header = ','.join(f'set.Unknown_{number}' for number in range(9))
        (tests / 'invalid.csv').write_text(f'time_ms,{header}\n0{",1" * 9}\n', encoding='utf-8')
        window = self.window()
        self.assertTrue(window.open_project(project))
        self.assertTrue(window.suite.open(tests))
        self.assertTrue(window.suite.run())
        wait(window.run_finished)
        settle()
        self.pick(window, window.suite.panel.items['good.json'])
        self.pick(window, window.suite.panel.items['invalid.csv'])
        self.assert_state(window, 'ERROR')
        state = window.ready.readiness.text()
        self.assertNotEqual(state, 'Ready to run')
        self.assertIn('invalid.csv', state)
        self.assertIn('9 unknown fields', state)

    def test_closing_the_folder_does_not_make_history_current_again(self):
        for shown in ('history', 'error'):
            with self.subTest(shown=shown):
                window = self.example('mapping', f'closed {shown}')
                drive = (self.folder / 'drive.json').resolve()
                self.assertTrue(window.suite.open(self.folder))
                window.add_scenario(drive)
                self.assertEqual(self.run_scenario(window), 'NOT CHECKED')
                dbc = self.folder / 'vehicle.dbc'
                good = dbc.read_bytes()
                dbc.write_bytes(b'this is not a dbc {')
                self.assertEqual(self.run_scenario(window), 'ERROR')
                if shown == 'history':
                    self.pick(window, self.row(window, drive).child(0))
                    self.assert_state(window, 'OUTDATED')
                dbc.write_bytes(good)
                self.assertTrue(window.suite.close())
                window.check_outdated()
                settle()
                self.assertEqual(window.scenario(), drive)
                if shown == 'history':
                    self.assert_state(window, 'OUTDATED')
                    self.assertTrue(window.verdict.sentence.full.startswith('History'))
                    self.assertFalse(window.act_debug.isEnabled())
                else:
                    self.assert_state(window, 'ERROR')
                    self.assertNotEqual(window.ready.readiness.text(), 'Ready to run')
                self.assertEqual(self.row(window, drive).text(1), 'ERROR')
                self.assertEqual(self.run_scenario(window), 'NOT CHECKED')
                self.assertEqual(self.row(window, drive).text(1), 'NOT CHECKED')

    def test_a_folder_that_did_not_run_does_not_show_an_individual_result(self):
        for folder, content, verdict in (('single fail', 'time_ms,set.In_Value,expect.Out_Value\n0,2,5\n', 'FAIL'),
                                         ('single error', 'time_ms,set.No_Such_Input\n0,1\n', 'ERROR')):
            with self.subTest(verdict=verdict):
                project = write_project(self.root / folder)
                tests = project.parent / 'own'
                tests.mkdir()
                (tests / 'wrong.csv').write_text(content, encoding='utf-8')
                window = self.window()
                self.assertTrue(window.open_project(project))
                window.add_scenario(tests / 'wrong.csv')
                self.assertEqual(self.run_scenario(window), verdict)
                self.assertTrue(window.suite.open(tests))
                settle()
                self.assert_state(window, 'NOT RUN')
                self.assertIsNone(window.run_data)
                self.assertIsNone(window.error)
                self.assertEqual({test.verdict for test in window.suite.tests.values()}, {'NOT RUN'})
                self.assertEqual(window.suite.panel.summary.full, '1 test: 1 NOT RUN')
                self.assertFalse(window.act_csv.isEnabled())


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestSignalNames(FollowUpCase):
    def test_calls_of_two_instances_are_told_apart(self):
        from studio.signals import NAME_ROLE
        from studio.values import Wrapped

        window = self.example('composition', 'names')
        window.add_scenario(self.folder / 'normal.csv')
        self.assertEqual(self.run_scenario(window), 'PASS')
        keys = ['call:count.alpha.Local.Compute', 'call:count.beta.Local.Compute']
        names = ['alpha.Local.Compute count', 'beta.Local.Compute count']
        self.assertEqual([window.run_data.by_key[key].label for key in keys], names)
        # A name that is already unique stays as short as it was.
        self.assertEqual(window.run_data.by_key['signal:shared'].label, 'shared')
        def legend():
            return ''.join(lane.legend_text for lane in window.scope.lanes)

        for order in (keys, keys[::-1]):
            with self.subTest(first=order[0]):
                window.scope.set_run(window.run_data, [[key] for key in order])
                settle()
                for name in names:
                    self.assertIn(name, legend())
                window.scope.remove_column(order[0])
                settle()
                self.assertIn(window.run_data.by_key[order[1]].label, legend())
                window.scope.add_column(order[0])
                settle()
                self.assertEqual(sorted(key for lane in window.scope.lane_keys() for key in lane), sorted(keys))
        for key, name in zip(keys, names):
            window.inspector.show_column(key)
            settle()
            # The instance can be read in the list: its name is not cut.
            table = window.inspector.list
            shown = [table.item(row, 0).text() for row in range(table.rowCount())]
            self.assertIn(name, shown)
            self.assertIsInstance(table.itemDelegateForColumn(0), Wrapped)
            # Check the unprefixed name before the tree shortens it to fit the platform font.
            self.assertEqual(window.signals.items[key].data(0, NAME_ROLE), 'Local.Compute count')

    def test_counters_that_differ_are_told_apart_among_the_differences(self):
        from studio.signals import KEY_ROLE

        window = self.example('composition', 'different')
        scenario = self.folder / 'normal.csv'
        rows = [line.split(',') for line in scenario.read_text(encoding='utf-8-sig').splitlines()]
        keys = []
        for instance in ('alpha', 'beta'):
            column = rows[0].index(f'expect.count.{instance}.Local.Compute')
            keys.append(f'call:count.{instance}.Local.Compute')
            for row in rows[1:]:
                row[column] = '7'
        scenario.write_text(''.join(f'{",".join(row)}\n' for row in rows), encoding='utf-8')
        window.add_scenario(scenario)
        self.assertEqual(self.run_scenario(window), 'FAIL')
        top = window.signals.tree.topLevelItem(0)
        self.assertIn('different', top.text(0))
        shown = {top.child(row).data(0, KEY_ROLE): top.child(row).text(0) for row in range(top.childCount())}
        for key, instance in zip(keys, ('alpha', 'beta')):
            self.assertIn(instance, shown[key])

    def test_every_call_and_argument_of_a_tick_can_be_read(self):
        from PySide6.QtCore import QRect, Qt
        from studio.values import PAD, Wrapped

        window = self.example('composition', 'calls')
        window.add_scenario(self.folder / 'normal.csv')
        self.assertEqual(self.run_scenario(window), 'PASS')
        window.inspector.show_column('call:count.alpha.Local.Compute')
        window.inspector.tick_section.set_open(True)
        table = window.inspector.ticks.calls
        for theme in ('light', 'dark'):
            window.set_theme(theme)
            for width in (1280, 1707, 1280):
                for tick in (0, 2):
                    with self.subTest(theme=theme, width=width, tick=tick):
                        window.resize(width, 860)
                        window.scope.set_cursor(tick)
                        for _ in range(3):
                            settle()
                        self.check_table(table, window.run_data.calls(tick), QRect, Qt, PAD, Wrapped)
        window.set_theme('system')

    def check_table(self, table, calls, QRect, Qt, PAD, Wrapped):
        metrics, texts = table.fontMetrics(), []
        self.assertTrue(calls)
        for row in range(table.rowCount()):
            # A row that is higher than the view can never be seen as a whole.
            self.assertLessEqual(table.rowHeight(row), table.viewport().height())
            for column in range(table.columnCount()):
                item = table.item(row, column)
                if item is None:
                    continue
                texts.append(item.text())
                span = table.columnSpan(row, column)
                room = sum(table.columnWidth(column + offset) for offset in range(span)) - 2 * PAD
                if isinstance(table.itemDelegateForColumn(column), Wrapped):
                    needed = metrics.boundingRect(QRect(0, 0, room, 100000), Qt.TextFlag.TextWrapAnywhere,
                                                  item.text()).height()
                    self.assertLessEqual(needed, table.rowHeight(row), item.text())
                else:
                    self.assertNotIn('\n', item.text())
                    self.assertLessEqual(metrics.horizontalAdvance(item.text()), room, item.text())
        shown = '\n'.join(texts)
        for call in calls:
            instance, _, operation = call.endpoint.partition('.')
            self.assertIn(f'{instance}: {operation}', shown)
            for name, direction, value in call.arguments:
                self.assertIn(f'{name} {direction}={value}', shown)


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestListChoices(FollowUpCase):
    def open_suite(self, folder):
        project = write_project(self.root / folder)
        self.tests = project.parent / 'release'
        suite_case(self.tests / 'good.json', {'Out_Value': 2.1})
        suite_case(self.tests / 'sub' / 'bad.json', {'Out_Value': 5})
        window = self.window()
        self.assertTrue(window.open_project(project))
        self.assertTrue(window.suite.open(self.tests))
        self.assertTrue(window.suite.run())
        wait(window.run_finished)
        settle()
        return window

    def test_a_selection_that_the_filter_hides_is_said(self):
        window = self.open_suite('filtered')
        panel = window.suite.panel
        self.pick(window, panel.items['good.json'])
        panel.only_bad.setChecked(True)
        self.assertTrue(panel.items['good.json'].isHidden())
        self.assertTrue([line for line in self.said(window) if 'good.json' in line and 'hidden' in line],
                        self.said(window))
        # The filter changes the list, not what is on the screen.
        self.assert_state(window, 'PASS')
        panel.search.setText('no such test')
        self.assertTrue([line for line in self.said(window) if 'No test matches' in line], self.said(window))
        panel.search.clear()
        panel.only_bad.setChecked(False)
        self.assertFalse([line for line in self.said(window) if 'is hidden' in line or 'No test matches' in line])
        self.assertIs(panel.tree.currentItem(), panel.items['good.json'])

    def test_the_keys_go_on_from_a_hidden_selection(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.open_suite('filtered keys')
        panel = window.suite.panel
        for key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            with self.subTest(key=key):
                self.pick(window, panel.items['good.json'])
                panel.only_bad.setChecked(True)
                panel.tree.setFocus()
                QTest.keyClick(panel.tree, key)
                wait_until(lambda: not panel.timer.isActive(), 10)
                settle()
                # The other test of the list, which did not pass.
                self.assertEqual(panel.tree.currentItem().text(0), 'bad.json')
                self.assertFalse(panel.tree.currentItem().isHidden())
                panel.only_bad.setChecked(False)

    def without_folder(self, name):
        project = write_project(self.root / name)
        self.tests = project.parent / 'release'
        suite_case(self.tests / 'good.json', {'Out_Value': 2.1})
        window = self.window()
        self.assertTrue(window.open_project(project))
        return window

    def press_run_all(self, window):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window.activateWindow()
        QTest.keyClick(window, Qt.Key.Key_F5, Qt.KeyboardModifier.ControlModifier)
        settle()

    def test_run_all_without_a_folder_leads_to_the_folder(self):
        window = self.without_folder('no folder')
        self.assertEqual(self.run_scenario(window), 'PASS')
        run, project = window.run_data, window.project
        with patch.object(window, 'ask_folder', return_value='') as asked:
            self.press_run_all(window)
            asked.assert_called_once()
        self.assertIs(window.run_data, run)
        self.assertIsNone(window.suite.folder)
        self.assertEqual(window.project, project)
        self.assert_state(window, 'PASS')
        with patch.object(window, 'ask_folder', return_value=str(self.tests)):
            self.press_run_all(window)
        self.assertEqual(window.suite.folder, self.tests.resolve())
        wait(window.run_finished)
        settle()
        self.assertEqual({test.verdict for test in window.suite.tests.values()}, {'PASS'})

    def test_the_list_says_that_run_all_needs_a_folder(self):
        from PySide6.QtWidgets import QAbstractButton

        window = self.without_folder('hint')
        offered = [button for button in window.suite.panel.findChildren(QAbstractButton)
                   if button.isVisible() and 'Ctrl+F5' in button.text()]
        self.assertEqual(len(offered), 1)
        with patch.object(window, 'ask_folder', return_value='') as asked:
            offered[0].click()
            asked.assert_called_once()
        self.assertTrue(window.suite.open(self.tests))
        settle()
        self.assertFalse(offered[0].isVisible())


if __name__ == '__main__':
    unittest.main()
