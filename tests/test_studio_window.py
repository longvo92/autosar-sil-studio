"""The window without a display: real runs of the command line, verdicts, navigation, state and export."""
import csv
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HAVE_QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'pyqtgraph', 'numpy'))
TICKS = 40

if HAVE_QT:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    if os.name == 'nt':
        os.environ.setdefault('QT_QPA_FONTDIR', str(Path(os.environ['WINDIR']) / 'Fonts'))


CONTROL = '''#include "Rte.h"

void Step(void)
{
    uint16 value = 0;
    static uint16 runs = 0;
    (void)Rte_Read_In_Value(&value);
    ++runs;
    Rte_IrvWrite_Step_Count(runs);
    (void)Rte_Write_Out_Value((uint16)(value + %(step)d));
    (void)Rte_Write_Out_High((boolean)(value > 20u));
}
'''
SINK = '''#include "Rte.h"

void Run(void)
{
    uint16 value = 0;
    (void)Rte_Read_In_Value(&value);
    (void)Rte_Write_Out_Twice((uint16)(2u * value));
}
'''


def port(direction, name, type_name):
    return {'direction': direction, 'api': f'Rte_{direction.title()}_{name.replace(".", "_")}', 'type': type_name}


def write_project(folder, step=1):
    """ctrl adds step to the input (physical = raw / 10) and flags large values; sink doubles the result."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'ctrl.c').write_text(CONTROL % {'step': step}, encoding='utf-8')
    (folder / 'sink.c').write_text(SINK, encoding='utf-8')
    tenth = {'numerator': ['0', '1'], 'denominator': '10'}
    manifest = {
        'components': {
            'ctrl': {'sources': ['ctrl.c'],
                     'sr': {'In.Value': port('read', 'In.Value', 'uint16'),
                            'Out.Value': port('write', 'Out.Value', 'uint16'),
                            'Out.High': port('write', 'Out.High', 'boolean')},
                     'irv': {'Count': {'access': [['Step', 'write']]}}},
            'sink': {'sources': ['sink.c'],
                     'sr': {'In.Value': port('read', 'In.Value', 'uint16'),
                            'Out.Twice': port('write', 'Out.Twice', 'uint16')}}},
        'signals': {
            'In_Value': {'readers': ['ctrl.In.Value'], 'scaling': tenth},
            'Out_Value': {'writer': 'ctrl.Out.Value', 'readers': ['sink.In.Value'], 'scaling': tenth},
            'Out_High': {'writer': 'ctrl.Out.High', 'readers': []},
            'Out_Twice': {'writer': 'sink.Out.Twice', 'readers': []}},
        'services': {},
        'schedule': [{'instance': 'ctrl', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0},
                     {'instance': 'sink', 'runnable': 'Run', 'event': 'periodic', 'period_ms': 10, 'order': 1}],
        'scenario': 'good.csv'}
    path = folder / 'project.json'
    path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    scenario(folder / 'good.csv', expected=step)
    scenario(folder / 'open.csv')
    scenario(folder / 'wrong.csv', expected=step, wrong={25: 999})
    return path


def scenario(path, expected=None, wrong=None):
    header = ['time_ms', 'set.In_Value'] + ([] if expected is None else ['expect.Out_Value'])
    lines = [','.join(header)]
    for tick in range(TICKS):
        row = [tick * 10, tick] + ([] if expected is None else [(wrong or {}).get(tick, tick + expected)])
        lines.append(','.join(map(str, row)))
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def wait(signal, seconds=300):
    """Process events until a signal arrives."""
    from PySide6.QtCore import QEventLoop, QTimer

    loop, timer, arrived = QEventLoop(), QTimer(), []

    def arrive(*_):
        arrived.append(True)
        loop.quit()

    signal.connect(arrive)
    timer.setSingleShot(True)
    timer.timeout.connect(loop.quit)
    timer.start(seconds * 1000)
    loop.exec()
    timer.stop()
    signal.disconnect(arrive)
    if not arrived:
        raise AssertionError('Timed out waiting for a signal')


def wait_until(condition, seconds=300):
    from PySide6.QtCore import QEventLoop, QTimer

    loop, poll, limit = QEventLoop(), QTimer(), QTimer()
    poll.timeout.connect(lambda: condition() and loop.quit())
    limit.setSingleShot(True)
    limit.timeout.connect(loop.quit)
    poll.start(20)
    limit.start(seconds * 1000)
    if not condition():
        loop.exec()
    poll.stop()
    limit.stop()
    if not condition():
        raise AssertionError('Timed out waiting for a condition')


def settle():
    from PySide6.QtWidgets import QApplication

    for _ in range(3):
        QApplication.processEvents()


def drop(window, *paths, on=None):
    """Drag files from another program onto a widget of the window and let go; return whether it took them."""
    from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
    from PySide6.QtWidgets import QApplication

    target = on or window
    position = target.mapTo(window, target.rect().center())
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    what = (Qt.DropAction.CopyAction, data, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    # Sent to the native window, so that Qt picks the widget below the pointer as for a real drag.
    handle = window.windowHandle()
    enter = QDragEnterEvent(position, *what)
    QApplication.sendEvent(handle, enter)
    QApplication.sendEvent(handle, QDragMoveEvent(position, *what))
    release = QDropEvent(QPointF(position), *what)
    release.setAccepted(False)
    QApplication.sendEvent(handle, release)
    settle()
    return release.isAccepted()


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class WindowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        from studio.app import apply_style

        cls.application = QApplication.instance() or QApplication(['tests'])
        apply_style(cls.application)
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        # A project folder with spaces and letters outside ASCII.
        cls.root = Path(temp.name).resolve() / 'my project - thử nghiệm ä'
        cls.root.mkdir()
        previous = os.environ.get('ASW_SIL_STUDIO_HOME')
        os.environ['ASW_SIL_STUDIO_HOME'] = str(cls.root / 'home')

        def restore():
            if previous is None:
                os.environ.pop('ASW_SIL_STUDIO_HOME', None)
            else:
                os.environ['ASW_SIL_STUDIO_HOME'] = previous

        cls.addClassCleanup(restore)

    def window(self):
        from studio.app import dispose
        from studio.mainwindow import MainWindow

        window = MainWindow()
        self.messages = []
        window.message = lambda text, *_: self.messages.append(text)
        window.resize(1280, 800)
        window.show()
        settle()

        def close():
            if window.engine.running:
                window.engine.stop()
                wait(window.run_finished)
            dispose(window)

        self.addCleanup(close)
        return window

    def run_scenario(self, window, name=None, **options):
        if name:
            window.add_scenario(window.project.parent / name)
        self.assertTrue(window.run(**options), 'The run did not start')
        wait(window.run_finished)
        settle()
        return window.verdict.state

    def assert_state(self, window, state):
        self.assertEqual(window.verdict.state, state,
                         f'{window.verdict.sentence.full}\n{window.output.toPlainText()[-3000:]}')
        self.assertEqual(window.verdict.word.text(), state)
        self.assertFalse(window.verdict.icon.pixmap().isNull())
        green = '#e2f0da' in window.verdict.styleSheet()
        self.assertEqual(green, state in ('PASS', 'UNCHANGED'), 'Only a passed or unchanged run may look green')


class TestVerdicts(WindowCase):
    def test_pass_shows_values_runnables_and_units(self):
        from PySide6.QtCore import Qt
        from studio.values import PHYSICAL, RAW

        project = write_project(self.root / 'pass')
        window = self.window()
        self.assert_state(window, 'NO PROJECT')
        self.assertFalse(window.act_run.isEnabled())
        self.assertTrue(window.open_project(project))
        self.assert_state(window, 'NOT RUN')
        self.assertIn('Press Run (F5)', window.ready.note.text())
        self.assertEqual(window.scenario().name, 'good.csv')
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        self.assertIn('All 1 expected signals match', window.verdict.sentence.full)
        self.assertFalse(window.verdict.go_button.isVisible())
        self.assertIs(window.center.currentWidget(), window.scope)
        # The judged signal is plotted first and its box is checked in the list.
        self.assertEqual(window.scope.lane_keys(), [['signal:Out_Value']])
        checked = [item.checkState(0) for item in window.signals.items['signal:Out_Value']]
        self.assertEqual(checked, [Qt.CheckState.Checked] * 2)

        window.scope.set_cursor(12)
        table = window.values.values
        self.assertEqual((table.item(0, RAW).text(), table.item(0, PHYSICAL).text()), ('13', '1.3'))
        self.assertEqual([window.values.runnables.item(row, 2).text() for row in range(2)], ['Step', 'Run'])
        self.assertIn('A: 120 ms (tick 12)', window.scope.readout.text())
        lane, = window.scope.lanes
        self.assertEqual(lane.curves[-1][2].max(), 4.0)
        window.scope.units.setCurrentIndex(1)
        lane, = window.scope.lanes
        self.assertEqual(lane.curves[-1][2].max(), 40.0)
        self.assertIn('raw', window.values.title.text())
        window.scope.units.setCurrentIndex(0)

        # An enumeration or boolean has texts on its axis.
        window.signals.items['signal:Out_High'][0].setCheckState(0, Qt.CheckState.Checked)
        axis = window.scope.lanes[1].axis
        self.assertEqual(axis.tickStrings([0, 1], 1, 1), ['FALSE', 'TRUE'])
        self.assertEqual(axis.tickValues(-0.5, 1.5, 100), [(1.0, [0, 1])])
        window.signals.items['signal:Out_High'][0].setCheckState(0, Qt.CheckState.Unchecked)
        self.assertEqual(window.scope.lane_keys(), [['signal:Out_Value']])
        window.scope.remove_column('signal:Out_Value')
        self.assertTrue(window.scope.empty.isVisible())
        self.assertIn('Check signals in the list', window.scope.empty.text())
        self.assertFalse(window.act_csv.isEnabled())
        window.scope.add_column('signal:Out_Value')
        self.assertFalse(window.scope.empty.isVisible())

        window.signals.search.setText('twice')
        self.assertEqual(window.signals.visible_keys(), ['signal:Out_Twice'])
        window.signals.search.setText('')
        window.signals.marked_only.setChecked(True)
        self.assertEqual(window.signals.visible_keys(), [])
        window.signals.marked_only.setChecked(False)

    def test_fail_jump_to_the_mismatch_and_outdated(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.values import EXPECTED

        project = write_project(self.root / 'fail')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        self.assertEqual(window.verdict.go_button.text(), 'Go to first mismatch')
        self.assertEqual(window.verdict.sentence.full,
                         'At 250 ms Out_Value is 2.6, expected 99.9; written by ctrl.')
        self.assertEqual(window.mismatches.table.rowCount(), 1)
        self.assertEqual(window.mismatches.table.item(0, 2).text(), '250 ms')
        window.signals.marked_only.setChecked(True)
        self.assertEqual(window.signals.visible_keys(), ['signal:Out_Value'])
        window.signals.marked_only.setChecked(False)

        window.scope.remove_column('signal:Out_Value')
        QTest.mouseClick(window.verdict.go_button, Qt.MouseButton.LeftButton)
        self.assertEqual((window.scope.cursor, window.scope.lane_of('signal:Out_Value')), (25, 0))
        self.assertIs(window.tabs.currentWidget(), window.connections)
        self.assertEqual(window.connections.center_title, 'ctrl')
        self.assertEqual(window.values.values.item(0, EXPECTED).text(), '99.9')
        low, high = window.scope.x_range
        self.assertTrue(low <= 250 <= high)
        window.scope.set_cursor(0)
        window.act_next.trigger()
        self.assertEqual(window.scope.cursor, 25)
        window.scope.set_cursor(0)
        window.mismatches.table.cellDoubleClicked.emit(0, 0)
        self.assertEqual(window.scope.cursor, 25)
        QTest.mouseClick(window.verdict.assumptions_button, Qt.MouseButton.LeftButton)
        self.assertIs(window.tabs.currentWidget(), window.assumptions)

        source = project.parent / 'ctrl.c'
        text = source.read_text()
        source.write_text(text + '/* changed */\n')
        window.check_outdated()
        self.assert_state(window, 'OUTDATED')
        self.assertIn('This FAIL result is of an earlier state: ctrl.c changed', window.verdict.sentence.full)
        source.write_text(text)
        window.check_outdated()
        self.assert_state(window, 'FAIL')
        window.add_scenario(project.parent / 'good.csv')
        self.assert_state(window, 'OUTDATED')
        self.assertIn('good.csv is selected now', window.verdict.sentence.full)
        window.add_scenario(project.parent / 'wrong.csv')
        self.assert_state(window, 'FAIL')
        window.run_settings.warmup_ms = '300'
        window.check_outdated()
        self.assert_state(window, 'OUTDATED')
        self.run_scenario(window)
        # The warm-up now hides the wrong value.
        self.assert_state(window, 'PASS')
        self.assertIn('ticks before 300 ms are not judged', window.verdict.sentence.full)

    def test_not_checked_baseline_unchanged_changed_and_errors(self):
        project = write_project(self.root / 'base')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window, 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        self.assertIn('Nothing was compared', window.verdict.sentence.full)

        baseline = project.parent / 'base line'
        baseline.mkdir()
        window.ask_folder = lambda *_: str(baseline)
        self.assertTrue(window.save_baseline())
        wait(window.run_finished)
        self.assertTrue((baseline / 'open.silbase').is_file())
        stored = (baseline / 'open.silbase').read_bytes()
        self.assertFalse(window.save_baseline())
        self.assertIn('never replaced', self.messages[-1])
        self.assertEqual((baseline / 'open.silbase').read_bytes(), stored)

        window.act_compare.trigger()
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'UNCHANGED')
        self.assertIn('does not prove that they are correct', window.verdict.sentence.full)

        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text().replace('value + 1', 'value + 3'))
        self.run_scenario(window)
        self.assert_state(window, 'CHANGED')
        self.assertEqual(window.verdict.go_button.text(), 'Go to first change')
        self.assertIn('At 0 ms Out_Value is 0.3, in the baseline 0.1', window.verdict.sentence.full)
        window.go_to_first()
        self.assertEqual(window.connections.center_title, 'ctrl')
        lane = window.scope.lanes[window.scope.lane_of('signal:Out_Value')]
        self.assertIn('baseline', [role for role, *_ in lane.curves])

        # A compiler error: the file and line are shown, never a traceback, and nothing of the old result.
        source.write_text(source.read_text().replace('++runs;', '++runs; missing_name = 1;'))
        self.run_scenario(window)
        self.assert_state(window, 'ERROR')
        self.assertIn('ctrl.c', window.verdict.sentence.full)
        self.assertRegex(window.verdict.sentence.full, r'ctrl\.c[(:]\d+')
        self.assertIn('missing_name', window.verdict.sentence.full)
        self.assertNotIn('Traceback', window.ready.note.text() + window.verdict.sentence.full)
        self.assertIn('missing_name', window.ready.note.text())
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assertTrue(window.ready.log.isVisible())
        self.assertIn('missing_name', window.ready.log.toPlainText())
        # The log stands at the error line, not at its beginning.
        self.assertIn('missing_name', window.ready.log.textCursor().block().text())
        cursor = window.ready.log.cursorRect()
        self.assertTrue(window.ready.log.viewport().rect().contains(cursor.center()), cursor)
        self.assertFalse(window.signal_dock.isVisible() or window.value_dock.isVisible()
                         or window.bottom_dock.isVisible())
        self.assertIsNone(window.run_data)
        self.assertEqual(window.scope.lane_keys(), [])
        self.assertIsNone(window.verdict.go_button.isVisible() or None)

    def test_the_result_of_another_scenario_is_refused(self):
        project = write_project(self.root / 'other')
        window = self.window()
        window.open_project(project)
        window.add_scenario(project.parent / 'wrong.csv')
        start = window.engine.start
        # As if another process had written the file of this run.
        window.engine.start = lambda arguments: start([str(project.parent / 'good.csv') if str(item).endswith(
            'wrong.csv') else item for item in arguments])
        self.run_scenario(window)
        self.assert_state(window, 'ERROR')
        self.assertIn('belongs to the scenario good.csv', window.verdict.sentence.full)
        self.assertIsNone(window.run_data)
        self.assertEqual(list(window.home.rglob('*.silrun')), [])

    @unittest.skipUnless(os.name == 'nt', 'Debugging needs Windows')
    def test_debug_here(self):
        from studio.session import debug_workspace

        project = write_project(self.root / 'debug')
        window = self.window()
        window.open_project(project)
        self.assertFalse(window.act_debug.isEnabled())
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        self.assertTrue(window.act_debug.isEnabled())
        self.assertIn('ctrl writes Out_Value', window.act_debug.toolTip())
        opened = []

        def prepare():
            self.assertTrue(window.debug_here())
            self.assert_state(window, 'RUNNING')
            wait(window.run_finished)
            settle()
            # The result and its verdict stay on the screen.
            self.assert_state(window, 'PASS')
            session, = json.loads(opened.pop()[1].read_text(encoding='utf-8'))['launch']['configurations']
            return session['name']

        with (patch('studio.mainwindow.find_vscode', return_value=Path('Code.exe')),
              patch('studio.mainwindow.open_vscode', lambda *args: opened.append(args))):
            window.scope.set_cursor(12)
            self.assertEqual(prepare(), 'Out_Value at 120 ms')
            self.assertIn('press F5', window.output.toPlainText())
            window._select('irv:ctrl.Count')
            self.assertEqual(prepare(), 'ctrl.Count at 120 ms')
            window.values.runnables.cellClicked.emit(1, 0)
            self.assertEqual(prepare(), 'sink.Run at 120 ms')
            self.assertEqual((opened, self.messages), ([], []))

            # The target follows real clicks and the connections, also back to a signal that stayed current.
            from PySide6.QtCore import Qt
            from PySide6.QtTest import QTest

            tree, item = window.signals.tree, window.signals.items['signal:Out_Twice'][0]
            tree.scrollToItem(item)
            for _ in range(2):
                QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=tree.visualItemRect(item).center())
                self.assertEqual(window.debug_target[0], 'signal:Out_Twice')
                window.values.runnables.cellClicked.emit(0, 0)
                self.assertEqual(window.debug_target[0], 'runnable:ctrl.Step')
            window._select('signal:Out_Value')
            window._select('signal:Out_High')
            window.connections.back.click()
            self.assertEqual(window.debug_target[0], 'signal:Out_Value')
            window.connections.show_component('sink')
            self.assertFalse(window.act_debug.isEnabled())

            window._select('signal:In_Value')
            self.assertFalse(window.act_debug.isEnabled())
            self.assertIn('an input that the scenario sets', window.act_debug.toolTip())
            self.assertFalse(window.debug_here())

            # The ticks of an outdated result may not fit the code that would be built.
            window._select('signal:Out_Value')
            source = project.parent / 'ctrl.c'
            source.write_text(source.read_text(encoding='utf-8') + '\n', encoding='utf-8')
            self.assertFalse(window.debug_here())
            self.assertIn('outdated', self.messages.pop())
            self.assertEqual(opened, [])

        self.run_scenario(window)
        with patch('studio.mainwindow.find_vscode', return_value=None):
            self.assertTrue(window.debug_here())
            wait(window.run_finished)
        message = self.messages.pop()
        self.assertIn('VS Code was not found', message)
        self.assertIn(str(debug_workspace(project)), message)

    def test_open_problems_are_messages(self):
        window = self.window()
        other = self.root / 'other.json'
        other.write_text('{"a": 1}', encoding='utf-8')
        self.assertFalse(window.open_project(other))
        self.assertFalse(window.open_project(self.root / 'missing.json'))
        self.assertIn('is not a project file', self.messages[0])
        self.assertIn('Cannot read the project', self.messages[1])
        self.assert_state(window, 'NO PROJECT')

    @unittest.skipUnless(os.name == 'nt', 'The running test program is found by its locked executable')
    def test_stop_ends_the_test_program_as_well(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.session import project_folder

        project = write_project(self.root / 'stop')
        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text().replace('++runs;', 'volatile int forever = 1; while (forever) {}'))
        window = self.window()
        window.open_project(project)
        self.assertIs(window.run_button.defaultAction(), window.act_run)
        QTest.mouseClick(window.ready.button, Qt.MouseButton.LeftButton)
        self.assertFalse(window.act_run.isEnabled())
        self.assertTrue(window.act_stop.isEnabled())
        self.assert_state(window, 'RUNNING')
        self.assertEqual(window.run_button.actions(), [window.act_stop])
        self.assertIs(window.run_button.defaultAction(), window.act_stop)
        self.assertIn('Stop', window.ready.button.text())
        self.assertIn('a run is active', window.act_run.toolTip())
        self.assertRegex(window.ready.progress.text(), r'^(Generating code and test data|Building|Replaying|Working)  ')
        for dock in (window.signal_dock, window.value_dock, window.bottom_dock):
            self.assertFalse(dock.isVisible())
        # No drop while a run is active.
        self.assertFalse(drop(window, project.parent / 'good.csv'))
        window.open_dropped([str(project.parent / 'open.csv')])
        self.assertEqual(window.scenario().name, 'good.csv')
        work = project_folder(project) / 'w'

        def locked():
            for program in work.glob('native-*/sil_demo.exe'):
                try:
                    with program.open('r+b'):
                        pass
                except PermissionError:
                    return True
                except OSError:
                    pass
            return False

        # The replay is running once its executable cannot be opened for writing.
        wait_until(locked)
        self.assertIn('Replaying', window.ready.progress.text())
        QTest.mouseClick(window.run_button, Qt.MouseButton.LeftButton)
        wait(window.run_finished, 60)
        self.assert_state(window, 'STOPPED')
        self.assertTrue(window.act_run.isEnabled())
        self.assertIs(window.run_button.defaultAction(), window.act_run)
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assertIn('stopped', window.ready.note.text())
        self.assertEqual(window.ready.progress.text(), '')
        wait_until(lambda: not locked(), 30)
        shutil.rmtree(work)


class TestViews(WindowCase):
    """One run; scope, connections, persisted state and export."""

    def shown(self, name):
        from studio.model import Run

        project = write_project(self.root / name)
        window = self.window()
        window.open_project(project)
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        self.assertIsInstance(window.run_data, Run)
        return window, project

    def point(self, window, lane, time):
        from PySide6.QtCore import QPointF

        box = window.scope.lanes[lane].box
        low, high = box.viewRange()[1]
        return window.scope.view.mapFromScene(box.mapViewToScene(QPointF(time, (low + high) / 2)))

    def mouse(self, window, kind, position, button, buttons, modifiers=None):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from PySide6.QtWidgets import QApplication

        viewport = window.scope.view.viewport()
        event = QMouseEvent(kind, QPointF(position), QPointF(viewport.mapToGlobal(position)), button, buttons,
                            modifiers or Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(viewport, event)
        settle()

    def test_mouse_and_keys(self):
        from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication

        window, _ = self.shown('mouse')
        scope = window.scope
        left, nobody = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        QTest.mouseClick(scope.view.viewport(), left, pos=self.point(window, 0, 205))
        self.assertEqual(scope.cursor, 20)
        QTest.mouseClick(scope.view.viewport(), left, Qt.KeyboardModifier.ControlModifier,
                         self.point(window, 0, 305))
        self.assertEqual(scope.second, 30)
        self.assertIn('B - A: 100 ms', scope.readout.text())

        def drag(start, end):
            self.mouse(window, QEvent.Type.MouseButtonPress, start, left, left)
            for share in (0.25, 0.5, 0.75, 1.0):
                middle = start + (end - start) * share
                self.mouse(window, QEvent.Type.MouseMove, middle, nobody, left)
            self.mouse(window, QEvent.Type.MouseButtonRelease, end, left, nobody)

        # A drag of the cursor moves it; a drag elsewhere pans.
        drag(self.point(window, 0, 200), self.point(window, 0, 100))
        self.assertEqual(scope.cursor, 10)
        scope.set_x_range(100, 300)
        drag(self.point(window, 0, 250), self.point(window, 0, 200))
        self.assertAlmostEqual(scope.x_range[0], 150, delta=3)
        self.assertAlmostEqual(scope.x_range[1], 350, delta=3)

        scope.fit()
        self.assertEqual(scope.x_range, (0, 400))
        position = self.point(window, 0, 100)
        viewport = scope.view.viewport()
        wheel = QWheelEvent(QPointF(position), QPointF(viewport.mapToGlobal(position)), QPoint(), QPoint(0, 120), nobody,
                            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(viewport, wheel)
        low, high = scope.x_range
        self.assertAlmostEqual(high - low, 320, delta=1)
        # The time under the pointer stays where it was.
        self.assertAlmostEqual((100 - low) / (high - low), 0.25, delta=0.02)

        scope.zoom_box.setChecked(True)
        scope.fit()
        drag(self.point(window, 0, 100), self.point(window, 0, 200) + QPoint(0, 12))
        self.assertAlmostEqual(scope.x_range[0], 100, delta=3)
        self.assertAlmostEqual(scope.x_range[1], 200, delta=3)
        self.assertIsNotNone(scope.lanes[0].y_range)
        scope.zoom_box.setChecked(False)
        scope.fit()
        self.assertIsNone(scope.lanes[0].y_range)

        window.activateWindow()
        scope.view.setFocus()
        scope.set_cursor(10)
        QTest.keyClick(scope.view, Qt.Key.Key_Right)
        self.assertEqual(scope.cursor, 11)
        QTest.keyClick(scope.view, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual(scope.cursor, 21)
        QTest.keyClick(scope.view, Qt.Key.Key_Left)
        self.assertEqual(scope.cursor, 20)
        scope.set_second(30)
        # With a second cursor the value table has more columns; the names stay readable.
        self.assertGreaterEqual(window.values.values.columnWidth(0), 110)
        QTest.keyClick(scope.view, Qt.Key.Key_C)
        self.assertEqual(scope.x_range, (200, 300))
        QTest.keyClick(scope.view, Qt.Key.Key_F)
        self.assertEqual(scope.x_range, (0, 400))
        QTest.keyClick(scope.view, Qt.Key.Key_B)
        self.assertIsNone(scope.second)

    def test_lanes_connections_state_and_export(self):
        from PySide6.QtCore import QMimeData, QPoint, Qt
        from PySide6.QtTest import QTest
        from studio.scope import KEYS_MIME, LANE_MIME

        window, project = self.shown('lanes')
        scope = window.scope
        data = QMimeData()
        data.setData(KEYS_MIME, json.dumps(['signal:Out_Twice', 'signal:Out_High']).encode())
        scope.drop(data, None)
        self.assertEqual(scope.lane_keys(), [['signal:Out_Value'], ['signal:Out_Twice'], ['signal:Out_High']])
        lane = QMimeData()
        lane.setData(LANE_MIME, b'1')
        scope.drop(lane, 0)
        self.assertEqual(scope.lane_keys(), [['signal:Out_Value', 'signal:Out_Twice'], ['signal:Out_High']])
        scope.split(0)
        self.assertEqual(len(scope.lanes), 3)
        # The own lane of the dragged signal disappears above the target, which is not the last lane.
        single = QMimeData()
        single.setData(KEYS_MIME, json.dumps(['signal:Out_Value']).encode())
        scope.drop(single, 1)
        self.assertEqual(scope.lane_keys(), [['signal:Out_Twice', 'signal:Out_Value'], ['signal:Out_High']])
        scope.set_run(window.run_data, [['signal:Out_Value'], ['signal:Out_Twice'], ['signal:Out_High']])
        scope.merge(1, 0)

        # Connections: the writer in the middle, a click on a neighbor makes it the center.
        window.tabs.setCurrentWidget(window.connections)
        settle()
        view = window.connections
        view.show_signal('Out_Value')
        self.assertEqual(view.center_title, 'ctrl')
        self.assertEqual(sorted(view.boxes), ['External inputs', 'Own IRVs', 'ctrl', 'sink'])
        self.assertEqual(sorted(view.links), ['irv:ctrl.Count', 'signal:In_Value', 'signal:Out_Value'])

        def click(item, offset=QPoint(0, 0)):
            position = view.view.mapFromScene(item.sceneBoundingRect().center()) + offset
            QTest.mouseClick(view.view.viewport(), Qt.MouseButton.LeftButton, pos=position)
            settle()

        sink = view.boxes['sink']
        position = view.view.mapFromScene(sink.sceneBoundingRect().topLeft()) + QPoint(12, 10)
        QTest.mouseClick(view.view.viewport(), Qt.MouseButton.LeftButton, pos=position)
        settle()
        self.assertEqual(view.center_title, 'sink')
        QTest.mouseClick(view.back, Qt.MouseButton.LeftButton)
        self.assertEqual(view.center_title, 'ctrl')
        QTest.mouseClick(view.forward, Qt.MouseButton.LeftButton)
        self.assertEqual(view.center_title, 'sink')
        view.show_signal('In_Value')
        self.assertEqual(view.center_title, 'In_Value')
        self.assertIsNone(scope.lane_of('signal:In_Value'))
        click(view.links['signal:In_Value'])
        self.assertIsNotNone(scope.lane_of('signal:In_Value'))
        scope.set_cursor(7)
        self.assertEqual([text.text() for _, text, _ in view.texts], ['In_Value = 0.7'])

        # Export of the visible signals and of the picture.
        target = project.parent / 'visible.csv'
        window.ask_save = lambda *_: str(target)
        window.export_csv()
        with target.open(newline='', encoding='utf-8') as stream:
            rows = list(csv.reader(stream))
        self.assertEqual(rows[0], ['time_ms', 'Out_Value', 'Out_Value.expected', 'Out_Twice', 'Out_High', 'In_Value'])
        # Out_Twice has no scaling, so its physical value is the raw one.
        self.assertEqual(rows[8], ['70', '0.8', '0.8', '16', '0', '0.7'])
        self.assertEqual(len(rows), TICKS + 1)
        picture = project.parent / 'scope.png'
        window.ask_save = lambda *_: str(picture)
        window.export_png()
        self.assertEqual(picture.read_bytes()[:8], b'\x89PNG\r\n\x1a\n')
        self.assertEqual(self.messages, [])

        # The view survives a rerun and a restart.
        scope.set_physical(False)
        scope.set_x_range(100, 200)
        scope.set_cursor(12)
        lanes = scope.lane_keys()
        self.run_scenario(window)
        self.assertEqual((scope.lane_keys(), scope.x_range, scope.cursor, scope.physical),
                         (lanes, (100, 200), 12, False))
        window.close()
        again = self.window()
        again.open_project(project)
        self.assert_state(again, 'NOT RUN')
        self.run_scenario(again)
        self.assertEqual((again.scope.lane_keys(), again.scope.x_range, again.scope.cursor, again.scope.physical),
                         (lanes, (100, 200), 12, False))
        self.assertEqual(again.scenario().name, 'good.csv')

    def test_log_picture_elements(self):
        """Logged points, held inputs, warm-up and marked ranges, from a hand-made result."""
        from studio.model import CHANGE, MISMATCH, Run
        from studio.scope import Scope
        from tests.test_studio_model import hand_made

        with tempfile.TemporaryDirectory() as folder:
            run = Run.load(hand_made(folder))
        scope = Scope()
        self.addCleanup(scope.deleteLater)
        scope.resize(900, 500)
        scope.show()
        scope.set_run(run, [['signal:Mode'], ['signal:Speed'], ['signal:Torque'], ['logged:Ecu_Only'],
                            ['call:status.ctrl.Dem.Report']])
        settle()
        mode, speed, torque, only, status = scope.lanes
        self.assertEqual(mode.scatters[0][2].data['y'].tolist(), [0.0, 1.0, -3.0])
        self.assertEqual(only.scatters[0][2].data['y'].tolist(), [4.5])
        self.assertEqual(only.curves, [])
        self.assertEqual(speed.shades['held'].pairs.tolist(), [[0, 30]])
        self.assertEqual(torque.shades['warmup'].pairs.tolist(), [[0, 10]])
        self.assertEqual(torque.shades[MISMATCH].pairs.tolist(), [[20, 30], [60, 70]])
        self.assertEqual(torque.shades[CHANGE].pairs.tolist(), [[40, 50]])
        self.assertEqual([role for role, *_ in torque.curves], ['expected', 'baseline', 'actual'])
        self.assertEqual(mode.axis.enum, {0: 'OFF', 1: 'ON', 2: 'LIMP'})
        # A value that exists in single ticks only is also drawn as points.
        self.assertEqual(status.dots[0][0].tolist(), [10, 20, 40])
        scope.set_second(5)
        self.assertFalse(scope.grab_image().isNull())


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestDrawnPixels(WindowCase):
    def test_a_dense_line_leaves_no_column_empty(self):
        """30,000 ticks on a few hundred pixels: a skipped column could hide a peak."""
        import numpy as np
        from PySide6.QtCore import QPointF
        from sil_result import write_result
        from studio.model import Run
        from studio.scope import Scope
        from tests.test_studio_model import column, signal

        ticks = 30000
        metadata = {'verdict': 'PASS', 'messages': [], 'assumptions': [], 'tick_ms': 10, 'ticks': ticks,
                    'warmup_ms': 0, 'columns': [column('signal', 'S', 'sint16')], 'inputs': [], 'expected': [],
                    'mismatches': [], 'baseline': None, 'logged': [], 'held': [], 'composition': {
                        'components': ['c'], 'signals': [signal('S', 'sint16', 'c', [])], 'irvs': [], 'services': [],
                        'schedule': []}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'dense.silrun'
            write_result(path, metadata, {'rows': (2 * (np.arange(ticks) % 17) - 15).astype('<i2').tobytes()})
            run = Run.load(path)
        for width in (681, 986):
            with self.subTest(width=width):
                scope = Scope()
                self.addCleanup(scope.deleteLater)
                scope.resize(width, 400)
                scope.show()
                scope.set_run(run, [['signal:S']])
                settle()
                image = scope.view.grab().toImage()
                box = scope.lanes[0].box
                top, bottom = (scope.view.mapFromScene(box.mapViewToScene(QPointF(0, value))).y()
                               for value in (10, -8))
                area = box.sceneBoundingRect()
                empty = [x for x in range(int(area.left()) + 3, int(area.right()) - 3)
                         if sum(image.pixelColor(x, y).saturation() > 120 for y in range(top, bottom))
                         < 0.8 * (bottom - top)]
                self.assertEqual(empty, [])


class TestScreens(WindowCase):
    """Start and ready screen, recent projects, drop and the layout of the docks."""

    def assert_docks(self, window, visible):
        for dock in (window.signal_dock, window.value_dock, window.bottom_dock):
            self.assertEqual(dock.isVisible(), visible, dock.objectName())

    def test_docks_and_verdict_bar_belong_to_their_screens(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project = write_project(self.root / 'screens')
        window = self.window()
        self.assertIs(window.center.currentWidget(), window.start)
        self.assert_docks(window, False)
        self.assertFalse(window.verdict_toolbar.isVisible())
        for action in (window.act_run, window.act_log, window.act_compare, window.act_settings):
            self.assertIn('Not available: open a project first', action.toolTip())
        self.assertIn('Not available: no run is active', window.act_stop.toolTip())
        self.assertIn('run a scenario first', window.act_csv.toolTip())
        self.assertIn('run a scenario first', window.act_debug.toolTip())

        window.open_project(project)
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assert_docks(window, False)
        self.assertFalse(window.verdict_toolbar.isVisible())
        self.assertEqual((window.ready.scenario.full, window.ready.comparison.full), ('good.csv', 'no baseline'))
        self.assertNotIn('Not available', window.act_run.toolTip())

        QTest.mouseClick(window.ready.button, Qt.MouseButton.LeftButton)
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'PASS')
        self.assertIs(window.center.currentWidget(), window.scope)
        self.assert_docks(window, True)
        self.assertTrue(window.verdict_toolbar.isVisible())
        self.assertGreaterEqual(window.signal_dock.width(), 250)
        self.assertGreaterEqual(window.value_dock.width(), 400)

        # Another project without a result takes them away again.
        window.open_project(write_project(self.root / 'screens too'))
        self.assert_docks(window, False)
        self.assertFalse(window.verdict_toolbar.isVisible())
        self.assertIsNone(window.run_data)

    def test_a_project_without_a_scenario(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project = write_project(self.root / 'no scenario')
        data = json.loads(project.read_text(encoding='utf-8'))
        del data['scenario']
        project.write_text(json.dumps(data), encoding='utf-8')
        for name in ('good.csv', 'open.csv', 'wrong.csv'):
            (project.parent / name).rename(project.parent / f'{name}.kept')
        window = self.window()
        window.open_project(project)
        self.assertIsNone(window.scenario())
        self.assertFalse(window.ready.button.isEnabled())
        self.assertIn('the project has no scenario', window.ready.button.toolTip())
        self.assertTrue(window.ready.choices.isVisible())
        chosen = project.parent / 'good.csv'
        (project.parent / 'good.csv.kept').rename(chosen)
        window.ask_file = lambda *_: str(chosen)
        QTest.mouseClick(window.ready.browse_button, Qt.MouseButton.LeftButton)
        self.assertEqual(window.scenario(), chosen)
        self.assertTrue(window.ready.button.isEnabled())
        self.assertFalse(window.ready.choices.isVisible())

    def test_scenario_list_and_menus_reach_every_action(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.mainwindow import CHOICE_ROLE

        project = write_project(self.root / 'menus')
        window = self.window()
        window.open_project(project)
        combo = window.scenarios
        choices = {combo.itemData(row, CHOICE_ROLE): row for row in range(combo.count())
                   if combo.itemData(row, CHOICE_ROLE)}
        asked = []
        window.ask_file = lambda title, *_: asked.append(title) or ''
        combo.activated.emit(choices['browse'])
        with patch.object(window, 'new_log_scenario', lambda *_: asked.append('log')):
            combo.activated.emit(choices['log'])
        self.assertEqual(asked, ['Choose a scenario', 'log'])
        self.assertEqual(window.scenario().name, 'good.csv')

        self.assertEqual(window.more_button.menu().actions()[:2], [window.act_csv, window.act_png])
        self.assertIn(window.act_settings, window.more_button.menu().actions())
        window.project_menu.aboutToShow.emit()
        actions = window.project_menu.actions()
        self.assertIn(window.act_open, actions)
        self.assertIn(window.act_new, actions)
        # The shortcuts of all actions still belong to the window.
        keys = {action.shortcut().toString() for action in window.actions()}
        self.assertLessEqual({'Ctrl+O', 'Ctrl+N', 'Ctrl+L', 'F5', 'Shift+F5', 'F9', 'F4', 'Ctrl+B', 'Ctrl+M',
                              'Ctrl+E', 'Ctrl+Shift+E', 'Ctrl+,', 'F1'}, keys)
        window.activateWindow()
        window.ready.button.setFocus()
        QTest.keyClick(window, Qt.Key.Key_F5)
        self.assertTrue(window.engine.running, 'F5 did not start a run')
        QTest.keyClick(window, Qt.Key.Key_F5, Qt.KeyboardModifier.ShiftModifier)
        wait(window.run_finished, 60)
        self.assert_state(window, 'STOPPED')

    def test_recent_projects(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        projects = [write_project(self.root / 'recent' / f'system {index:02}') for index in range(11)]
        home = self.root / 'recent home'
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(home)}):
            window = self.window()
            self.assertEqual(window.recent_projects(), [])
            self.assertTrue(window.start.empty.isVisible())
            for project in projects:
                self.assertTrue(window.open_project(project))
            newest = [str(project) for project in reversed(projects)][:10]
            self.assertEqual(window.recent_projects(), newest)
            # Opening one again moves it to the front without a second entry.
            window.open_project(projects[5])
            newest.remove(str(projects[5]))
            newest.insert(0, str(projects[5]))
            self.assertEqual(window.recent_projects(), newest)
            window.project_menu.aboutToShow.emit()
            listed = [action.data() for action in window.project_menu.actions() if action.data()]
            self.assertEqual(listed, newest)
            window.close()

            gone = projects[10]
            gone.unlink()
            window = self.window()
            recent = window.start.recent

            def item(path):
                return next(recent.item(row) for row in range(recent.count())
                            if recent.item(row).data(Qt.ItemDataRole.UserRole) == str(path))

            def click(path):
                recent.scrollToItem(item(path))
                QTest.mouseClick(recent.viewport(), Qt.MouseButton.LeftButton,
                                 pos=recent.visualItemRect(item(path)).center())
                settle()

            self.assertEqual(recent.count(), 10)
            self.assertIn('system 10  (missing)', item(gone).text())
            self.assertFalse(window.start.remove_button.isEnabled())
            # A click on a missing project only selects it, so that it can be removed.
            click(gone)
            self.assertIsNone(window.project)
            self.assertEqual(self.messages, [])
            QTest.mouseClick(window.start.remove_button, Qt.MouseButton.LeftButton)
            self.assertNotIn(str(gone), window.recent_projects())
            self.assertEqual(recent.count(), 9)
            click(projects[9])
            self.assertEqual(window.project, projects[9])
            self.assertIs(window.center.currentWidget(), window.ready)

            # A missing project is also marked in the menu and can be removed there.
            projects[8].unlink()
            window.project_menu.aboutToShow.emit()
            entries = window.project_menu.actions()
            marked = next(action for action in entries if action.data() == str(projects[8]))
            self.assertIn('(missing)', marked.text())
            self.assertFalse(marked.isEnabled())
            next(action for action in entries if action.text().startswith('Remove missing')).trigger()
            self.assertNotIn(str(projects[8]), window.recent_projects())
            entries = window.project_menu
            entries.aboutToShow.emit()
            next(action for action in entries.actions() if action.data() == str(projects[7])).trigger()
            self.assertEqual(window.project, projects[7])

    def test_drop_of_every_kind(self):
        from studio.dialogs import LogScenarioDialog, NewProjectDialog

        project = write_project(self.root / 'drop')
        folder = project.parent
        (folder / 'drive.blf').write_bytes(b'LOGG')
        spec = folder / 'logged.json'
        spec.write_text(json.dumps({'log': 'drive.blf', 'dbc': ['a.dbc'], 'signals': 's.csv'}), encoding='utf-8')
        (folder / 'notes.txt').write_text('a', encoding='utf-8')
        (folder / 'table.csv').write_text('a,b\n1,2\n', encoding='utf-8')
        (folder / 'other.json').write_text('{"a": 1}', encoding='utf-8')
        (folder / 'broken.json').write_text('{', encoding='utf-8')
        codegen = folder / 'code gen'
        codegen.mkdir()
        window = self.window()

        # Without a project.
        for name in ('drive.blf', 'good.csv', 'logged.json'):
            self.assertTrue(drop(window, folder / name))
            self.assertEqual(self.messages.pop(), f'Open a project first, then drop {name} again.')
        self.assertTrue(drop(window, project, on=window.start.drop_area))
        self.assertEqual(window.project, project)

        for name in ('notes.txt', 'table.csv', 'other.json'):
            drop(window, folder / name)
            message = self.messages.pop()
            self.assertIn(f'{name} cannot be used here', message)
            self.assertIn('a codegen folder, a CAN log (BLF) or a scenario', message)
        drop(window, folder / 'broken.json')
        self.assertIn('Cannot read', self.messages.pop())
        drop(window, folder / 'missing.csv')
        self.assertIn('Cannot read', self.messages.pop())
        drop(window, project, spec)
        self.assertIn('one item at a time', self.messages.pop())
        self.assertEqual(window.scenario().name, 'good.csv')

        drop(window, folder / 'open.csv', on=window.ready.button)
        self.assertEqual(window.scenario(), folder / 'open.csv')
        drop(window, spec)
        self.assertEqual(window.scenario(), spec)

        seen = []

        def new_project(dialog):
            seen.append(('project', dialog.root.text()))
            # Closing the dialog ends the reading of the ARXML that it has started.
            dialog.reject()
            return 0

        def new_log(dialog):
            seen.append(('log', dialog.log.text(), dialog.name.text()))
            return 0

        with (patch.object(NewProjectDialog, 'exec', new_project),
              patch.object(LogScenarioDialog, 'exec', new_log)):
            drop(window, codegen)
            drop(window, folder / 'drive.blf')
        self.assertEqual(seen, [('project', str(codegen)), ('log', str(folder / 'drive.blf'), 'drive')])
        self.assertEqual(self.messages, [])

        # Widgets that accept drops of their own do not keep a file.
        self.run_scenario(window, 'good.csv')
        for widget, name in ((window.signals.search, 'open.csv'), (window.scope.view.viewport(), 'wrong.csv')):
            self.assertTrue(drop(window, folder / name, on=widget), name)
            self.assertEqual(window.scenario(), folder / name)
        self.assertEqual(window.signals.search.text(), '')
        self.assert_state(window, 'OUTDATED')

    def test_old_layouts_are_ignored_and_the_new_one_is_kept(self):
        from PySide6.QtCore import QSettings, Qt
        from studio.session import project_id

        project = write_project(self.root / 'layouts')
        home = self.root / 'layout home'
        left, right = Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(home)}):
            window = self.window()
            window.open_project(project)
            self.run_scenario(window)
            window.addDockWidget(right, window.signal_dock)
            old = window.saveState()
            window.close()
            stored = QSettings(str(home / 'settings.ini'), QSettings.Format.IniFormat)
            stored.clear()
            # What the earlier window stored, with a setting that stays in use.
            stored.setValue('window/state', old)
            stored.setValue(f'projects/{project_id(project)}/layout', old)
            stored.setValue(f'projects/{project_id(project)}/warmup', '100')
            stored.sync()

            window = self.window()
            self.assert_docks(window, False)
            window.open_project(project)
            self.assert_docks(window, False)
            self.assertEqual(window.run_settings.warmup_ms, '100')
            self.run_scenario(window)
            self.assertEqual(window.dockWidgetArea(window.signal_dock), left)
            window.addDockWidget(right, window.signal_dock)
            window.close()

            window = self.window()
            window.open_project(project)
            self.run_scenario(window)
            self.assertEqual(window.dockWidgetArea(window.signal_dock), right)
            self.assert_docks(window, True)


class TestDialogs(WindowCase):
    def test_new_project_from_codegen_folders(self):
        from scripts.scale_check import write_project as write_codegen
        from studio.dialogs import NewProjectDialog

        folder = self.root / 'code gen'
        folder.mkdir()
        write_codegen(folder, 2, 5)
        window = self.window()
        dialog = NewProjectDialog(window)
        self.addCleanup(dialog.close)
        target = self.root / 'new' / 'project.json'
        target.parent.mkdir()
        dialog.root.setText(str(folder / 'codegen'))
        dialog.file.setText(str(target))
        dialog.read_compositions()
        wait(dialog.finished_step)
        self.assertEqual(dialog.compositions.currentText(), '/Top/System')
        dialog.action.click()
        wait(dialog.finished_step)
        self.assertEqual(dialog.pages.currentIndex(), 1, dialog.status.text())
        self.assertEqual(dialog.schedule.rowCount(), 6)
        self.assertTrue(all(dialog.schedule.item(row, 4).text().startswith('proposal') for row in range(6)))
        order = [(entry['instance'], entry['event']) for entry in dialog.entries]
        # Init events stay before periodic ones.
        self.assertFalse(dialog.can_move(1, 1))
        dialog.schedule.selectRow(2)
        dialog.move(1)
        dialog.action.click()
        self.assertEqual(dialog.created, target.resolve())
        saved = json.loads(target.read_text(encoding='utf-8'))['schedule']
        order[2], order[3] = order[3], order[2]
        self.assertEqual([(entry['instance'], entry['event']) for entry in saved], order)
        self.assertEqual([entry['order'] for entry in saved], list(range(6)))

        again = NewProjectDialog(window)
        self.addCleanup(again.close)
        again.root.setText(str(folder / 'codegen'))
        again.file.setText(str(target))
        again.action.click()
        wait(again.finished_step)
        self.assertIsNone(again.created)
        self.assertIn('File already exists', again.status.text())

    def test_new_log_scenario_and_settings(self):
        from studio.dialogs import HelpDialog, LogScenarioDialog, RunSettingsDialog
        from studio.session import RunSettings

        project = write_project(self.root / 'log dialog')
        window = self.window()
        window.open_project(project)
        dialog = LogScenarioDialog(project, window)
        dialog.message = lambda text: self.messages.append(text)
        dialog.create()
        self.assertIn('needs the log', self.messages[-1])
        dialog.log.setText(str(project.parent / 'logs' / 'drive.blf'))
        dialog.definitions.setText(str(project.parent / 'signals.csv'))
        dialog.add_dbc(project.parent / 'a.dbc', 'x')
        dialog.create()
        self.assertIn('is not a number', self.messages[-1])
        dialog.dbc.item(0, 1).setText('2')
        dialog.add_dbc(project.parent.parent / 'b.dbc')
        dialog.warmup.setText('200')
        dialog.create()
        self.assertEqual(dialog.created, project.parent / 'drive.json')
        self.assertEqual(json.loads(dialog.created.read_text(encoding='utf-8')), {
            'log': 'logs/drive.blf', 'dbc': [{'file': 'a.dbc', 'channel': 2}, '../b.dbc'],
            'signals': 'signals.csv', 'warmup_ms': 200})
        dialog.create()
        self.assertIn('already exists', self.messages[-1])
        window.add_scenario(dialog.created)
        self.assertEqual(window.scenario(), dialog.created)

        settings = RunSettingsDialog(RunSettings('10', 'p.json', ['/DA=1', '/DB=2']), window).settings()
        self.assertEqual(settings.arguments(),
                         ['--warmup-ms', '10', '--policy', 'p.json', '--cflag=/DA=1', '--cflag=/DB=2'])
        self.assertTrue(HelpDialog(window).windowTitle())


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestStart(unittest.TestCase):
    def test_the_window_starts_and_closes(self):
        with tempfile.TemporaryDirectory() as folder:
            project = write_project(Path(folder).resolve() / 'start')
            environment = {**os.environ, 'ASW_SIL_STUDIO_HOME': str(Path(folder) / 'home')}
            result = subprocess.run([sys.executable, '-m', 'studio', '--smoke', str(project)], cwd=ROOT,
                                    env=environment, capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('verdict: PASS', result.stdout)


if __name__ == '__main__':
    unittest.main()
