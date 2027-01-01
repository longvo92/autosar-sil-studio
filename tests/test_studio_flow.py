"""The three main jobs through real widgets and actions, with the steps that each of them takes.

A step is a button, a dialog or a field that needs an answer: a click, a drop, a field filled by typing or through
its file dialog, or a key that the job needs. Only native file dialogs, message boxes and VS Code are replaced.
The counts are those of the shortest way that the window offers; a change of the window that lowers one of them
changes the list of its steps here.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

from tests.test_studio_window import TICKS, WindowCase, drop, settle, wait, wait_until, write_project


HAVE_LOGS = all(importlib.util.find_spec(name) for name in ('can', 'cantools'))


class Steps:
    """Perform the answers that a job needs and record them."""

    def __init__(self):
        self.names = []

    def click(self, name, button):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        if not (button.isVisible() and button.isEnabled()):
            raise AssertionError(f'The button of the step "{name}" cannot be clicked')
        self.names.append(name)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        settle()

    def choose(self, name, button, text):
        """Open the menu of a button and click its entry text: two steps."""
        from PySide6.QtCore import Qt, QTimer
        from PySide6.QtTest import QTest

        menu, chosen = button.menu(), []

        def pick():
            if not menu.isVisible():
                return
            timer.stop()
            entry = next((action for action in menu.actions() if action.text() == text), None)
            chosen.append(entry is not None)
            if entry is not None:
                QTest.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(entry).center())
            menu.hide()

        # Up to PySide6 6.11 the click on the button returns after the menu is closed, later ones return at once.
        timer = QTimer()
        timer.timeout.connect(pick)
        timer.start(50)
        try:
            self.click(name, button)
            wait_until(lambda: chosen, 30)
        finally:
            timer.stop()
        if not chosen[0]:
            raise AssertionError(f'The menu has no entry "{text}"')
        self.names.append(text)

    def type(self, name, edit, text):
        from PySide6.QtTest import QTest

        if not (edit.isVisible() and edit.isEnabled()):
            raise AssertionError(f'The field of the step "{name}" cannot be filled')
        self.names.append(name)
        edit.setFocus()
        QTest.keyClicks(edit, text)

    def drop(self, name, window, path):
        # Recorded first: what the drop opens is answered before the drop returns.
        self.names.append(name)
        if not drop(window, path):
            raise AssertionError(f'The drop of the step "{name}" was refused')

    def outside(self, name):
        """A step in another program, which the Studio only starts."""
        self.names.append(name)


def answer_dialog(kind, start, drive):
    """Call start, which opens a modal dialog of a kind, and answer that dialog with drive(dialog)."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    timer, failures, answered = QTimer(), [], []
    patience = [1500]

    def look():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, kind):
            patience[0] -= 1
            if patience[0] <= 0:
                timer.stop()
            return
        timer.stop()
        try:
            drive(dialog)
            answered.append(True)
        except BaseException as exc:
            failures.append(exc)
        finally:
            if dialog.isVisible():
                dialog.reject()

    timer.timeout.connect(look)
    timer.start(20)
    start()
    # A dialog that opens after start has returned, for example from a queued drop.
    if not (answered or failures):
        wait_until(lambda: answered or failures, 30)
    timer.stop()
    if failures:
        raise failures[0]


class TestJobs(WindowCase):
    def test_new_project_to_first_plot(self):
        from scripts.scale_check import write_project as write_codegen
        from studio.dialogs import NewProjectDialog

        folder = self.root / 'job new'
        folder.mkdir()
        write_codegen(folder, 2, TICKS)
        codegen = folder / 'codegen'
        # A codegen root that comes with a scenario, as the sample does.
        shutil.copy(folder / 'scenario.csv', codegen / 'scenario.csv')
        target = Path(os.environ['ASW_SIL_STUDIO_DOCUMENTS']) / 'ASW SIL' / 'System' / 'project.json'
        window = self.window()
        steps = Steps()

        def drive(dialog):
            # Read, proposed and created without a question; the order is confirmed.
            wait_until(lambda: dialog.pages.currentIndex() == 1)
            steps.click('Use this order', dialog.action)

        answer_dialog(NewProjectDialog, lambda: steps.drop('drop folder', window, codegen), drive)
        self.assertEqual(window.project, target)
        steps.click('Run', window.ready.button)
        wait(window.run_finished)
        settle()
        self.assertIsNotNone(window.run_data, window.output.toPlainText()[-3000:])
        self.assertTrue(window.scope.lanes)
        self.assertEqual(self.messages, [])
        self.assertEqual(steps.names, ['drop folder', 'Use this order', 'Run'])

    @unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools are unavailable')
    def test_next_can_log(self):
        from scripts.studio_screenshots import write_log
        from studio.dialogs import LogScenarioDialog

        project = write_project(self.root / 'job log')
        logs = project.parent / 'logs'
        logs.mkdir()
        write_log(project, project.parent / 'good.csv', logs)
        shutil.copy(logs / 'drive.blf', logs / 'night.blf')
        window = self.window()
        window.open_project(project)

        def first(dialog):
            # The log before this one, which asked for everything.
            dialog.add_dbc(logs / 'vehicle.dbc')
            dialog.definitions.setText(str(logs / 'signals.csv'))
            dialog.warmup.setText('200')
            dialog.create_button.click()

        answer_dialog(LogScenarioDialog, lambda: window.new_log_scenario(logs / 'drive.blf'), first)
        steps = Steps()

        def drive(dialog):
            steps.click('Create scenario', dialog.create_button)

        answer_dialog(LogScenarioDialog, lambda: steps.drop('drop log', window, logs / 'night.blf'), drive)
        self.assertEqual(window.scenario(), project.parent / 'night.json')
        steps.click('Run', window.ready.button)
        wait(window.run_finished)
        settle()
        self.assertEqual(window.verdict.state, 'NOT CHECKED', window.output.toPlainText()[-3000:])
        self.assertEqual(self.messages, [])
        self.assertEqual(steps.names, ['drop log', 'Create scenario', 'Run'])

    @unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools are unavailable')
    def test_from_a_log_to_a_regression_test(self):
        folder = self.root / 'job convert'
        shutil.copytree(Path(__file__).resolve().parents[1] / 'examples' / 'mapping', folder)
        window = self.window()
        window.open_project(folder / 'project.json')
        window.add_scenario(folder / 'plug.json')
        self.assertFalse(window.act_convert.isEnabled())
        self.assertFalse(window.convert_log())
        window.add_scenario(folder / 'drive.json')
        self.assertTrue(window.act_convert.isEnabled())
        window.ask_save = lambda title, start, filters: str(folder / 'plug')
        self.assertFalse(window.convert_log())
        self.assertIn('plug.json exists already', self.messages.pop())

        proposed = []
        window.ask_save = lambda title, start, filters: proposed.append(start) or start
        window.act_convert.trigger()
        wait(window.run_finished)
        target, editor = folder / 'drive-test.json', window.case_editor
        self.assertEqual((proposed, window.scenario(), editor.path), ([str(target)], target, target))
        editor.ask_to_save = lambda: 'discard'
        wait(editor.loaded)
        self.assertEqual((editor.table.problems, editor.general), ({}, []))
        self.assertIn('input RP_Vehicle_Enable is the constant 1', window.output.toPlainText())
        # Run it, take over what came out, and it is a regression test.
        editor.show_signals(expect=['PP_Control_SpeedLimit'])
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        self.assertEqual(window.verdict.state, 'NOT CHECKED', window.output.toPlainText()[-3000:])
        editor.select([(80, 'expect', 'PP_Control_SpeedLimit')])
        editor.take_outputs()
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        self.assertEqual(window.verdict.state, 'PASS')
        self.assertEqual(self.messages, [])

        # What cannot be converted leaves no file and keeps the scenario.
        log = json.loads((folder / 'drive.json').read_text(encoding='utf-8'))
        (folder / 'broken.json').write_text(json.dumps({**log, 'dbc': ['none.dbc']}), encoding='utf-8')
        window.add_scenario(folder / 'broken.json')
        self.assertTrue(window.convert_log())
        wait(window.run_finished)
        self.assertIn('Cannot write the test case', self.messages.pop())
        self.assertEqual((window.scenario().name, (folder / 'broken-test.json').exists()), ('broken.json', False))

    def test_compare_a_new_release_with_the_old_one(self):
        project = write_project(self.root / 'job compare')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window, 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        steps = Steps()
        window.ask_folder = lambda *_: self.fail('No folder has to be chosen')
        steps.click('Save as baseline', window.verdict.action_button)
        wait(window.run_finished)
        # The new release; changing it is no step in the Studio.
        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8').replace('value + 1', 'value + 3'), encoding='utf-8')
        steps.choose('Compare with', window.compare_button, 'baselines')
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'CHANGED')
        self.assertEqual(self.messages, [])
        self.assertEqual(steps.names, ['Save as baseline', 'Compare with', 'baselines'])

    @unittest.skipUnless(os.name == 'nt', 'Debugging needs Windows')
    def test_from_fail_to_the_c_statement(self):
        project = write_project(self.root / 'job debug')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        steps, opened = Steps(), []
        with (patch('studio.mainwindow.find_vscode', return_value=Path('Code.exe')),
              patch('studio.mainwindow.open_vscode', lambda *args: opened.append(args))):
            steps.click('Debug here', window.scope.changes.debug_button)
            wait(window.run_finished)
            settle()
        session, = json.loads(opened.pop()[1].read_text(encoding='utf-8'))['launch']['configurations']
        # The faulty tick, not the first one.
        self.assertEqual(session['name'], 'Out_Value at 250 ms')
        steps.outside('F5 in VS Code')
        self.assertEqual(self.messages, [])
        self.assertEqual(steps.names, ['Debug here', 'F5 in VS Code'])


if __name__ == '__main__':
    unittest.main()
