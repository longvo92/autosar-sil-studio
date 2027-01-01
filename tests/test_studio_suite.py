"""The list of tests in the window: real runs of a folder, each result opened, debugged, repaired and run again."""
import json
import os
import unittest
from unittest.mock import patch

from tests.test_studio_window import CONTROL, HAVE_QT, WindowCase, scenario, settle, wait, wait_until, write_project


def test_case(path, wanted, **more):
    """The input is 2.0, so that the program writes 2.1 from the first tick on."""
    path.parent.mkdir(parents=True, exist_ok=True)
    steps = [{'time_ms': 0, 'set': {'In_Value': 2.0}}, {'time_ms': 100, **({'expect': wanted} if wanted else {})}]
    path.write_text(json.dumps({'steps': steps, **more}), encoding='utf-8')


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestSuiteWindow(WindowCase):
    def open(self, name):
        self.folder = self.root / name
        project = write_project(self.folder)
        self.tests = self.folder / 'release tests'
        test_case(self.tests / 'good.json', {'Out_Value': 2.1}, requirement='REQ-7')
        test_case(self.tests / 'sub' / 'bad.json', {'Out_Value': 5, 'Out_Twice': 1})
        window = self.window()
        self.assertTrue(window.open_project(project))
        return window

    def run_suite(self, window, names=None):
        self.assertTrue(window.suite.run(names), self.messages)
        wait(window.run_finished)
        settle()

    def verdicts(self, window):
        return {name: test.verdict for name, test in window.suite.tests.items()}

    def pick(self, window, item):
        window.suite.panel.tree.setCurrentItem(item)
        wait_until(lambda: not window.suite.panel.timer.isActive(), 10)
        settle()

    def regression(self, name):
        """A project with two good tests in the folder beside it, as it is opened."""
        folder = self.root / name
        project = write_project(folder)
        test_case(folder / 'tests' / 'one.json', {'Out_Value': 2.1})
        test_case(folder / 'tests' / 'sub' / 'two.json', None)
        window = self.window()
        self.assertTrue(window.open_project(project))
        return window, folder

    def test_every_code_generation_is_compared_with_the_accepted_state(self):
        window, folder = self.regression('regression')
        # The tests beside the project are there without being looked for.
        self.assertEqual(set(self.verdicts(window)), {'one.json', 'sub/two.json'})
        hint = window.suite.panel.changed_hint
        asked = []
        window.ask_text = lambda title, text, start: asked.append((text, start)) or 'R1'
        window.act_suite_accept.trigger()
        wait(window.run_finished)
        settle()
        self.assertEqual(self.messages, [])
        self.assertRegex(asked[0][1], r'^\d{4}-\d\d-\d\d$')
        base = folder / 'baselines' / 'R1'
        self.assertTrue((base / 'one.silbase').is_file() and (base / 'sub' / 'two.silbase').is_file())
        self.assertEqual((window.comparing, window.baseline_folder), (True, str(base)))
        self.assertTrue(hint.isHidden())

        # The same code is unchanged.
        self.run_suite(window)
        self.assertEqual(self.verdicts(window), {'one.json': 'PASS', 'sub/two.json': 'UNCHANGED'})

        # New code: the list names it, and one click says what it changes, also where nothing was expected.
        write_project(folder, step=3)
        window.suite.check()
        self.assertFalse(hint.isHidden())
        self.assertIn('Code changed (1 file)', hint.text())
        self.assertIn('ctrl.c', hint.toolTip())
        hint.click()
        self.assertTrue(window.engine.running and hint.isHidden())
        wait(window.run_finished)
        settle()
        self.assertTrue(hint.isHidden())
        self.assertEqual(self.verdicts(window), {'one.json': 'FAIL', 'sub/two.json': 'CHANGED'})
        self.assert_state(window, 'FAIL')
        self.assertIn('in ctrl', window.strip.location.full)

        # A name that is taken changes nothing; a failed test gets no baseline, and that is said.
        window.act_suite_accept.trigger()
        self.assertIn('exists already', self.messages.pop())
        self.assertFalse(window.engine.running)
        window.ask_text = lambda title, text, start: asked.append((text, start)) or 'R2'
        window.act_suite_accept.trigger()
        self.assertIn('1 test changed', asked[-1][0])
        wait(window.run_finished)
        settle()
        said = self.messages.pop()
        self.assertIn('1 of 2 tests have no baseline in R2', said)
        self.assertIn('one.json', said)
        self.assertTrue((folder / 'baselines' / 'R2' / 'sub' / 'two.silbase').is_file())
        self.assertTrue((base / 'sub' / 'two.silbase').is_file())
        self.run_suite(window)
        self.assertEqual(self.verdicts(window), {'one.json': 'FAIL', 'sub/two.json': 'UNCHANGED'})
        self.assertEqual(sorted(path.name for path in (folder / 'baselines').iterdir()), ['R1', 'R2'])

        # The offer belongs to this folder of tests.
        write_project(folder, step=4)
        window.suite.check()
        self.assertFalse(hint.isHidden())
        window.act_suite_close.trigger()
        self.assertTrue(hint.isHidden())

    def test_a_baseline_that_was_not_finished_is_not_used(self):
        window, folder = self.regression('unfinished')
        window.ask_text = lambda *_: 'R1'
        source = folder / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8').replace('++runs;', 'missing_name++;'), encoding='utf-8')
        window.act_suite_accept.trigger()
        wait(window.run_finished)
        settle()
        self.assertIn('is not used', ' '.join(self.messages))
        self.messages.clear()
        self.assertFalse(window.comparing)
        self.assertEqual(list((folder / 'baselines').iterdir()), [])
        # Cancel asks for nothing else.
        window.ask_text = lambda *_: ''
        window.act_suite_accept.trigger()
        self.assertFalse(window.engine.running)

    def test_the_first_test_case_makes_the_folder_of_tests(self):
        window = self.window()
        project = write_project(self.root / 'first test')
        window.open_project(project)
        self.assertIsNone(window.suite.folder)
        window.new_test_case()
        editor, proposed = window.case_editor, []
        wait(editor.loaded)
        editor.ask_save = lambda title, start, kinds: proposed.append(start) or start
        self.assertTrue(editor.save())
        self.assertEqual(proposed, [str(project.parent / 'tests' / 'test.json')])
        self.assertEqual((window.suite.folder, list(window.suite.tests)),
                         ((project.parent / 'tests').resolve(), ['test.json']))
        # Closed by the user it stays closed.
        self.assertTrue(window._close_editor())
        window.act_suite_close.trigger()
        window.open_project(project)
        self.assertIsNone(window.suite.folder)

    def test_run_look_repair_and_run_again(self):
        window = self.open('repair')
        self.assertEqual(window.suite.panel.folders, {})
        self.assertFalse(window.act_suite_run.isEnabled())
        test_case(self.tests / 'silent.json', None)
        (self.tests / 'broken.json').write_text('{"steps": [', encoding='utf-8')
        scenario(self.tests / 'sub' / 'table.csv', expected=1)
        with patch.object(window, 'ask_folder', return_value=str(self.tests)):
            window.act_suite_open.trigger()
        self.assertFalse(window.suite_dock.isHidden())
        self.assertEqual(set(self.verdicts(window).values()), {'NOT RUN'})
        self.assertTrue(window.act_suite_run.isEnabled())
        window.act_suite_run.trigger()
        wait(window.run_finished)
        settle()
        self.assertEqual(self.verdicts(window), {'broken.json': 'ERROR', 'good.json': 'PASS', 'silent.json': 'NOT CHECKED',
                                                 'sub/bad.json': 'FAIL', 'sub/table.csv': 'PASS'}, window.output.toPlainText())
        panel = window.suite.panel
        self.assertEqual(panel.summary.full, '5 tests: 1 ERROR, 1 FAIL, 1 NOT CHECKED, 2 PASS')
        self.assertEqual(panel.folders['sub'].text(1), '1 of 2 good')
        # An error has no curves, but its reason is on the screen.
        self.assertEqual((panel.current(), window.verdict.state), ('broken.json', 'ERROR'))
        self.assertIn('Expecting', window.ready.log.toPlainText())
        self.assertFalse(window.suite_dock.isHidden())
        # The next ones have, with the cursor on the first difference.
        window.act_suite_next.trigger()
        self.assertEqual((panel.current(), window.verdict.state), ('silent.json', 'NOT CHECKED'))
        window.act_suite_next.trigger()
        self.assert_state(window, 'FAIL')
        self.assertEqual((window.scenario().name, window.run_data.time_ms(window.scope.cursor)), ('bad.json', 100))
        self.assertTrue(window.act_debug.isEnabled())
        bad = panel.items['sub/bad.json']
        self.assertEqual({bad.child(row).text(0): bad.child(row).text(1) for row in range(bad.childCount())},
                         {'Out_Value': '100 ms', 'Out_Twice': '100 ms'})
        twice = next(bad.child(row) for row in range(2) if bad.child(row).text(0) == 'Out_Twice')
        window.scope.set_cursor(0)
        self.pick(window, twice)
        self.assertEqual((window.inspector.column.name, window.scope.cursor), ('Out_Twice', 10))
        if os.name == 'nt':
            with patch('studio.mainwindow.find_vscode', return_value='code'), \
                    patch('studio.mainwindow.open_vscode') as opened:
                window.act_debug.trigger()
                wait(window.run_finished)
            opened.assert_called_once()
        self.assert_state(window, 'FAIL')
        self.pick(window, panel.items['good.json'])
        self.assert_state(window, 'PASS')
        self.assertEqual(window.outdated, [])

        # A repaired test that runs alone with F5 is good in the list as well.
        self.pick(window, bad)
        test_case(self.tests / 'sub' / 'bad.json', {'Out_Value': 2.1, 'Out_Twice': 42})
        window.suite.check()
        self.assertIn('outdated', bad.text(1))
        self.assertEqual(self.run_scenario(window), 'PASS')
        self.assertEqual((window.suite.tests['sub/bad.json'].good, bad.childCount(), bad.text(1)), (True, 0, 'PASS'))
        self.assertFalse(window.act_suite_report.isEnabled())
        # Only the others run again, and the results of the good ones stay.
        kept = window.suite.tests['good.json'].file
        (self.tests / 'broken.json').unlink()
        window.suite.rescan()
        self.assertEqual(window.suite.not_good(), ['silent.json'])
        window.act_suite_bad.trigger()
        wait(window.run_finished)
        settle()
        self.assertIn('--test=silent.json', window.output.toPlainText().splitlines()[0])
        self.assertTrue(kept.is_file())
        self.assertEqual(len([test for test in window.suite.tests.values() if test.good]), 3)

    def test_nothing_looks_good_that_is_not_current(self):
        window = self.open('current')
        window.suite.open(self.tests)
        self.run_suite(window)
        self.assertEqual(self.verdicts(window), {'good.json': 'PASS', 'sub/bad.json': 'FAIL'})
        source = self.folder / 'ctrl.c'
        source.write_text(CONTROL % {'step': 2}, encoding='utf-8')
        window.suite.check()
        panel = window.suite.panel
        self.assertEqual(panel.items['good.json'].text(1), 'PASS (outdated)')
        self.assertEqual(panel.summary.full, '2 tests: 2 outdated')
        self.assertEqual(len(window.suite.not_good()), 2)
        # A test that is opened says so as well.
        self.pick(window, panel.items['good.json'])
        self.assert_state(window, 'OUTDATED')
        self.run_suite(window)
        self.assertEqual(self.verdicts(window), {'good.json': 'FAIL', 'sub/bad.json': 'FAIL'})
        # A program that cannot be built leaves no verdict behind.
        source.write_text('this is no C;\n', encoding='utf-8')
        self.run_suite(window)
        self.assertEqual(set(self.verdicts(window).values()), {'NOT RUN'})
        self.assert_state(window, 'ERROR')
        self.assertFalse(window.act_suite_report.isEnabled())
        self.assertEqual(self.messages, [])

    def test_filter_stop_report_and_the_next_session(self):
        window = self.open('session')
        window.suite.open(self.tests)
        # Stopped at once: nothing has a verdict, and the window can run again.
        self.assertTrue(window.suite.run())
        self.assertFalse(window.act_suite_run.isEnabled())
        window.act_stop.trigger()
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'STOPPED')
        self.assertEqual(set(self.verdicts(window).values()), {'NOT RUN'})
        self.run_suite(window)
        # The filter says nothing about a run that the stopped one spoiled, so what this run gave is checked first. An
        # engine that was stopped may still hold the work directory, and then no test runs.
        said = f'{window.verdict.sentence.full}\n{window.output.toPlainText()[-3000:]}'
        self.assertEqual({name: (test.verdict, test.outdated) for name, test in window.suite.tests.items()},
                         {'good.json': ('PASS', ''), 'sub/bad.json': ('FAIL', '')}, said)
        panel = window.suite.panel
        hidden = lambda: [name for name in window.suite.tests if panel.items[name].isHidden()]  # noqa: E731
        panel.only_bad.setChecked(True)
        self.assertEqual(hidden(), ['good.json'], said)
        panel.only_bad.setChecked(False)
        for text, rest in (('req-7', ['sub/bad.json']), ('twice', ['good.json']), ('', [])):
            panel.search.setText(text)
            self.assertEqual(hidden(), rest)
        target = self.root / 'saved.html'
        with patch.object(window, 'ask_save', return_value=str(target)), patch.object(window, 'open_path') as opened:
            window.act_suite_report.trigger()
        self.assertIn('sub/bad.json', target.read_text(encoding='utf-8'))
        opened.assert_called_once_with(target)
        folder = window.suite.tests['good.json'].file.parents[1]
        self.assertTrue(folder.is_dir())
        window.close()
        self.assertFalse(folder.exists())
        other = self.window()
        other.open_project(self.folder / 'project.json')
        self.assertEqual((other.suite.folder, list(other.suite.tests)), (self.tests, ['good.json', 'sub/bad.json']))
        self.assertFalse(other.suite_dock.isHidden())
        # A folder that is gone is no reason for a message with every start.
        other.act_suite_close.trigger()
        self.assertEqual((other.suite.tests, other.scenario() in other.scenario_paths), ({}, True))
        self.assertEqual(self.messages, [])

    def test_baselines_of_subfolders(self):
        window = self.open('compared')
        window.suite.open(self.tests)
        self.run_suite(window, ['good.json'])
        (self.tests / 'sub' / 'bad.json').unlink()
        test_case(self.tests / 'sub' / 'same.json', {'Out_Value': 2.1})
        window.suite.rescan()
        base = self.folder / 'baselines'
        window.choose_scenario(self.tests / 'sub' / 'same.json')
        self.assertTrue(window.save_baseline())
        wait(window.run_finished)
        saved = base / 'sub' / 'same.silbase'
        self.assertTrue(saved.is_file())
        self.assertEqual(window.baseline_folder, str(base))
        with patch.object(window, 'ask_folder', return_value=str(base)):
            self.assertTrue(window.choose_baseline(), self.messages)
        wait(window.run_finished)
        self.assertEqual(window.run_data.baseline_info['verdict'], 'UNCHANGED')
        window._fill_compare_menu()
        self.assertIn(str(base), [action.data() for action in window.compare_menu.actions()])
        self.run_suite(window)
        self.assertEqual(self.verdicts(window), {'good.json': 'PASS', 'sub/same.json': 'PASS'})
        same = window.suite.tests['sub/same.json']
        self.assertEqual(same.result['baseline'], 'UNCHANGED')
        # The single run finds the same file, although it is in a subfolder.
        window.suite.show('sub/same.json')
        self.assertFalse(window._baseline_is_missing())
        self.assertEqual(self.run_scenario(window), 'PASS')
        self.assertEqual(window.run_data.baseline_info['verdict'], 'UNCHANGED')
        # Another baseline is another judgement.
        self.run_suite(window)
        self.assertTrue(window.suite.tests['sub/same.json'].good)
        saved.write_bytes(b'x' + saved.read_bytes())
        window.suite.check()
        self.assertIn('same.silbase changed', window.suite.tests['sub/same.json'].outdated)
        self.assertTrue(window.suite.tests['good.json'].good)

    def test_a_test_that_is_opened_during_the_run(self):
        window = self.open('during')
        window.suite.open(self.tests)
        self.run_suite(window)
        for number in range(12):
            test_case(self.tests / f'more {number}.json', {'Out_Value': 2.1})
        self.assertTrue(window.suite.run())
        test = window.suite.tests['good.json']
        wait_until(lambda: test.result is not None)
        self.assertTrue(window.engine.running)
        window.suite.panel.select('good.json')
        window.suite.show('good.json')
        self.assertEqual((window.run_context['file'], window.verdict.state), (test.file, 'RUNNING'))
        # After the run the bar tells the result of the shown test.
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'PASS')

    def test_every_test_keeps_its_own_view(self):
        window = self.open('views')
        (self.tests / 'broken.json').write_text('{', encoding='utf-8')
        window.suite.open(self.tests)
        self.run_suite(window)
        show = window.suite.show
        show('good.json')
        window.scope.set_cursor(7)
        window.scope.add_column(next(key for key in window.run_data.by_key if 'Out_High' in str(key)))
        lanes = window.scope.lane_keys()
        show('broken.json')
        show('sub/bad.json')
        self.assertEqual(window.scope.cursor, 10)
        self.assertNotEqual(window.scope.lane_keys(), lanes)
        show('broken.json')
        show('good.json')
        self.assertEqual((window.scope.lane_keys(), window.scope.cursor), (lanes, 7))

    def test_old_results_are_removed_but_not_those_in_use(self):
        from studio.session import project_folder

        window = self.open('old')
        window.suite.open(self.tests)
        self.run_suite(window)
        test = window.suite.tests['good.json']
        used, base = test.file.parents[1], project_folder(window.project)
        left = base / 'tests-0-1'
        left.mkdir()
        for folder in (used, left):
            os.utime(folder, (1, 1))
        self.run_suite(window, ['sub/bad.json'])
        self.assertTrue(test.file.is_file())
        self.assertFalse(left.exists())
