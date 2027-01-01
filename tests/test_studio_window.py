"""The window without a display: real runs of the command line, verdicts, navigation, state and export."""
import csv
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
HAVE_QT = all(importlib.util.find_spec(name) for name in ('PySide6', 'pyqtgraph', 'numpy'))
HAVE_LOGS = all(importlib.util.find_spec(name) for name in ('can', 'cantools'))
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
        import pyqtgraph
        from studio.app import apply_style

        # pyqtgraph drops mouse moves that follow each other within 10 ms, as those of a test on a fast computer do.
        pyqtgraph.setConfigOption('mouseRateLimit', -1)
        cls.application = QApplication.instance() or QApplication(['tests'])
        apply_style(cls.application)
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(temp.cleanup)
        # A project folder with spaces and letters outside ASCII.
        cls.root = Path(temp.name).resolve() / 'my project - thử nghiệm ä'
        cls.root.mkdir()
        # Neither the settings nor new projects may go to the folders of the user.
        environment = patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(cls.root / 'home'),
                                              'ASW_SIL_STUDIO_DOCUMENTS': str(cls.root / 'Documents')})
        environment.start()
        cls.addClassCleanup(environment.stop)

    def setUp(self):
        from PySide6.QtCore import QSettings

        # The home of a class is shared for its build cache; what one test hides or chooses is not for the next one.
        settings = QSettings(str(self.root / 'home' / 'settings.ini'), QSettings.Format.IniFormat)
        settings.remove('studio')
        settings.sync()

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
        from studio import theme

        self.assertEqual(window.verdict.state, state,
                         f'{window.verdict.sentence.full}\n{window.output.toPlainText()[-3000:]}')
        self.assertEqual(window.verdict.word.text(), state)
        self.assertFalse(window.verdict.icon.pixmap().isNull())
        green = theme.color('ok') in window.verdict.styleSheet()
        self.assertEqual(green, window.verdict.word.property('tone') == 'ok')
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
        self.assertEqual(window.ready.button.text().split(), ['Run', '(F5)'])
        self.assertEqual(window.scenario().name, 'good.csv')
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        self.assertIn('All 1 expected signals match', window.verdict.sentence.full)
        self.assertFalse(window.verdict.action_button.isVisible())
        self.assertIs(window.center.currentWidget(), window.scope)
        # The judged signal is plotted first and its box is checked in the list.
        self.assertEqual(window.scope.lane_keys(), [['signal:Out_Value']])
        self.assertEqual(window.signals.items['signal:Out_Value'].checkState(0), Qt.CheckState.Checked)

        inspector = window.inspector
        inspector.values_section.set_open(True)
        window.scope.set_cursor(12)
        table = inspector.values.table
        self.assertEqual(table.item(0, 0).text(), 'Out_Value')
        self.assertEqual((table.item(1, RAW).text(), table.item(1, PHYSICAL).text()), ('13', '1.3'))
        self.assertEqual((inspector.value.text(), inspector.details.text()),
                         ('1.3', 'raw 13'))
        # One open section at a time leaves its tables room.
        inspector.tick_section.set_open(True)
        self.assertEqual(inspector.open_sections(), ['tick'])
        self.assertEqual([inspector.ticks.runnables.item(row, 2).text() for row in range(2)], ['Step', 'Run'])
        inspector.values_section.set_open(True)
        self.assertEqual(inspector.open_sections(), ['values'])
        self.assertIn('A: 120 ms (tick 12)', window.scope.readout.toolTip())
        lane, = window.scope.lanes
        self.assertEqual(lane.curves[-1][2].max(), 4.0)
        window.scope.units.setCurrentIndex(1)
        lane, = window.scope.lanes
        self.assertEqual(lane.curves[-1][2].max(), 40.0)
        self.assertIn('raw', inspector.values.title.text())
        self.assertEqual(inspector.value.text(), '13')
        window.scope.units.setCurrentIndex(0)

        # An enumeration or boolean has texts on its axis.
        window.signals.items['signal:Out_High'].setCheckState(0, Qt.CheckState.Checked)
        axis = window.scope.lanes[1].axis
        self.assertEqual(axis.tickStrings([0, 1], 1, 1), ['FALSE', 'TRUE'])
        self.assertEqual(axis.tickValues(-0.5, 1.5, 100), [(1.0, [0, 1])])
        window.signals.items['signal:Out_High'].setCheckState(0, Qt.CheckState.Unchecked)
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
        # Nothing differs, so there is nothing to filter for.
        different = window.signals.buttons['different']
        self.assertFalse(different.isEnabled())
        self.assertIn('no signal differs', different.toolTip())

    def test_fail_jump_to_the_mismatch_and_outdated(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.values import EXPECTED

        project = write_project(self.root / 'fail')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        self.assertEqual(window.verdict.action_button.text(), 'Next difference (1 of 1)')
        # The name of the scenario has its own room in the bar.
        name, sentence = window.verdict.scenario, window.verdict.sentence
        self.assertGreaterEqual(name.width(), name.fontMetrics().horizontalAdvance('wrong.csv'))
        # The strip below says where it differs, so the bar does not say it a second time but keeps it at hand.
        self.assertTrue(window.strip.isVisible())
        self.assertFalse(sentence.isVisible())
        self.assertEqual(window.verdict.word.toolTip(), sentence.full)
        self.assertEqual(window.verdict.sentence.full,
                         'At 250 ms Out_Value is 2.6, expected 99.9; written by ctrl.')
        self.assertEqual(window.signals.tree.topLevelItem(0).text(0), '1 different')
        item = window.signals.items['signal:Out_Value']
        self.assertIn('first at 250 ms: now 2.6, expected 99.9', item.toolTip(0))
        window.signals.set_mode('different')
        self.assertEqual(window.signals.visible_keys(), ['signal:Out_Value'])
        window.signals.set_mode('all')

        window.scope.remove_column('signal:Out_Value')
        window.scope.set_cursor(3)
        QTest.mouseClick(window.verdict.action_button, Qt.MouseButton.LeftButton)
        self.assertEqual((window.scope.cursor, window.scope.lane_of('signal:Out_Value')), (25, 0))
        self.assertEqual(window.inspector.target, ('column', 'signal:Out_Value'))
        self.assertEqual(window.verdict.action_button.text(), 'Next difference (1 of 1)')
        self.assertEqual(window.connections.center_title, 'ctrl')
        window.inspector.values_section.set_open(True)
        self.assertEqual(window.inspector.values.table.item(1, EXPECTED).text(), '99.9')
        self.assertEqual(wanted(window), '99.9')
        low, high = window.scope.x_range
        self.assertTrue(low <= 250 <= high)
        window.scope.set_cursor(0)
        window.act_next.trigger()
        self.assertEqual(window.scope.cursor, 25)
        window.scope.set_cursor(0)
        window.signals.tree.itemActivated.emit(item, 0)
        self.assertEqual(window.scope.cursor, 25)
        QTest.mouseClick(window.verdict.assumptions_button, Qt.MouseButton.LeftButton)
        self.assertIs(window.tabs.currentWidget(), window.assumptions)

        source = project.parent / 'ctrl.c'
        text = source.read_text()
        source.write_text(text + '/* changed */\n')
        window.check_outdated()
        self.assert_state(window, 'OUTDATED')
        self.assertIn('This FAIL result is of an earlier state: ctrl.c changed', window.verdict.sentence.full)
        self.assertEqual(window.verdict.action_button.text(), 'Run again')
        # Where the sentence is shown, it has its own line below the name.
        settle()
        self.assertTrue(sentence.isVisible())
        self.assertEqual(window.verdict.word.toolTip(), '')
        self.assertLess(name.geometry().bottom(), sentence.geometry().top() + 1)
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

        # The baseline goes next to the project without a question.
        baseline = project.parent / 'baselines'
        window.ask_folder = lambda *_: self.fail('No folder has to be chosen')
        self.assertTrue(window.save_baseline())
        wait(window.run_finished)
        self.assertTrue((baseline / 'open.silbase').is_file())
        stored = (baseline / 'open.silbase').read_bytes()
        # A baseline is never replaced: another folder is asked for, and without one nothing runs.
        asked = []
        window.ask_folder = lambda title, start: asked.append((title, start)) or ''
        self.assertFalse(window.save_baseline())
        self.assertIn('never replaced', asked[-1][0])
        self.assertEqual(asked[-1][1], str(baseline))
        self.assertEqual((baseline / 'open.silbase').read_bytes(), stored)

        self.assertTrue(window.compare_with(baseline))
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'UNCHANGED')
        self.assertIn('does not prove that they are correct', window.verdict.sentence.full)
        self.assertFalse(window.verdict.action_button.isVisible())

        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text().replace('value + 1', 'value + 3'))
        self.run_scenario(window)
        self.assert_state(window, 'CHANGED')
        self.assertEqual(window.verdict.action_button.text(), 'Next difference (1 of 2)')
        self.assertIn('At 0 ms Out_Value is 0.3, in the baseline 0.1', window.verdict.sentence.full)
        self.assertEqual((window.scope.cursor, window.inspector.target), (0, ('column', 'signal:Out_Value')))
        self.assertEqual(window.inspector.mark.text(), 'Differs from baseline')
        self.assertEqual(window.connections.center_title, 'ctrl')
        lane = window.scope.lanes[window.scope.lane_of('signal:Out_Value')]
        self.assertIn('baseline', [role for role, *_ in lane.curves])

        # A compiler error: the file and line are shown, never a traceback, and nothing of the old result.
        source.write_text(source.read_text().replace('++runs;', '++runs; missing_name = 1;'))
        self.run_scenario(window)
        self.assert_state(window, 'ERROR')
        self.assertRegex(window.verdict.sentence.full, r'^ctrl\.c line \d+: error\b.*missing_name')
        self.assertNotIn(str(project.parent), window.verdict.sentence.full)
        self.assertIn(str(source), window.verdict.sentence.toolTip())
        # The message stands once: in the bar and in the log, not once more on the ready page.
        self.assertNotIn('missing_name', window.ready.note.text())
        self.assertNotIn('Traceback', window.ready.note.text() + window.verdict.sentence.full)
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assertTrue(window.ready.log.isVisible())
        self.assertIn('missing_name', window.ready.log.toPlainText())
        # The log stands at the error line, not at its beginning.
        self.assertIn('missing_name', window.ready.log.textCursor().block().text())
        cursor = window.ready.log.cursorRect()
        self.assertTrue(window.ready.log.viewport().rect().contains(cursor.center()), cursor)
        self.assertFalse(window.signal_dock.isVisible() or window.inspector_dock.isVisible()
                         or window.bottom_dock.isVisible())
        self.assertIsNone(window.run_data)
        self.assertEqual(window.scope.lane_keys(), [])
        self.assertEqual(window.verdict.action_button.text(), 'Open file')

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
        # Neither left behind nor recorded; other tests of this home have a history of their own projects.
        self.assertEqual(list(window.home.rglob('result-*.silrun')), [])
        self.assertEqual(window._history().entries(), [])

    @unittest.skipUnless(os.name == 'nt', 'Debugging needs Windows')
    def test_debug_here(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.session import debug_workspace

        project = write_project(self.root / 'debug')
        window = self.window()
        window.open_project(project)
        self.assertFalse(window.act_debug.isEnabled())
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        inspector, left = window.inspector, Qt.MouseButton.LeftButton
        self.assertEqual(inspector.target, ('column', 'signal:Out_Value'))
        self.assertTrue(window.act_debug.isEnabled())
        self.assertIn('ctrl writes Out_Value', window.act_debug.toolTip())
        window.show_panel('inspector')
        self.assertTrue(inspector.debug_button.isVisible() and inspector.debug_button.isEnabled())
        opened = []
        window.activateWindow()

        def f9():
            QTest.keyClick(window, Qt.Key.Key_F9)

        def click_debug():
            QTest.mouseClick(inspector.debug_button, left)

        def prepare(how):
            how()
            self.assertTrue(window.engine.running, 'No debug session was started')
            self.assert_state(window, 'RUNNING')
            self.assertFalse(inspector.debug_button.isEnabled())
            self.assertIn('a run is active', inspector.note.text())
            wait(window.run_finished)
            settle()
            # The result and its verdict stay on the screen.
            self.assert_state(window, 'PASS')
            session, = json.loads(opened.pop()[1].read_text(encoding='utf-8'))['launch']['configurations']
            return session['name']

        def nothing_starts():
            self.assertFalse(window.act_debug.isEnabled())
            self.assertFalse(inspector.debug_button.isVisible())
            f9()
            self.assertFalse(window.debug_here())
            self.assertFalse(window.engine.running)

        with (patch('studio.mainwindow.find_vscode', return_value=Path('Code.exe')),
              patch('studio.mainwindow.open_vscode', lambda *args: opened.append(args))):
            window.scope.set_cursor(12)
            self.assertEqual(prepare(click_debug), 'Out_Value at 120 ms')
            self.assertIn('press F5', window.output.toPlainText())
            window.select('irv:ctrl.Count')
            self.assertEqual(prepare(f9), 'ctrl.Count at 120 ms')

            # A runnable is debugged through its button alone; a click on its line changes nothing.
            inspector.tick_section.set_open(True)
            settle()
            runnables = inspector.ticks.runnables
            QTest.mouseClick(runnables.viewport(), left,
                             pos=runnables.visualItemRect(runnables.item(1, 2)).center())
            self.assertEqual((inspector.target, inspector.debug_target()[0]),
                             (('column', 'irv:ctrl.Count'), 'irv:ctrl.Count'))
            self.assertFalse(window.engine.running)
            self.assertEqual(prepare(lambda: QTest.mouseClick(runnables.cellWidget(1, 4), left)),
                             'sink.Run at 120 ms')
            self.assertEqual(inspector.target, ('column', 'irv:ctrl.Count'))
            self.assertEqual((opened, self.messages), ([], []))

            # What is shown is what is debugged: after repeated clicks on the current signal of the tree,
            tree, item = window.signals.tree, window.signals.items['signal:Out_Twice']
            tree.scrollToItem(item)
            for _ in range(2):
                QTest.mouseClick(tree.viewport(), left, pos=tree.visualItemRect(item).center())
                self.assertEqual((inspector.name.full, inspector.debug_target()[0]),
                                 ('Out_Twice', 'signal:Out_Twice'))
                window.follow('signal:Out_High')
                self.assertEqual(inspector.debug_target()[0], 'signal:Out_High')
            # after Back and Forward,
            window.select('signal:Out_Value')
            window.select('signal:Out_High')
            QTest.mouseClick(inspector.back, left)
            self.assertEqual((inspector.name.full, inspector.debug_target()[0]), ('Out_Value', 'signal:Out_Value'))
            self.assertEqual(prepare(f9), 'Out_Value at 120 ms')
            QTest.mouseClick(inspector.forward, left)
            self.assertEqual(inspector.debug_target()[0], 'signal:Out_High')
            # also those of the drawing, and after a click on a component in it.
            window.connections.back.click()
            self.assertEqual(inspector.debug_target()[0], 'signal:Out_Value')
            window.connections.component_picked.emit('sink')
            self.assertEqual((inspector.name.full, window.connections.center_title), ('sink', 'sink'))
            nothing_starts()

            window.select('signal:In_Value')
            self.assertEqual(inspector.note.text(), 'Set by the scenario')
            self.assertIn('an input that the scenario sets', window.act_debug.toolTip())
            nothing_starts()

            # The ticks of an outdated result may not fit the code that would be built.
            window.select('signal:Out_Value')
            source = project.parent / 'ctrl.c'
            source.write_text(source.read_text(encoding='utf-8') + '\n', encoding='utf-8')
            self.assertFalse(window.debug_here())
            self.assertIn('outdated', self.messages.pop())
            self.assertFalse(inspector.debug_button.isEnabled())
            self.assertIn('outdated', inspector.note.text())
            self.assertTrue(inspector.debug_button.isVisible())
            self.assertFalse(window.act_debug.isEnabled())
            self.assertFalse(inspector.ticks.runnables.cellWidget(0, 4).isEnabled())
            self.assertIn('outdated', inspector.ticks.reason.text())
            f9()
            self.assertFalse(window.engine.running)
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
        for dock in (window.signal_dock, window.inspector_dock, window.bottom_dock):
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
        self.assertEqual(window.verdict.action_button.text(), 'Run again')
        self.assertTrue(window.act_run.isEnabled())
        self.assertIs(window.run_button.defaultAction(), window.act_run)
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assertIn('stopped', window.ready.note.text())
        self.assertEqual(window.ready.progress.text(), '')
        wait_until(lambda: not locked(), 30)
        shutil.rmtree(work)


class TestLanesAndTrace(WindowCase):
    def test_flags_values_at_the_cursor_and_the_difference(self):
        from studio import theme
        from studio.scope import is_flag

        window = self.window()
        window.open_project(write_project(self.root / 'flags'))
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        run, scope = window.run_data, window.scope
        flag = next(column for column in run.columns if is_flag(column) and column.kind == 'signal')
        wrong = run.first('mismatch')[1]
        scope._rebuild([[wrong], [flag]])
        settle()
        tall, low = scope.lanes
        self.assertEqual((tall.flag, low.flag), (False, True))
        self.assertLess(low.box.height(), tall.box.height())
        own = theme.lane_color(run.columns.index(wrong))
        self.assertEqual(tall.colors, {wrong.key: own})
        # The name stands with its value, in the color of a difference only where there is one.
        ticks = run.marked_ticks(wrong, 'mismatch')
        right = next(tick for tick in range(run.ticks) if tick not in ticks)
        scope.set_cursor(right)
        self.assertIn(wrong.label, tall.legend_text)
        self.assertNotIn(theme.color('bad'), tall.legend_text)
        scope.set_cursor(int(ticks[0]))
        self.assertIn(theme.color('bad'), tall.legend_text)
        # The value is there in its color; what a thin line means is in the help.
        self.assertIn('expected', tall.legend_text)
        self.assertNotIn('thin: expected', tall.legend_text)
        # Fit difference shows all of the span and leaves the cursor inside it.
        scope.set_cursor(right)
        scope.fit()
        scope.set_current(wrong.key)
        scope.fit_difference()
        self.assertIn(scope.cursor, ticks)
        self.assertLessEqual(scope.x_range[0], run.time_ms(int(ticks[0])))
        shown = scope.x_range
        scope.set_current(flag.key)
        scope.fit_difference()
        self.assertEqual(scope.x_range, shown, 'A signal without a difference changes nothing')
        # Two signals of one lane keep colors that tell them apart.
        scope.merge(1, 0)
        self.assertEqual(len(set(scope.lanes[0].colors.values())), 2)
        # A signal keeps its color wherever it is shown.
        self.assertEqual(scope.lanes[0].colors[wrong.key], own)

    def test_a_wrong_value_has_another_color_and_the_wanted_one_beside_it(self):
        """A pale line under the curve was not seen; and a curve that nobody compared must not look like a right one."""
        import numpy as np

        window = self.window()
        window.open_project(write_project(self.root / 'colors'))
        self.run_scenario(window, 'wrong.csv')
        run, scope = window.run_data, window.scope
        column = run.first('mismatch')[1]
        marked = set(run.marked_ticks(column, 'mismatch').tolist())
        lane = scope.lanes[scope.lane_of(column.key)]
        drawn = {role: (set(np.flatnonzero(np.isfinite(data)).tolist()), curve.opts['pen'].color().name())
                 for role, _, data, curve in lane.curves}
        self.assertEqual(drawn['wrong'], (marked, theme_color('wrong')))
        # The wanted value is drawn where it is another one, and only there.
        expected, actual = run.expected(column), run.series(column)
        self.assertEqual(drawn['expected'], (set(np.flatnonzero(np.isfinite(expected) & (expected != actual)).tolist()),
                                             theme_color('wanted')))
        self.assertEqual(len({color for _, color in drawn.values()}), len(drawn))
        compared, wrong = (lane.judged[role].pairs for role in ('checked', 'wrong'))
        ticks = {tick for start, end in wrong / run.tick_ms for tick in range(int(start), int(end))}
        self.assertEqual(ticks, marked)
        self.assertEqual(len(lane.between), 1)
        judged = {tick for start, end in compared / run.tick_ms for tick in range(int(start), int(end))}
        self.assertEqual(judged, set(np.flatnonzero(np.isfinite(expected)).tolist()) - marked)
        # An input is compared with nothing, so no line below it says that it is right.
        scope.add_column('signal:In_Value')
        self.assertEqual(len(scope.lanes[scope.lane_of('signal:In_Value')].judged['checked'].pairs), 0)
        self.assertEqual(scope.view_buttons['trace'].isEnabled(), True)

    def test_equal_lines_are_equally_wide_wherever_they_lie(self):
        """Lines of 1.7 pixels were drawn with one pixel in one lane and with two in the next."""
        from PySide6.QtCore import QLineF, Qt
        from PySide6.QtGui import QImage, QPainter, QPen

        window = self.window()
        window.open_project(write_project(self.root / 'widths'))
        self.run_scenario(window, 'wrong.csv')
        scope = window.scope
        scope.fit()

        def thickness(item, across):
            """How many pixels wide an item is drawn at many places between two pixels."""
            found = set()
            for shift in range(20):
                image = QImage(40, 40, QImage.Format.Format_RGB32)
                image.fill(0xffffff)
                painter = QPainter(image)
                pen = QPen(item.opts['pen'] if hasattr(item, 'opts') else item.pen)
                # Wanted values are dashed; a gap may lie just where the line is measured.
                pen.setStyle(Qt.PenStyle.SolidLine)
                painter.setPen(pen)
                place = 20 + shift / 20
                painter.drawLine(QLineF(place, 0, place, 40) if across else QLineF(0, place, 40, place))
                painter.end()
                found.add(sum(image.pixelColor(*((at, 21) if across else (21, at))).lightness() < 250
                              for at in range(40)))
            return found

        for line, cursor in ((2, 2), (1, 4), (3, 1)):
            with self.subTest(line=line, cursor=cursor):
                window.set_width('line', line)
                window.set_width('cursor', cursor)
                lane = scope.lanes[scope.lane_of(window.run_data.first('mismatch')[1].key)]
                curves = {role: curve for role, _, _, curve in lane.curves}
                self.assertLessEqual({'actual', 'wrong', 'expected'}, set(curves))
                for role, width in (('actual', line), ('wrong', line), ('expected', (line + 1) // 2)):
                    self.assertEqual(thickness(curves[role], False), {width}, role)
                self.assertEqual(thickness(lane.cursors[0], True), {cursor})
                # The fault trace draws them with the same pens.
                board = scope.trace_view.board
                drawn = []
                with patch.object(board, 'pen', lambda role, width, pen=board.pen: drawn.append((role, width))
                                  or pen(role, width)):
                    scope.show_trace(True)
                    settle()
                    board.grab()
                scope.show_trace(False)
                self.assertEqual(set(drawn) & {('trace', line), ('wrong', line), ('wanted', (line + 1) // 2),
                                               ('cursor', cursor)}, set(drawn))
                self.assertEqual({role for role, _ in drawn}, {'trace', 'wrong', 'wanted', 'cursor'})
                self.assertTrue(board.pen('trace', line).isCosmetic())

    def test_both_cursors_can_be_seen_and_dragged_in_the_fault_trace(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        window = self.window()
        window.open_project(write_project(self.root / 'both'))
        self.run_scenario(window, 'wrong.csv')
        scope, run = window.scope, window.run_data
        scope.show_trace(True)
        settle()
        board, left = scope.trace_view.board, Qt.MouseButton.LeftButton
        scope.fit()
        scope.set_cursor(10)
        height = int(board.rows[0][0].center().y())

        def at(tick):
            return QPoint(math.ceil(board.x_of(run.time_ms(tick))), height)

        def drag(first, last):
            QTest.mousePress(board, left, pos=at(first))
            for tick in (first + (last - first) // 2, last):
                QTest.mouseMove(board, at(tick))
                settle()
            QTest.mouseRelease(board, left, pos=at(last))
            settle()

        shown = tuple(scope.x_range)
        drag(10, 20)
        self.assertEqual((scope.cursor, scope.second, tuple(scope.x_range)), (20, None, shown))
        QTest.mouseClick(board, left, Qt.KeyboardModifier.ControlModifier, at(30))
        self.assertEqual((scope.cursor, scope.second), (20, 30))
        self.assertTrue(scope.second_button.isChecked())
        drag(30, 38)
        self.assertEqual((scope.cursor, scope.second, tuple(scope.x_range)), (20, 38, shown))
        # Both are drawn, and the mouse says where one can be taken.
        roles = []
        with patch.object(board, 'pen', lambda role, width, pen=board.pen: roles.append(role) or pen(role, width)):
            board.grab()
        self.assertLessEqual({'cursor', 'cursor_b'}, set(roles))
        for tick, shape in ((20, Qt.CursorShape.SizeHorCursor), (38, Qt.CursorShape.SizeHorCursor),
                            (30, Qt.CursorShape.ArrowCursor)):
            QTest.mouseMove(board, at(tick))
            settle()
            self.assertEqual(board.cursor().shape(), shape, tick)
        # A narrow window still tells where both of them are.
        with patch.object(scope.readout, 'width', lambda: 130):
            scope._show_readout()
        self.assertEqual(scope.readout.text(), f'A: {run.time_ms(20)}  B: {run.time_ms(38)}\nA - B: -180 ms')
        # Away from them a drag still moves the shown time.
        scope.set_x_range(100, 300)
        board.grab()
        drag(15, 13)
        self.assertEqual((scope.cursor, scope.second), (20, 38))
        self.assertGreater(scope.x_range[0], 100)

    def test_what_has_nothing_to_do_is_hidden(self):
        window = self.window()
        run, compare = window.run_button, window.compare_button
        self.assertEqual((run.isVisible(), compare.isVisible()), (False, False))
        window.open_project(write_project(self.root / 'less'))
        settle()
        # The page has the choice of the comparison itself.
        self.assertEqual((run.isVisible(), compare.isVisible()), (True, False))
        self.run_scenario(window, 'wrong.csv')
        settle()
        scope = window.scope
        self.assertTrue(run.isVisible() and compare.isVisible())
        self.assertFalse(window.scenario_label.isVisible())
        self.assertFalse(scope.zoom_box.isVisible() or scope.fit_cursors_button.isVisible())
        self.assertFalse(window.signals.buttons['different'].isVisible())
        scope.set_second(3)
        scope.zoom_box.toggle()
        window.show_differences()
        self.assertTrue(scope.zoom_box.isVisible() and scope.fit_cursors_button.isVisible())
        self.assertTrue(window.signals.buttons['different'].isVisible())
        scope.set_second(None)
        self.assertFalse(scope.fit_cursors_button.isVisible())
        # Another scenario than that of the result is named.
        window.choose_scenario(window.project.parent / 'good.csv')
        window.scenario_chosen()
        settle()
        self.assertTrue(window.scenario_label.isVisible())
        self.assertEqual(window.scenario_label.full, 'good.csv')

    def test_the_last_of_many_lanes_is_seen_whole(self):
        window = self.window()
        window.open_project(write_project(self.root / 'many lanes'))
        self.run_scenario(window, 'good.csv')
        scope = window.scope
        bar = scope.scroll.verticalScrollBar()

        def seen(lane):
            settle()
            place = lane.plot.sceneBoundingRect()
            self.assertGreaterEqual(place.top(), bar.value() - 1)
            self.assertLessEqual(place.bottom(), bar.value() + scope.scroll.viewport().height() + 1)

        window.resize(1000, 640)
        scope._rebuild([])
        for column in window.run_data.columns:
            window._toggle_signal(column.key, True)
            # What was just checked is in view, and the end of the scroll bar is the end of the lanes.
            seen(scope.lanes[scope.lane_of(column.key)])
            bar.setValue(bar.maximum())
            seen(scope.lanes[-1])
            bar.setValue(0)
        self.assertGreater(bar.maximum(), 0, 'Too few lanes to scroll')
        # Another signal to look at comes after them, and lanes that are gone leave no room behind.
        scope.remove_column(window.run_data.columns[0].key)
        window.follow(window.run_data.columns[0].key)
        seen(scope.lanes[-1])
        scope._rebuild([list(lane.columns) for lane in scope.lanes[:2]])
        settle()
        self.assertEqual(bar.maximum(), 0)
        seen(scope.lanes[-1])

    def test_parts_of_the_window_can_be_hidden_and_stay_hidden(self):
        """The menu of Qt for the bars and docks had every line grayed."""
        window = self.window()
        project = write_project(self.root / 'hide')
        window.open_project(project)
        parts = {'tests': window.suite_dock, 'signals': window.signal_dock, 'inspector': window.inspector_dock,
                 'toolbar': window.toolbar, 'verdict': window.verdict_toolbar}

        def shown():
            settle()
            return {name for name, widget in parts.items() if not widget.isHidden()}

        def offered(chosen):
            menu = chosen.createPopupMenu()
            self.addCleanup(menu.deleteLater)
            return [action.text() for action in menu.actions() if action.isVisible() and not action.isSeparator()]

        # Only what the screen has is offered, and all of it works.
        self.assertEqual((offered(window), shown()), (['Tests', 'Toolbar'], {'tests', 'toolbar'}))
        self.run_scenario(window, 'wrong.csv')
        self.assertEqual(offered(window), ['Tests', 'Signals', 'Inspector', 'Toolbar', 'Verdict', 'Assumptions and log'])
        # The inspector repeats what the changes of the tick and the system show, so it comes only when asked for.
        self.assertEqual(shown(), set(parts) - {'inspector'})
        window.act_panels['inspector'].trigger()
        self.assertEqual(shown(), set(parts))
        for name in parts:
            action = window.act_panels[name]
            self.assertTrue(action.isEnabled() and action.isChecked(), name)
            action.trigger()
            self.assertEqual((shown(), action.isChecked()), (set(parts) - {name}, False))
            action.trigger()
            self.assertEqual((shown(), action.isChecked()), (set(parts), True))
        window.act_details.trigger()
        self.assertFalse(window.bottom_dock.isHidden())
        window.act_details.trigger()
        self.assertTrue(window.bottom_dock.isHidden())
        # Hidden through another run, a test case and a new window.
        for name in ('inspector', 'verdict', 'tests'):
            window.act_panels[name].trigger()
        left = {'signals', 'toolbar'}
        self.assertEqual(shown(), left)
        self.assertIsNone(window.signal_dock.titleBarWidget(), 'Without its neighbor it has no tab with its name')
        self.run_scenario(window, 'wrong.csv')
        self.assertEqual(shown(), left)
        window.close()
        window = self.window()
        parts = {'tests': window.suite_dock, 'signals': window.signal_dock, 'inspector': window.inspector_dock,
                 'toolbar': window.toolbar, 'verdict': window.verdict_toolbar}
        window.open_project(project)
        self.run_scenario(window, 'wrong.csv')
        self.assertEqual(shown(), left)
        # With everything hidden, the keys and Ctrl+K still lead back.
        for name in left:
            window.show_panel(name, False)
        self.assertEqual(shown(), set())
        window.focus_search()
        self.assertEqual(shown(), {'signals'})
        dialog = window.show_commands()
        self.assertTrue(dialog.isVisible())
        dialog.field.setText('show everything')
        self.assertEqual(dialog.names()[:1], ['Show everything'])
        dialog.close()
        window.act_show_all.trigger()
        self.assertEqual(shown(), set(parts))
        self.assertNotIn('Show everything', offered(window))

    def test_the_fault_trace_keeps_the_arrow_and_marks_what_a_click_chooses(self):
        """A cross over the curves and a hand over the names made it hard to aim."""
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QFontMetrics
        from PySide6.QtTest import QTest
        from studio import theme

        window = self.window()
        window.open_project(write_project(self.root / 'arrow'))
        self.run_scenario(window, 'wrong.csv')
        window.scope.show_trace(True)
        settle()
        board = window.scope.trace_view.board
        row, column = board.rows[-1]
        stage, _ = board.stages[-1]
        name, component, curve = (QPoint(int(x), int(y)) for x, y in (
            (row.left() + 10, row.center().y()), (stage.left() + 30, stage.center().y()),
            (board.left + 40, row.center().y())))
        for place in (name, component, curve):
            QTest.mouseMove(board, place)
            settle()
            self.assertEqual(board.cursor().shape(), Qt.CursorShape.ArrowCursor)
            if place is curve:
                self.assertIsNone(board.pointed)
            else:
                self.assertTrue(board.pointed.contains(place))
                self.assertLessEqual(board.pointed.right(), board.left)
        # A value that is too wide in the font of values takes the narrower one, before anything of it is cut.
        text = '-12, expected -13'
        wide = QFontMetrics(theme.code_font()).horizontalAdvance(text)
        self.assertEqual(board.value_font(text, wide).families(), theme.code_font().families())
        self.assertLess(QFontMetrics(board.value_font(text, wide - 1)).horizontalAdvance(text), wide)
        QTest.mouseMove(board, name)
        settle()
        chosen = []
        board.picked.connect(chosen.append)
        QTest.mouseClick(board, Qt.MouseButton.LeftButton, pos=name)
        self.assertEqual(chosen, [column.key])

    def test_names_values_and_the_log_are_written_as_in_a_terminal(self):
        from PySide6.QtGui import QFontInfo
        from studio import theme

        window = self.window()
        window.open_project(write_project(self.root / 'fonts'))
        self.run_scenario(window, 'wrong.csv')
        settle()
        code = QFontInfo(theme.code_font()).family()
        self.assertTrue(QFontInfo(theme.code_font()).fixedPitch())
        window.show_panel('inspector')
        settle()
        inspector = window.inspector
        cards = [card.value for card in inspector.cards if card.isVisible()]
        self.assertTrue(cards)
        for look in ('dark', 'light'):
            window.set_theme(look)
            settle()
            for widget in (window.signals.tree, inspector.list, inspector.name, window.output, *cards):
                self.assertEqual(QFontInfo(widget.font()).family(), code, widget)
            self.assertEqual({card.font().pointSize() for card in cards}, {theme.CARD})
            for widget in (window.run_button, window.verdict, inspector.list.horizontalHeader()):
                self.assertNotEqual(QFontInfo(widget.font()).family(), code, widget)

    def test_the_widths_are_kept_and_a_change_keeps_the_view(self):
        window = self.window()
        window.open_project(write_project(self.root / 'kept'))
        self.run_scenario(window, 'wrong.csv')
        scope = window.scope
        scope.set_cursor(2)
        scope.set_x_range(10, 40)
        before = [[column.key for column in lane.columns] for lane in scope.lanes], scope.cursor, tuple(scope.x_range)
        window.width_actions['cursor', 4].trigger()
        window.width_actions['line', 3].trigger()
        self.assertEqual(before, ([[column.key for column in lane.columns] for lane in scope.lanes], scope.cursor,
                                  tuple(scope.x_range)))
        self.assertIn(window.width_actions['cursor', 4], window.commands())
        other = self.window()
        self.assertEqual((other.scope.line_width, other.scope.cursor_width), (3, 4))
        self.assertTrue(other.width_actions['cursor', 4].isChecked())
        # A file that somebody changed by hand does not stop the start.
        for wrong in ('thick', '99'):
            other.settings.setValue('studio/line_width', wrong)
            self.assertEqual(other.width_choice('line'), 2)

    def test_the_connections_need_no_scrolling_to_the_side(self):
        window = self.window()
        window.open_project(write_project(self.root / 'narrow'))
        self.run_scenario(window, 'wrong.csv')
        window.scope.show_view('connections')
        settle()
        view = window.connections.view
        self.assertEqual((view.horizontalScrollBar().minimum(), view.horizontalScrollBar().maximum()), (0, 0))

    def test_the_fault_trace_shares_time_cursor_and_selection(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        window = self.window()
        window.open_project(write_project(self.root / 'trace'))
        self.run_scenario(window, 'good.csv')
        scope, view = window.scope, window.scope.trace_view
        # Nothing differs, so there is no way to show.
        self.assertFalse(scope.trace_button.isEnabled())
        QTest.keyClick(scope, Qt.Key.Key_G)
        self.assertFalse(scope.tracing)
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        lanes = scope.lane_keys()
        scope.trace_button.click()
        settle()
        self.assertTrue(view.isVisible())
        self.assertFalse(scope.scroll.isVisible() or scope.ruler.isVisible())
        self.assertEqual([(stage.instance, stage.state) for stage in view.trace.stages],
                         [(None, 'given'), ('ctrl', 'starts')])
        self.assertIn('starts in ctrl at 250 ms', view.sentence.text())
        # A click on the names selects, one on the curves moves the cursor, a drag moves the time.
        board = view.board
        rows = {column.key: rectangle.center().toPoint() for rectangle, column in board.rows}
        QTest.mouseClick(board, Qt.MouseButton.LeftButton, pos=QPoint(board.left - 30, rows['signal:In_Value'].y()))
        self.assertEqual(window.inspector.target, ('column', 'signal:In_Value'))
        self.assertIsNotNone(view.trace.stage_of('ctrl'), 'A signal of the way keeps the way')
        QTest.mouseClick(board, Qt.MouseButton.LeftButton,
                         pos=QPoint(round(board.x_of(105)), rows['signal:In_Value'].y()))
        self.assertEqual(scope.cursor, 10)
        self.assertGreater(len(set(board.grab().toImage().pixelColor(x, 60).name()
                                   for x in range(board.width()))), 2)
        scope.zoom_at(250, 0.5)
        before, y = scope.x_range, rows['signal:Out_Value'].y()
        QTest.mousePress(board, Qt.MouseButton.LeftButton, pos=QPoint(board.left + 200, y))
        QTest.mouseMove(board, QPoint(board.left + 100, y))
        QTest.mouseRelease(board, Qt.MouseButton.LeftButton, pos=QPoint(board.left + 100, y))
        self.assertGreater(scope.x_range[0], before[0])
        self.assertEqual(scope.cursor, 10)
        # Back to the same lanes; a result without a difference leaves the trace.
        scope.view_buttons['scope'].click()
        settle()
        self.assertEqual((scope.scroll.isVisible(), scope.ruler.isVisible(), scope.lane_keys()), (True, True, lanes))
        scope.trace_button.click()
        self.run_scenario(window, 'good.csv')
        self.assertFalse(scope.tracing)
        self.assertTrue(scope.scroll.isVisible())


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
        from studio.values import AT_B, DELTA

        window, _ = self.shown('mouse')
        scope = window.scope
        left, nobody = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        QTest.mouseClick(scope.view.viewport(), left, pos=self.point(window, 0, 205))
        self.assertEqual(scope.cursor, 20)
        QTest.mouseClick(scope.view.viewport(), left, Qt.KeyboardModifier.ControlModifier,
                         self.point(window, 0, 305))
        self.assertEqual(scope.second, 30)
        self.assertIn('A - B: -100 ms', scope.readout.text())

        def drag(start, end):
            self.mouse(window, QEvent.Type.MouseButtonPress, start, left, left)
            for share in (0.25, 0.5, 0.75, 1.0):
                middle = start + (end - start) * share
                self.mouse(window, QEvent.Type.MouseMove, middle, nobody, left)
            self.mouse(window, QEvent.Type.MouseButtonRelease, end, left, nobody)

        # A drag of the cursor moves it; a drag elsewhere pans.
        drag(self.point(window, 0, 200), self.point(window, 0, 105))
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
        # With a second cursor the values table opens, has more columns and still needs no scrolling to the side.
        self.assertTrue(window.inspector.values_section.open)
        table = window.inspector.values.table
        settle()
        self.assertLessEqual(sum(table.columnWidth(column) for column in range(table.columnCount())
                                 if not table.isColumnHidden(column)), table.viewport().width())
        self.assertEqual((table.isColumnHidden(AT_B), table.isColumnHidden(DELTA)), (False, False))
        self.assertEqual(table.item(1, DELTA).text(), '-1')
        QTest.keyClick(scope.view, Qt.Key.Key_C)
        self.assertEqual(scope.x_range, (200, 300))
        QTest.keyClick(scope.view, Qt.Key.Key_F)
        self.assertEqual(scope.x_range, (0, 400))
        QTest.keyClick(scope.view, Qt.Key.Key_B)
        self.assertIsNone(scope.second)

    def test_a_written_test_case(self):
        from studio.values import EXPECTED

        folder = self.root / 'case'
        shutil.copytree(ROOT / 'examples' / 'mapping', folder)
        spec = json.loads((folder / 'plug.json').read_text(encoding='utf-8'))
        spec['steps'][2]['expect']['PP_Control_SpeedLimit']['max'] = 70
        (folder / 'bad.json').write_text(json.dumps(spec), encoding='utf-8')
        spec['steps'][0]['set']['RP_Vehicle_Gear'] = 300
        (folder / 'broken.json').write_text(json.dumps(spec), encoding='utf-8')
        window = self.window()
        self.assertTrue(window.open_project(folder / 'project.json'))
        offered = [path.name for path in window.scenario_paths]
        self.assertIn('plug.json', offered)
        # The warm-up of CSV scenarios is no reason to refuse a test case.
        window.run_settings.warmup_ms = '100'
        self.run_scenario(window, 'plug.json')
        self.assert_state(window, 'PASS')
        self.assertEqual(window.verdict.sentence.full, 'All checks of 1 signal passed.')
        self.assertEqual(window.scope.lane_keys(), [['signal:PP_Control_SpeedLimit']])

        self.run_scenario(window, 'bad.json')
        self.assert_state(window, 'FAIL')
        self.assertEqual(window.verdict.sentence.full,
                         'At 200 ms PP_Control_SpeedLimit is 80, expected at most 70; written by control.')
        self.assertEqual(window.scope.cursor, 20)
        self.assertEqual(wanted(window), 'at most 70')
        self.assertIn('expected at most 70', window.signals.items['signal:PP_Control_SpeedLimit'].toolTip(0))
        window.inspector.values_section.set_open(True)
        self.assertEqual(window.inspector.values.table.item(1, EXPECTED).text(), 'at most 70')
        run, column = window.run_data, window.run_data.by_key['signal:PP_Control_SpeedLimit']
        self.assertEqual([tick for tick, value in enumerate(run.expected(column)) if value == value], [10, 52, 70])
        self.assertEqual(run.limits(column, False)[1][20], 700)
        lane, = window.scope.lanes
        self.assertEqual([role for role, *_ in lane.curves],
                         ['band', 'band', 'high', 'actual', 'wrong'])
        for part in ('limits', 'thin pair: tolerance', 'blue area: time tolerance'):
            self.assertIn(part, lane.legend_text)
        # The tolerance stands beside the expected value, in the units that are shown.
        window.follow('signal:PP_Control_SpeedLimit')
        window.scope.set_cursor(70)
        self.assertEqual(wanted(window), '80 \u00b1 0.1')
        self.assertEqual(run.with_tolerance(column, 70, '800', False), '800 \u00b1 1')
        self.assertEqual(run.with_tolerance(column, 52, '0'), '0, within 20 ms')
        self.assertEqual(run.time_windows(column), [(500, 520)])
        low, high = run.bands(column)
        self.assertAlmostEqual(low[70], 79.9)
        self.assertAlmostEqual(high[70], 80.1)

        # The settings of a run give what the test case leaves open; other scenarios do not get them.
        window.run_settings.tolerances = ['PP_Control_SpeedLimit=30']
        window.run_settings.time_tolerance_ms = '20'
        spec['steps'][0]['set']['RP_Vehicle_Gear'] = 1
        spec['steps'][1]['expect']['PP_Control_SpeedLimit'] = 45
        spec['steps'][2]['expect']['PP_Control_SpeedLimit']['max'] = 80
        (folder / 'wide.json').write_text(json.dumps(spec), encoding='utf-8')
        window.fill_scenarios()
        self.run_scenario(window, 'wide.json')
        self.assert_state(window, 'PASS')
        window.follow('signal:PP_Control_SpeedLimit')
        window.scope.set_cursor(10)
        self.assertEqual(wanted(window), '45 \u00b1 30, \u00b1 20 ms')
        self.assertTrue(any('30 (command line)' in line for line in window.run_data.assumptions))
        window.run_settings.tolerances, window.run_settings.time_tolerance_ms = [], ''

        self.run_scenario(window, 'broken.json')
        self.assert_state(window, 'ERROR')
        self.assertIn('1 problem in the test case', window.verdict.sentence.full)

    def test_change_fit_fixed_range_tooltip_and_extremes(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from studio.dialogs import ValueRangeDialog
        from studio.scope import Fixed
        from studio.values import MAX, MIN

        # Out_High is written with value > 20: it changes at tick 21 only.
        window, _ = self.shown('navigation')
        scope, run = window.scope, window.run_data
        window.follow('signal:Out_High')
        scope.set_cursor(0)
        self.assertEqual((scope.previous_button.isEnabled(), scope.next_button.isEnabled()), (False, True))
        scope.set_x_range(0, 100)
        QTest.keyClick(scope.view, Qt.Key.Key_Right, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(scope.cursor, 21)
        self.assertTrue(scope.x_range[0] <= 210 <= scope.x_range[1], 'the cursor left the view')
        self.assertEqual((scope.previous_button.isEnabled(), scope.next_button.isEnabled()), (False, False))
        scope.next_button.click()
        self.assertEqual(scope.cursor, 21)
        scope.set_cursor(30)
        scope.previous_button.click()
        self.assertEqual(scope.cursor, 21)

        # The value ranges and the time are fitted apart; a fixed range stays.
        lane = scope.lanes[scope.lane_of('signal:Out_Value')]
        scope.set_x_range(100, 200)
        scope.fit_values()
        low, high = lane.box.viewRange()[1]
        self.assertTrue(0.9 < low < 1.2 and 2.0 < high < 3.0, (low, high))
        scope.fit_time()
        self.assertEqual(scope.x_range, (0, 400))
        self.assertAlmostEqual(lane.box.viewRange()[1][0], low)
        scope.fit()
        self.assertIsNone(lane.y_range)

        dialog = ValueRangeDialog(0, 1, 'V', window)
        self.addCleanup(dialog.close)
        for texts in (('5', '5'), ('6', '5'), ('x', '5'), ('nan', '5'), ('0', 'inf')):
            dialog.low.setText(texts[0]), dialog.high.setText(texts[1])
            dialog.accept()
            self.assertIsNone(dialog.values, texts)
            self.assertTrue(dialog.problem.text())
        dialog.low.setText('-2'), dialog.high.setText('8.5')
        dialog.accept()
        self.assertEqual(dialog.values, (-2.0, 8.5))
        scope.set_range(lane, Fixed(dialog.values))
        scope.fit()
        scope.fit_values()
        scope.zoom_box_to(lane, (100, 200), (0, 1))
        self.assertEqual(scope.x_range, (100, 200))
        self.assertEqual([round(end, 6) for end in lane.box.viewRange()[1]], [-2, 8.5])
        # It is kept by the next run, and by the window that opens the project later.
        self.run_scenario(window, 'good.csv')
        lane = scope.lanes[scope.lane_of('signal:Out_Value')]
        self.assertEqual(lane.y_range, (-2, 8.5))
        window.save_state()
        self.assertIn([-2.0, 8.5], json.loads(window.settings.value(window._key('lane_ranges'))))
        scope.set_physical(False)
        self.assertIsNone(scope.lanes[scope.lane_of('signal:Out_Value')].y_range, 'a range in other units')
        scope.set_physical(True)

        # Resting the mouse reads the values of the lane; beside the lanes there is nothing to read.
        run, scope.cursor = window.run_data, 0
        scope.fit()
        index = scope.lane_of('signal:Out_Value')
        text = scope.value_text(scope.view.mapToScene(self.point(window, index, 105)))
        self.assertEqual(text, '100 ms\nOut_Value: 1.1, expected 1.1')
        self.assertEqual(scope.value_text(scope.view.mapToScene(QPoint(2, 2))), '')

        # Smallest and largest value of the shown time, or between the cursors.
        window.inspector.values_section.set_open(True)
        table, row = window.inspector.values.table, 2 * window.inspector.values.keys.index('signal:Out_Value') + 1
        scope.set_x_range(100, 200)
        for _ in range(100):
            settle()
            if table.item(row, MAX).text() == '2.1':
                break
            QTest.qWait(10)
        self.assertEqual((table.item(row, MIN).text(), table.item(row, MAX).text()), ('1.1', '2.1'))
        scope.set_cursor(30)
        scope.set_second(5)
        self.assertEqual((table.item(row, MIN).text(), table.item(row, MAX).text()), ('0.6', '3.1'))
        self.assertIsNone(run.extremes(run.by_key['signal:Out_Value'], 1000, 2000))

        # The bar shows what fits of the times of both cursors, whatever the font, and never half a number.
        shown = set()
        for width in (1900, 1280, 1000):
            # The curves have so much room that only a large font makes it scarce.
            font = scope.readout.font()
            font.setPointSize({1900: 9, 1280: 9, 1000: 26}[width])
            scope.readout.setFont(font)
            window.resize(width, 800)
            settle()
            scope._show_readout()
            text = scope.readout.text()
            shown.add(text)
            self.assertTrue(text.endswith('A - B: 250 ms'), text)
            if width > 1000:
                self.assertLessEqual(max(map(scope.readout.fontMetrics().horizontalAdvance, text.split('\n'))),
                                     scope.readout.width())
            self.assertIn('(tick 5)', scope.readout.toolTip())
        self.assertGreater(len(shown), 1)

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
        window.scope.show_view('connections')
        settle()
        settle()
        view = window.connections
        window.select('signal:Out_Value')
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
        self.assertEqual(window.inspector.target, ('component', 'sink'))
        window.select('signal:In_Value')
        self.assertEqual(view.center_title, 'In_Value')
        self.assertIsNone(scope.lane_of('signal:In_Value'))
        click(view.links['signal:In_Value'])
        self.assertIsNotNone(scope.lane_of('signal:In_Value'))
        scope.set_cursor(7)
        self.assertEqual([(text.text(), text.value.text()) for _, text, *_ in view.texts], [('In_Value', '0.7')])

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
        # In_Value was only clicked in the drawing: a preview is not stored with the view.
        self.assertEqual((scope.preview, lanes[-1]), ('signal:In_Value', ['signal:In_Value']))
        window.close()
        again = self.window()
        again.open_project(project)
        self.assert_state(again, 'NOT RUN')
        self.run_scenario(again)
        self.assertEqual((again.scope.lane_keys(), again.scope.x_range, again.scope.cursor, again.scope.physical),
                         (lanes[:-1], (100, 200), 12, False))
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
        self.assertEqual([role for role, *_ in torque.curves],
                         ['expected', 'baseline', 'actual', 'changed', 'wrong'])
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
        self.assertEqual(window.signal_dock.isVisible(), visible)
        self.assertFalse(window.inspector_dock.isVisible())
        self.assertEqual(window.verdict.log_button.isVisible(), visible)
        self.assertFalse(window.bottom_dock.isVisible())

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
        self.assertEqual((window.ready.scenario.full, window.ready.compare_button.text()),
                         ('good.csv', 'nothing  \u25be'))
        self.assertIs(window.ready.compare_button.menu(), window.compare_menu)
        self.assertNotIn('Not available', window.act_run.toolTip())

        QTest.mouseClick(window.ready.button, Qt.MouseButton.LeftButton)
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'PASS')
        self.assertIs(window.center.currentWidget(), window.scope)
        self.assert_docks(window, True)
        self.assertTrue(window.verdict_toolbar.isVisible())
        self.assertGreaterEqual(window.signal_dock.width(), 250)
        window.show_panel('inspector')
        settle()
        self.assertGreaterEqual(window.inspector_dock.width(), 340)
        window.show_panel('inspector', False)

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

        project = write_project(self.root / 'menus')
        window = self.window()
        window.open_project(project)
        added = window.suite.panel.menus['Add'].menu().actions()
        self.assertEqual([action for action in added if not action.isSeparator()],
                         [window.act_test, window.act_log, window.act_browse, window.act_suite_open])
        asked = []
        window.ask_file = lambda title, *_: asked.append(title) or ''
        window.act_browse.trigger()
        with patch.object(window, 'new_log_scenario', lambda *_: asked.append('log')):
            window.act_log.trigger()
        with patch.object(window, 'new_test_case', lambda *_: asked.append('test')):
            window.act_test.trigger()
        self.assertEqual(asked, ['Choose a scenario', 'log', 'test'])
        self.assertEqual(window.scenario().name, 'good.csv')

        entries = [action for action in window.more_button.menu().actions() if not action.isSeparator()]
        self.assertEqual(entries, [window.act_csv, window.act_png, window.act_svg_scope, window.act_svg_system,
                                   window.act_settings, window.act_config, window.act_build_log,
                                   window.act_history, window.act_save_session, window.act_restore_session,
                                   window.view_menu.menuAction(), window.act_help])
        self.assertEqual([action for action in window.view_menu.actions() if not action.isSeparator()],
                         [*(menu.menuAction() for menu in (window.theme_menu, *window.width_menus)),
                          *window.panel_actions, window.act_reset_layout])
        self.assertIn(window.act_settings, window.more_button.menu().actions())
        window.project_menu.aboutToShow.emit()
        actions = window.project_menu.actions()
        self.assertIn(window.act_open, actions)
        self.assertIn(window.act_new, actions)
        # The shortcuts of all actions still belong to the window.
        keys = {action.shortcut().toString() for action in window.actions()}
        self.assertLessEqual({'Ctrl+K', 'Ctrl+O', 'Ctrl+N', 'Ctrl+L', 'F5', 'Shift+F5', 'F9', 'F4', 'Ctrl+B', 'Ctrl+M',
                              'Ctrl+E', 'Ctrl+Shift+E', 'Ctrl+,', 'F1'}, keys)
        window.activateWindow()
        window.ready.button.setFocus()
        QTest.keyClick(window, Qt.Key.Key_F5)
        self.assertTrue(window.engine.running, 'F5 did not start a run')
        QTest.keyClick(window, Qt.Key.Key_F5, Qt.KeyboardModifier.ShiftModifier)
        wait(window.run_finished, 60)
        self.assert_state(window, 'STOPPED')

    def test_the_list_of_scenarios_is_always_there_and_keeps_their_results(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.window()
        self.assertFalse(window.suite_dock.isVisible())
        window.open_project(write_project(self.root / 'list'))
        settle()
        self.assertTrue(window.suite_dock.isVisible())
        panel = window.suite.panel

        def rows():
            return {item.text(0): item.text(1) for item in panel.items.values()}

        def stopped():
            wait_until(lambda: not panel.timer.isActive(), 10)
            settle()
            return window.scenario().name, panel.tree.currentItem().text(0)

        self.assertEqual(rows(), {'good.csv': '', 'open.csv': '', 'wrong.csv': ''})
        self.assertEqual(stopped(), ('good.csv', 'good.csv'))
        # The keys go through the list and stop at its ends.
        panel.tree.setFocus()
        for key, name in ((Qt.Key.Key_Down, 'open.csv'), (Qt.Key.Key_Down, 'wrong.csv'), (Qt.Key.Key_Down, 'wrong.csv'),
                          (Qt.Key.Key_Home, 'good.csv'), (Qt.Key.Key_End, 'wrong.csv')):
            QTest.keyClick(panel.tree, key)
            self.assertEqual(stopped(), (name, name), key)
        self.run_scenario(window)
        self.assert_state(window, 'FAIL')
        self.run_scenario(window, 'good.csv')
        self.assert_state(window, 'PASS')
        self.assertEqual(rows(), {'good.csv': 'PASS', 'open.csv': '', 'wrong.csv': 'FAIL'})
        # A click during a run selects nothing, and the list does not pretend that it did.
        command = [sys.executable, '-c', 'from threading import Event; Event().wait(30)']
        with patch('studio.runner.engine_command', return_value=command):
            self.assertTrue(window.run())
        panel.tree.setCurrentItem(panel.items[str(window.project.parent / 'open.csv')])
        self.assertEqual(stopped(), ('good.csv', 'good.csv'))
        self.assertTrue(window.engine.running)
        window.act_stop.trigger()
        wait_until(lambda: not window.engine.running, 10)
        self.assertEqual(stopped(), ('good.csv', 'good.csv'))
        self.run_scenario(window)
        # An earlier result is a click away, and one without a result does not look like the shown one.
        wrong = panel.items[str(window.project.parent / 'wrong.csv')]
        panel.tree.setCurrentItem(wrong)
        self.assertEqual(stopped(), ('wrong.csv', 'wrong.csv'))
        self.assert_state(window, 'FAIL')
        self.assertEqual(window.outdated, [])
        panel.tree.setCurrentItem(panel.items[str(window.project.parent / 'open.csv')])
        stopped()
        self.assert_state(window, 'OUTDATED')
        # A result that no longer fits its files says so in the list.
        source = window.project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8') + '\n', encoding='utf-8')
        window.suite.check()
        self.assertEqual(rows(), {'good.csv': 'PASS (outdated)', 'open.csv': '', 'wrong.csv': 'FAIL (outdated)'})
        # Another project starts with a list of its own.
        window.open_project(write_project(self.root / 'list too'))
        self.assertEqual(set(rows().values()), {''})
        self.assertEqual(self.messages, [])

    def test_commands_by_name(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.window()
        dialog = window.show_commands()
        # At first only what can run now, without the values of the settings; a search finds everything.
        self.assertEqual(set(dialog.names()), {'Open project...', 'New from codegen folder...', 'Help', 'Reset layout'})
        dialog.field.setText('cursor width')
        self.assertEqual(len(dialog.names()), 4)
        dialog.field.setText('run')
        # Without a project nothing can run; the list says why instead of hiding it.
        self.assertIn('Run', dialog.names())
        run = next(item for item in dialog._items() if item.text(0) == 'Run')
        self.assertTrue(run.isDisabled())
        self.assertIn('open a project first', run.toolTip(0))
        dialog.close()
        window.open_project(write_project(self.root / 'commands'))
        opened = []
        window.show_help = lambda: opened.append('help')
        dialog = window.show_commands()
        QTest.keyClicks(dialog.field, 'help')
        QTest.keyClick(dialog.field, Qt.Key.Key_Return)
        settle()
        self.assertEqual(opened, ['help'])
        # A command starts after the click that chose it. The file dialogs of Windows delete the closed list while they
        # are open, and Qt crashed when it went on with the click after Cancel.
        clicking = []
        window.show_help = lambda: opened.append(bool(clicking))
        dialog = window.show_commands()
        item = next(item for item in dialog._items() if item.text(0) == 'Help')
        dialog.list.scrollToItem(item)
        dialog.list.itemClicked.connect(lambda *_: clicking.clear())
        clicking.append(True)
        QTest.mouseClick(dialog.list.viewport(), Qt.MouseButton.LeftButton,
                         pos=dialog.list.visualItemRect(item).center())
        settle()
        self.assertEqual(opened, ['help', False])
        dialog = window.show_commands()
        dialog.field.setText('nothing has this name')
        self.assertEqual(dialog.names(), [])
        QTest.keyClick(dialog.field, Qt.Key.Key_Return)
        dialog.field.clear()
        QTest.keyClick(dialog.field, Qt.Key.Key_Down)
        self.assertIsNotNone(dialog.list.currentItem())
        dialog.close()

    def test_the_commands_open_from_a_box_in_the_middle_of_the_window(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QToolBar

        window = self.window()
        box, bar = window.command_box, window.findChild(QToolBar, 'toolbar')
        project = write_project(self.root / 'a_project_with_a_long_name')

        def middle(widget):
            return widget.mapToGlobal(QPoint(widget.width() // 2, 0)).x()

        for opened in (False, True):
            if opened:
                window.open_project(project)
            for width in (1920, 1440, 1280):
                with self.subTest(width=width, opened=opened):
                    window.resize(width, 800)
                    settle()
                    self.assertAlmostEqual(middle(box.button), middle(window), delta=2)
                    self.assertGreaterEqual(box.button.width(), box.LEAST)
        # In a narrow window it gives way, and no button of the toolbar is lost.
        window.resize(1000, 800)
        settle()
        self.assertTrue(box.rect().contains(box.button.geometry()))
        self.assertTrue(bar.rect().contains(window.run_button.geometry()))

        window.resize(1440, 800)
        settle()
        shown = []
        with patch.object(window, 'show_commands', lambda: shown.append(True)):
            QTest.mouseClick(box.button, Qt.MouseButton.LeftButton)
        self.assertEqual(shown, [True])
        # The field of the list takes the place of the box.
        window.move(0, 0)
        window.resize(1440, 800)
        settle()
        dialog = window.show_commands()
        settle()
        field, button = (widget.mapToGlobal(widget.rect().center()) for widget in (dialog.field, box.button))
        area = box.screen().availableGeometry()
        if area.width() >= 1440:
            self.assertAlmostEqual(field.x(), button.x(), delta=2)
        self.assertAlmostEqual(field.y(), button.y(), delta=2)
        self.assertGreaterEqual(dialog.geometry().left(), area.left())
        self.assertLessEqual(dialog.geometry().right(), area.right())
        dialog.close()

    def test_commands_stand_in_groups_and_say_why_one_cannot_run(self):
        window = self.window()
        dialog = window.show_commands()
        titles = [head.text(0) for head, _ in dialog.groups]
        self.assertEqual(titles[0], 'Run and find')
        run = next(item for item in dialog._items() if item.text(0) == 'Run')
        self.assertIn('open a project first', run.text(1))
        # A group without a match goes with its commands, and its title can never be chosen.
        dialog.field.setText('theme')
        shown = [head.text(0) for head, _ in dialog.groups if not head.isHidden()]
        self.assertEqual(shown, ['Export, help and look'])
        self.assertNotIn(dialog.list.currentItem(), [head for head, _ in dialog.groups])
        dialog.close()

    def test_every_page_of_the_help_can_be_read(self):
        window = self.window()
        window.show_help()
        dialog = window.help_dialog
        self.assertGreater(len(dialog.pages), 5)
        for row, (title, _) in enumerate(dialog.pages):
            dialog.titles.setCurrentRow(row)
            self.assertTrue(dialog.text.toPlainText().startswith(title))
            self.assertGreater(len(dialog.text.toPlainText()), len(title) + 40)
        dialog.close()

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


OWN = 'Own variables, at the end of the tick'


def theme_color(role):
    from studio import theme

    return theme.color(role)


def wanted(window, card='wanted'):
    """What the inspector shows as expected, or as the baseline."""
    return getattr(window.inspector, card).value.text().replace('\u200b', '')


def listed(table):
    """Read visible inspector rows with their full names, before font-dependent shortening."""
    rows = []
    for row in range(table.rowCount()):
        if table.isRowHidden(row):
            continue
        if table.columnSpan(row, 0) > 1:
            rows.append(table.item(row, 0).text())
        else:
            values = tuple(table.item(row, column).text() for column in range(1, 4))
            rows.append((table.names[row], *values))
    return rows


def forty_inputs(folder):
    """A hand-made result of one component with 40 inputs, long AUTOSAR names and long enumeration literals."""
    from sil_result import write_result
    from tests.test_studio_model import column, rows_of, signal

    component = 'DoorControl_SWC_LeftFront_WindowLift_AntiPinch'
    names = [f'R_DoorLeftFront_WindowPosition_Sensor{index:02}_DE_FilteredRawValue' for index in range(38)]
    mode, ratio = 'R_VehicleMode_DE_IgnitionAndPowerTrainState', 'R_Ratio_DE_SupplyVoltageRatio'
    output = 'P_DoorStatus_LeftFront_DE_WindowMovementRequest_AntiPinchProtection'
    columns = [column('signal', name, 'uint32', 'input') for name in names]
    columns += [column('signal', mode, 'uint8', 'input'), column('signal', ratio, 'float32', 'input'),
                column('signal', output, 'uint16')]
    literals = [[0, 'IgnitionState_Off_WaitingForWakeUpRequestOfTheGateway'],
                [1, 'IgnitionState_Run_CrankingCompletedAndVoltageStable']]
    values = [[100000 * index + tick for tick in range(8)] for index in range(38)]
    values += [[tick % 2 for tick in range(8)], [49.999992 + tick for tick in range(8)], [0] * 8]
    signals = [signal(name, 'uint32', None, [component]) for name in names]
    signals += [signal(mode, 'uint8', None, [component], enum=literals), signal(ratio, 'float32', None, [component]),
                signal(output, 'uint16', component, [])]
    metadata = {'verdict': 'NOT CHECKED', 'messages': [], 'assumptions': [], 'tick_ms': 10, 'ticks': 8,
                'warmup_ms': 0, 'columns': columns, 'inputs': [], 'expected': [], 'mismatches': [], 'baseline': None,
                'logged': [], 'held': [], 'composition': {'components': [component], 'signals': signals, 'irvs': [],
                                                          'services': [], 'schedule': [
                                                              {'instance': component, 'name': f'{component}_Step',
                                                               'period': 10, 'offset': 0}]}}
    path = Path(folder) / 'forty.silrun'
    write_result(path, metadata, {'rows': rows_of(columns, values)})
    return path, f'signal:{output}'


class TestInspector(WindowCase):
    """The inspector with hand-made results, which hold every kind of value and need no build."""

    def test_inputs_that_the_code_does_not_read_are_counted_only(self):
        from sil_result import read_result, write_result
        from tests.test_studio_model import hand_made

        def make(folder):
            path = hand_made(folder)
            metadata, entries = read_result(path)
            metadata['composition']['signals'][0]['unread'] = ['ctrl']
            write_result(path, metadata, entries)
            return path

        window = self.shown('unread', make)
        inspector, connections = window.inspector, window.connections
        window.follow('signal:Torque')
        settle()
        titles = [inspector.list.item(row, 0).text() for row in range(inspector.list.rowCount())]
        self.assertEqual(titles[0], 'Inputs of ctrl (1 more connected, not read)')
        self.assertNotIn('Speed', titles)
        connections.show_component('ctrl')
        self.assertIn('(1 more connected, not read)', connections.title.text())
        self.assertNotIn('signal:Speed', connections.links)
        window.follow('signal:Speed')
        settle()
        self.assertEqual(inspector.read_by.text().replace('\u200b', ''),
                         'Read by: nobody in this composition; connected but not read by ctrl')
        self.assertIn('Not read by any component', connections.boxes)

    def shown(self, name, make=None):
        from studio.model import Run
        from tests.test_studio_model import hand_made

        project = self.root / name / 'project.json'
        if not project.is_file():
            write_project(project.parent)
        window = self.window()
        window.open_project(project)
        with tempfile.TemporaryDirectory() as folder:
            run = Run.load((make or hand_made)(folder))
        window.show_run(run, {'scenario': window.scenario(), 'settings': window.settings_key()})
        window.show_panel('inspector')
        settle()
        return window

    def click_row(self, table, name):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        row = next(row for row in range(table.rowCount()) if table.item(row, 0).text() == name)
        table.scrollToItem(table.item(row, 0))
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton,
                         pos=table.visualItemRect(table.item(row, 0)).center())
        settle()

    def test_head_of_the_first_difference(self):
        window = self.shown('head')
        inspector = window.inspector
        # Without a click: the first mismatch, its tick and the scope around it.
        self.assertEqual((window.scope.cursor, inspector.target), (2, ('column', 'signal:Torque')))
        low, high = window.scope.x_range
        self.assertTrue(low <= 20 <= high)
        self.assertEqual((inspector.name.full, inspector.value.text()), ('Torque', '-3 Nm'))
        self.assertEqual(inspector.mark.text(), 'Differs from expected')
        self.assertTrue(inspector.mark.isVisible())
        self.assertEqual(inspector.details.text(), 'raw -25')
        self.assertEqual((wanted(window), wanted(window, 'before')), ('-2.5', '-3'))
        self.assertEqual(inspector.writer.full, 'Written by ctrl')
        self.assertEqual(inspector.read_by.text(), 'Read by: sink')
        self.assertTrue(inspector.debug_button.isVisible() and inspector.debug_button.isEnabled())
        self.assertEqual(inspector.note.text(), '')
        self.assertIn('Stop in VS Code where ctrl writes Torque', inspector.debug_button.toolTip())
        window.scope.units.setCurrentIndex(1)
        self.assertEqual((inspector.value.text(), inspector.details.text()),
                         ('-25', 'physical -3 Nm'))
        self.assertEqual((wanted(window), wanted(window, 'before')), ('-20', '-25'))
        window.scope.units.setCurrentIndex(0)
        window.scope.set_cursor(4)
        self.assertEqual(inspector.mark.text(), 'Differs from baseline')
        window.scope.set_cursor(0)
        self.assertFalse(inspector.mark.isVisible())
        window.select('signal:Mode')
        window.scope.set_cursor(5)
        self.assertEqual(inspector.value.text(), 'OFF (0)')
        self.assertEqual(inspector.details.text(), 'logged ON (1) (at 25 ms)')
        self.assertEqual((wanted(window), wanted(window, 'before')), ('ON (1)', 'OFF (0)'))
        self.assertEqual(inspector.read_by.text(), 'Read by: nobody in this composition')

    def test_inputs_now_and_before(self):
        window = self.shown('inputs')
        table = window.inspector.list
        window.scope.set_cursor(0)
        # At the first tick there is nothing before.
        self.assertEqual(listed(table), ['Inputs of ctrl', ('Speed', '0', '', ''),
                                         ('Dem.Report out Code', 'no value', '', ''), OWN,
                                         ('State', '0', '', '')])
        window.scope.set_cursor(2)
        self.assertEqual(listed(table), ['Inputs of ctrl', ('Speed', '20', '10', '\u2022'),
                                         ('Dem.Report out Code', 'no value', '11', '\u2022'), OWN,
                                         ('State', '1', '0', '\u2022')])
        window.scope.set_cursor(3)
        self.assertEqual(listed(table)[2:], [('Dem.Report out Code', 'no value', 'no value', ''), OWN,
                                             ('State', '1', '1', '')])

    def test_following_an_input_and_coming_back(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.shown('follow')
        inspector, table = window.inspector, window.inspector.list
        self.assertIsNone(window.scope.lane_of('signal:Speed'))
        self.click_row(table, 'Speed')
        self.assertEqual(inspector.target, ('column', 'signal:Speed'))
        self.assertIsNotNone(window.scope.lane_of('signal:Speed'))
        # An external input is set by the scenario; there is nothing to stop at.
        self.assertEqual((inspector.writer.full, inspector.note.text()), ('External input', 'Set by the scenario'))
        self.assertFalse(inspector.debug_button.isVisible())
        self.assertFalse(window.act_debug.isEnabled())
        self.assertFalse(table.isVisible())
        self.assertEqual(inspector.read_by.text(), 'Read by: ctrl')
        QTest.mouseClick(inspector.back, Qt.MouseButton.LeftButton)
        self.assertEqual(inspector.target, ('column', 'signal:Torque'))
        QTest.mouseClick(inspector.forward, Qt.MouseButton.LeftButton)
        self.assertEqual(inspector.target, ('column', 'signal:Speed'))
        QTest.mouseClick(inspector.back, Qt.MouseButton.LeftButton)

        # The arrow keys walk the signals and pass the titles; Enter follows.
        window.activateWindow()
        table.setFocus()
        table.setCurrentCell(1, 0)
        walked = []
        for _ in range(2):
            QTest.keyClick(table, Qt.Key.Key_Down)
            walked.append(table.currentRow())
        self.assertEqual(walked, [2, 4])
        QTest.keyClick(table, Qt.Key.Key_Return)
        settle()
        self.assertEqual(inspector.target, ('column', 'irv:ctrl.State'))
        self.assertTrue(table.hasFocus())
        self.assertEqual(table.currentRow(), 1)
        QTest.keyClick(table, Qt.Key.Key_Return)
        self.assertEqual(inspector.target, ('column', 'signal:Speed'))

    def test_inter_runnable_variable_call_stub_and_logged(self):
        window = self.shown('kinds')
        inspector = window.inspector
        window.select('irv:ctrl.State')
        window.scope.set_cursor(2)
        self.assertEqual((inspector.name.full, inspector.writer.full), ('ctrl.State', 'Written by ctrl'))
        self.assertEqual(inspector.debug_target(), ('irv:ctrl.State', 'ctrl writes ctrl.State'))
        self.assertEqual(inspector.note.text(), '')
        self.assertFalse(inspector.read_by.isVisible())
        # Held since an earlier tick: the write may be there.
        window.scope.set_cursor(3)
        self.assertIn('may stop at an earlier tick', inspector.note.text())

        window.select('call:out.ctrl.Dem.Report.Code')
        window.scope.set_cursor(1)
        self.assertEqual((inspector.writer.full, inspector.value.text()), ('Called by ctrl', '11'))
        self.assertEqual(inspector.debug_target(), ('call:ctrl.Dem.Report', 'ctrl calls ctrl.Dem.Report'))
        self.assertEqual(inspector.note.text(), '')
        rows = listed(inspector.list)
        self.assertEqual(rows[0], 'This call')
        self.assertEqual([row[:2] for row in rows[1:5]],
                         [('Dem.Report count', '1'), ('Dem.Report status', '0'), ('Dem.Report in Event', 'PASSED'),
                          ('Dem.Report out Code', '11')])
        # Its outputs are listed with the call and not once more as inputs.
        self.assertEqual([row if isinstance(row, str) else row[0] for row in rows[5:]],
                         ['Inputs of ctrl', 'Speed', OWN, 'State'])
        window.scope.set_cursor(3)
        self.assertEqual(inspector.value.text(), 'no value')
        self.assertIn('no call in this tick, so it stops at an earlier one', inspector.note.text())

        for key, origin, note in (('stub:status.report', 'Response of a stub', 'Set by the scenario'),
                                  ('logged:Ecu_Only', 'Logged output', 'No component computes it')):
            window.select(key)
            self.assertEqual(inspector.writer.full, origin)
            self.assertIn(note, inspector.note.text())
            self.assertFalse(inspector.debug_button.isVisible())
        inspector.show_component(None)
        self.assertEqual([row if isinstance(row, str) else row[0] for row in listed(inspector.list)],
                         ['External inputs', 'Speed'])

    def test_sections_are_remembered_and_the_values_open_with_the_second_cursor(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        left = Qt.MouseButton.LeftButton
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(self.root / 'section home')}):
            window = self.shown('sections')
            inspector = window.inspector
            self.assertEqual(inspector.open_sections(), [])
            window.scope.set_cursor(3)
            # A closed section is not kept up to date.
            self.assertEqual((inspector.values.table.rowCount(), inspector.ticks.runnables.rowCount()), (0, 0))
            QTest.mouseClick(window.scope.second_button, left)
            self.assertEqual(inspector.open_sections(), ['values'])
            self.assertTrue(inspector.values.table.isVisible())
            self.assertGreater(inspector.values.table.rowCount(), 0)
            # Closed by the user it stays closed while the second cursor is there.
            QTest.mouseClick(inspector.values_section.button, left)
            window.scope.set_cursor(4)
            self.assertEqual(inspector.open_sections(), [])
            QTest.mouseClick(window.scope.second_button, left)
            QTest.mouseClick(window.scope.second_button, left)
            self.assertEqual(inspector.open_sections(), ['values'])
            window.close()
            # What opened by itself is not a choice of the user.
            window = self.shown('sections')
            self.assertEqual(window.inspector.open_sections(), [])
            QTest.mouseClick(window.inspector.tick_section.button, left)
            self.assertGreater(window.inspector.ticks.runnables.rowCount(), 0)
            window.close()
            window = self.shown('sections of another project')
            self.assertEqual(window.inspector.open_sections(), ['tick'])

    def assert_fits(self, table):
        """No scrolling to the side, and no value is cut: it has the width or goes on in the next line."""
        from studio.values import PAD

        self.assertFalse(table.horizontalScrollBar().isVisible())
        columns = [column for column in range(table.columnCount()) if not table.isColumnHidden(column)]
        self.assertLessEqual(sum(map(table.columnWidth, columns)), table.viewport().width())
        for row in range(table.rowCount()):
            for column in columns:
                item = table.item(row, column)
                if column in table.flexible or item is None or table.columnSpan(row, column) > 1:
                    continue
                width = table.fontMetrics().horizontalAdvance(item.text())
                if width > table.columnWidth(column) - 2 * PAD:
                    self.assertIsNotNone(table.itemDelegateForColumn(column), item.text())
                    self.assertGreater(table.rowHeight(row), table.fontMetrics().lineSpacing() * 1.5, item.text())

    def test_forty_inputs_and_long_names_at_the_smallest_size(self):
        from studio.values import ROW_HEIGHT

        output = {}

        def make(folder):
            path, output['key'] = forty_inputs(folder)
            return path

        window = self.shown('forty', make)
        inspector, table = window.inspector, window.inspector.list
        window.select(output['key'])
        window.scope.set_cursor(3)
        settle()
        self.assertEqual((window.width(), window.height()), (1280, 800))
        self.assertEqual(table.rowCount(), 41)
        self.assertGreater(table.verticalScrollBar().maximum(), 0)
        self.assertGreaterEqual(table.columnWidth(0), 130)
        self.assert_fits(table)
        inside = inspector.rect()

        def assert_head_in_view():
            for widget in (inspector.name, inspector.value, inspector.writer, inspector.debug_button):
                self.assertTrue(widget.isVisible())
                self.assertTrue(inside.contains(widget.mapTo(inspector, widget.rect().center())), widget)
            self.assertGreaterEqual(inspector.debug_button.height(), 30)

        assert_head_in_view()
        # The list stands where it was scrolled to while the cursor moves.
        table.verticalScrollBar().setValue(table.verticalScrollBar().maximum())
        place = table.verticalScrollBar().value()
        widths = [table.columnWidth(column) for column in range(4)]
        window.scope.set_cursor(4)
        self.assertEqual(table.verticalScrollBar().value(), place)
        self.assertEqual([table.columnWidth(column) for column in range(4)], widths)

        for section in (inspector.values_section, inspector.tick_section):
            section.set_open(True)
        window.scope.set_second(6)
        settle()
        self.assertEqual((window.width(), window.height()), (1280, 800))
        inside = inspector.rect()
        assert_head_in_view()
        for shown in (table, inspector.values.table, inspector.ticks.runnables):
            self.assertGreaterEqual(shown.viewport().height(), min(2, shown.rowCount()) * ROW_HEIGHT)
            self.assert_fits(shown)

    def test_first_difference_after_a_run_and_a_rerun(self):
        project = write_project(self.root / 'first')
        window = self.window()
        window.open_project(project)
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        window.scope.set_cursor(12)
        window.scope.set_x_range(100, 200)
        window.select('signal:Out_Twice')
        # Without a difference the view and the shown signal stay.
        self.run_scenario(window)
        self.assertEqual((window.scope.cursor, window.scope.x_range, window.inspector.target),
                         (12, (100, 200), ('column', 'signal:Out_Twice')))

        window.show_panel('inspector')
        settle()

        def assert_at(tick):
            self.assert_state(window, 'FAIL')
            self.assertEqual((window.scope.cursor, window.inspector.target),
                             (tick, ('column', 'signal:Out_Value')))
            low, high = window.scope.x_range
            self.assertTrue(low <= 10 * tick <= high, window.scope.x_range)
            self.assertIsNotNone(window.scope.lane_of('signal:Out_Value'))
            # The card beside the value says it; the word would repeat it.
            self.assertEqual(window.inspector.mark.text(), 'Differs from expected')
            self.assertEqual((window.inspector.mark.isVisible(), window.inspector.wanted.isVisible()), (False, True))

        self.run_scenario(window, 'wrong.csv')
        assert_at(25)
        window.scope.set_cursor(30)
        window.select('signal:Out_Twice')
        self.run_scenario(window)
        assert_at(25)
        # A change of the code moves the first difference to an earlier tick.
        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8').replace(
            'value + 1', 'value + (runs > 10u ? 3 : 1)'), encoding='utf-8')
        self.run_scenario(window)
        assert_at(10)


def several_differences(project):
    """Change ctrl.c so that three outputs differ from a baseline: two at once and one later."""
    source = project.parent / 'ctrl.c'
    text = source.read_text(encoding='utf-8')
    source.write_text(text.replace('value + 1', 'value + 3').replace('value > 20u', 'value > 30u'), encoding='utf-8')


class TestVerdictActions(WindowCase):
    """The button of every verdict, Compare with and the baselines."""

    def opened(self, name):
        project = write_project(self.root / name)
        window = self.window()
        window.open_project(project)
        return window, project

    def finish(self, window):
        wait(window.run_finished)
        settle()
        return window.verdict.state

    def click(self, window):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        self.assertTrue(window.verdict.action_button.isVisible())
        QTest.mouseClick(window.verdict.action_button, Qt.MouseButton.LeftButton)

    def entries(self, window):
        """(text, checked) of the entries of the Compare with menu."""
        window.compare_menu.aboutToShow.emit()
        return [(entry.text(), entry.isChecked()) for entry in window.compare_menu.actions() if not entry.isSeparator()]

    def test_from_not_checked_to_the_differences_of_a_new_release(self):
        window, project = self.opened('release')
        button = window.verdict.action_button
        self.run_scenario(window)
        self.assert_state(window, 'PASS')
        self.assertFalse(button.isVisible())
        self.run_scenario(window, 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        self.assertIn('there is no baseline of it yet', window.verdict.sentence.full)
        self.assertEqual(button.text(), 'Save as baseline')

        window.ask_folder = lambda *_: self.fail('No folder has to be chosen')
        self.click(window)
        self.finish(window)
        stored = project.parent / 'baselines' / 'open.silbase'
        self.assertTrue(stored.is_file())
        self.assertTrue(window.verdict.sentence.full.startswith('Baseline saved in baselines. '))
        self.assertIn(str(stored), window.verdict.sentence.toolTip())
        # Saving leaves the comparison off; the saved folder is offered now.
        self.assertEqual((window.comparing, window.compare_button.text()), (False, 'Compare with: nothing \u25be'))
        self.assertEqual(button.text(), 'Compare with baselines')
        self.click(window)
        self.finish(window)
        self.assert_state(window, 'UNCHANGED')
        self.assertFalse(button.isVisible())
        self.assertEqual(window.compare_button.text(), 'Compare with: baselines \u25be')

        several_differences(project)
        window.check_outdated()
        self.assert_state(window, 'OUTDATED')
        self.assertEqual(button.text(), 'Run again')
        self.click(window)
        self.finish(window)
        self.assert_state(window, 'CHANGED')
        walk = [('Out_Value', 0, '1 of 3'), ('Out_Twice', 0, '2 of 3'), ('Out_High', 21, '3 of 3'),
                ('Out_Value', 0, '1 of 3')]
        for position, (name, tick, text) in enumerate(walk):
            if position:
                self.click(window)
            self.assertEqual((window.inspector.name.full, window.scope.cursor, button.text()),
                             (name, tick, f'Next difference ({text})'))
        # F4 does the same as the button.
        window.act_next.trigger()
        self.assertEqual((window.inspector.name.full, button.text()), ('Out_Twice', 'Next difference (2 of 3)'))
        # The position stays with a signal that does not differ and follows one that does.
        window.select('signal:In_Value')
        self.assertEqual(button.text(), 'Next difference (2 of 3)')
        window.select('signal:Out_High')
        self.assertEqual(button.text(), 'Next difference (3 of 3)')

    def test_open_file_and_show_log(self):
        from studio.session import Location

        window, project = self.opened('errors')
        source = project.parent / 'ctrl.c'
        good = source.read_text(encoding='utf-8')
        source.write_text(good.replace('++runs;', '++runs; missing_name = 1;'), encoding='utf-8')
        self.run_scenario(window)
        self.assert_state(window, 'ERROR')
        self.assertEqual(window.verdict.action_button.text(), 'Open file')
        line = 1 + next(index for index, text in enumerate(good.splitlines()) if '++runs;' in text)
        opened, shown = [], []
        window.open_path = shown.append
        with (patch('studio.mainwindow.find_vscode', return_value=Path('Code.exe')),
              patch('studio.mainwindow.open_vscode', lambda *args: opened.append(args))):
            self.click(window)
        (program, option, place), = opened
        self.assertEqual((program, option), (Path('Code.exe'), '-g'))
        self.assertRegex(place, rf'^{re.escape(str(source))}:{line}:\d+$')

        # Without VS Code a file is only shown; what Windows might run is never handed to it.
        other = {name: project.parent / name for name in ('tool.bat', 'tool.exe', 'script.py', 'ctrl.h')}
        for path in other.values():
            path.write_text('', encoding='utf-8')
        with (patch('studio.mainwindow.find_vscode', return_value=None),
              patch('studio.mainwindow.open_vscode', lambda *_: self.fail('There is no VS Code'))):
            self.click(window)
            for path in other.values():
                window.open_location(Location(str(path), 1, None, 'error'))
        self.assertEqual(shown, [source, project.parent, project.parent, project.parent, other['ctrl.h']])
        window.open_location(Location(str(project.parent / 'gone.c'), 1, None, 'error'))
        self.assertIn('is not there any more', self.messages.pop())

        # Columns that do not fit are a table; the output that says the same is closed.
        source.write_text(good, encoding='utf-8')
        bad = project.parent / 'bad.csv'
        bad.write_text('time_ms,set.Nothing,set.Value_In\n0,1,2\n', encoding='utf-8')
        self.run_scenario(window, 'bad.csv')
        self.assert_state(window, 'ERROR')
        self.assertEqual(window.verdict.sentence.full, '2 columns of the scenario do not fit this project')
        table = window.ready.problems
        self.assertEqual([table.item(row, 0).text() for row in range(table.rowCount())],
                         ['set.Nothing', 'set.Value_In'])
        self.assertIn('set.In_Value', table.item(1, 2).text())
        self.assertTrue(table.isVisible())
        self.assertFalse(window.ready.log.isVisible())
        window.ready.copy_button.click()
        self.assertEqual(self.application.clipboard().text().splitlines()[1].split('\t')[0], 'set.Nothing')
        window.ready.output_button.click()
        self.assertTrue(window.ready.log.isVisible())
        self.assertIn('2 unknown fields', window.ready.log.toPlainText())
        shown.clear()
        self.assertEqual(window.verdict.action_button.text(), 'Open scenario')
        self.click(window)
        self.assertEqual(shown, [bad])

        # An error that names no file and line. The open output of the last error does not matter.
        bad.write_text('time_ms,set.In_Value\n', encoding='utf-8')
        self.run_scenario(window, 'bad.csv')
        self.assert_state(window, 'ERROR')
        self.assertFalse(window.ready.problems.isVisible())
        self.assertTrue(window.ready.log.isVisible())
        self.assertEqual(window.verdict.action_button.text(), 'Show log')
        window.activateWindow()
        self.click(window)
        self.assertTrue(window.ready.log.hasFocus())

        # A refused comparison is a result: its message is in the output below the scope.
        window.add_scenario(project.parent / 'good.csv')
        self.assertTrue(window.save_baseline())
        self.finish(window)
        # Another input with its expected value, so that only the comparison is refused.
        lines = (project.parent / 'good.csv').read_text(encoding='utf-8').replace('100,10,11', '100,11,12')
        (project.parent / 'good.csv').write_text(lines, encoding='utf-8')
        self.assertTrue(window.compare_with(project.parent / 'baselines'))
        self.finish(window)
        self.assert_state(window, 'ERROR')
        self.assertIn('Cannot compare with the baseline', window.verdict.sentence.full)
        self.assertEqual(window.verdict.action_button.text(), 'Show log')
        window.tabs.setCurrentWidget(window.assumptions)
        self.click(window)
        self.assertIs(window.tabs.currentWidget(), window.output)

    def test_several_errors_no_compiler_and_a_warm_up_over_the_whole_run(self):
        from studio.session import TOOLS_ADVICE

        window, project = self.opened('other states')
        source = project.parent / 'ctrl.c'
        window.output.append_output(f'{source}(3,1): error C2065: first\n{source}(4,1): error C2065: second\n')
        window.show_error(window.scenario())
        self.assertEqual(window.verdict.sentence.full, '2 errors, first: ctrl.c line 3: error C2065: first')
        self.assertEqual(window.verdict.action_button.text(), 'Open file')

        # The advice is long: the bar says what is missing, the ready page what to do about it.
        window.output.clear()
        window.output.append_output('CMake was not found\n')
        window.show_error(window.scenario())
        self.assertEqual(window.verdict.sentence.full, 'No C compiler or CMake was found.')
        self.assertIn(TOOLS_ADVICE, window.ready.note.text())
        self.assertEqual(window.verdict.action_button.text(), 'Show log')

        window.run_settings.warmup_ms = '1000'
        self.run_scenario(window, 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        self.assertIn('the warm-up covers the whole run', window.verdict.sentence.full)
        self.assertEqual(window.verdict.action_button.text(), 'Run settings...')

    def test_compare_menu_finds_baselines_and_never_replaces_one(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window, project = self.opened('compare menu')
        window.activateWindow()
        ctrl = Qt.KeyboardModifier.ControlModifier
        QTest.keyClick(window, Qt.Key.Key_M, ctrl)
        self.assertTrue(window.compare_menu.isVisible())
        window.compare_menu.hide()
        plot = ('Plot only (display mode)', False)
        none = [('Nothing', True), ('Other folder...', False), plot, ('Save as baseline', False)]
        self.assertEqual(self.entries(window), none)

        QTest.keyClick(window, Qt.Key.Key_B, ctrl)
        self.assertTrue(window.engine.running, 'Ctrl+B did not record a baseline')
        self.finish(window)
        self.assert_state(window, 'PASS')
        base = project.parent / 'baselines'
        stored = (base / 'good.silbase').read_bytes()
        self.assertTrue(window.verdict.sentence.full.startswith('Baseline saved in baselines. All 1 expected'))
        self.assertEqual([text for text, _ in self.entries(window)],
                         ['Nothing', 'baselines', 'Other folder...', plot[0], 'Save as baseline'])

        # Its own subfolders and a folder used before are found, deeper ones are not.
        for folder in (base / 'v2', base / 'v2' / 'deeper', project.parent / 'old release'):
            folder.mkdir()
            (folder / 'good.silbase').write_bytes(stored)
        window.ask_folder = lambda *_: str(project.parent / 'old release')
        self.assertTrue(window.choose_baseline())
        self.finish(window)
        self.assert_state(window, 'PASS')
        self.assertIn('same outputs as the baseline', window.verdict.sentence.full)
        v2 = str(Path('baselines') / 'v2')
        self.assertEqual(self.entries(window), [('Nothing', False), ('baselines', False), (v2, False),
                                                ('old release', True), ('Other folder...', False), plot,
                                                ('Save as baseline', False)])
        # A baseline that is gone is not offered.
        (base / 'v2' / 'good.silbase').unlink()
        self.assertNotIn(v2, [text for text, _ in self.entries(window)])
        window.ask_folder = lambda *_: str(base / 'v2')
        self.assertFalse(window.choose_baseline())
        self.assertIn('holds no baseline of good.csv', self.messages.pop())

        # Another scenario has no baseline there: said before the run, which then does not fail.
        window.add_scenario(project.parent / 'open.csv')
        self.assertEqual([text for text, _ in self.entries(window)],
                         ['Nothing', 'Other folder...', plot[0], 'Save as baseline'])
        outside = str(self.root / 'releases' / 'r1')
        self.assertEqual(window._short_folder_name(outside), str(Path('\u2026') / 'releases' / 'r1'))
        self.assertEqual(window.compare_button.text(), 'Compare with: old release (no baseline) \u25be')
        questions = []
        window.confirm = lambda text, accept: questions.append((text, accept)) and False
        self.assertFalse(window.run())
        self.assertFalse(window.engine.running)
        self.assertIn('holds no baseline of open.csv', questions[0][0])
        self.assertTrue(window.comparing)
        window.confirm = lambda *_: True
        self.assertTrue(window.run())
        self.finish(window)
        self.assert_state(window, 'NOT CHECKED')
        self.assertFalse(window.comparing)

        # The default folder holds the baseline already: another folder is asked for, starting there.
        window.add_scenario(project.parent / 'good.csv')
        new = project.parent / 'new release'
        new.mkdir()
        answers, asked = [str(project.parent / 'old release'), str(new)], []
        window.ask_folder = lambda title, start: asked.append((title, start)) or answers.pop(0)
        self.assertTrue(window.save_baseline())
        self.finish(window)
        self.assertEqual([start for _, start in asked], [str(base), str(project.parent / 'old release')])
        self.assertTrue(all('never replaced' in title for title, _ in asked))
        self.assertTrue((new / 'good.silbase').is_file())
        self.assertEqual((base / 'good.silbase').read_bytes(), stored)

    def test_a_failed_run_and_a_folder_that_cannot_be_written(self):
        window, project = self.opened('not saved')
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        # The engine records no baseline of a failed run, so none is started.
        self.assertFalse(window.save_baseline())
        self.assertFalse(window.engine.running)
        self.assertIn('records no baseline of a failed run', self.messages.pop())
        self.assertFalse((project.parent / 'baselines').exists())

        # A run that fails only now says that nothing was saved.
        self.run_scenario(window, 'good.csv')
        window.add_scenario(project.parent / 'wrong.csv')
        self.assertTrue(window.save_baseline())
        self.finish(window)
        self.assert_state(window, 'FAIL')
        self.assertIn('No baseline was saved', self.messages.pop())
        self.assertFalse((project.parent / 'baselines' / 'wrong.silbase').exists())
        self.assertNotIn('Baseline saved', window.verdict.sentence.full)

        # A file stands where the folder would be.
        (project.parent / 'baselines').rmdir()
        (project.parent / 'baselines').write_text('', encoding='utf-8')
        window.add_scenario(project.parent / 'good.csv')
        asked = []
        window.ask_folder = lambda title, start: asked.append(title) or str(project.parent / 'elsewhere')
        self.assertTrue(window.save_baseline())
        self.finish(window)
        self.assertIn('nothing can be written', asked[0])
        self.assertTrue((project.parent / 'elsewhere' / 'good.silbase').is_file())

    def test_settings_of_the_earlier_version(self):
        from PySide6.QtCore import QSettings
        from studio.session import project_id

        project = write_project(self.root / 'stored')
        home = self.root / 'stored home'
        kept = project.parent / 'my baselines'
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(home)}):
            window = self.window()
            window.open_project(project)
            window.ask_folder = lambda *_: str(kept)
            (project.parent / 'baselines').write_text('', encoding='utf-8')
            self.assertTrue(window.save_baseline())
            self.finish(window)
            window.close()
            stored = QSettings(str(home / 'settings.ini'), QSettings.Format.IniFormat)
            stored.clear()
            stored.setValue(f'projects/{project_id(project)}/baseline', str(kept))
            stored.setValue(f'projects/{project_id(project)}/compare', 'yes')
            stored.sync()
            window = self.window()
            window.open_project(project)
            self.assertEqual((window.comparing, window.compare_button.text()),
                             (True, 'Compare with: my baselines \u25be'))
            self.run_scenario(window)
            self.assertIn('same outputs as the baseline', window.verdict.sentence.full)


def codegen_folder(folder, components=2):
    """A codegen root with one composition, as scripts/scale_check.py writes it."""
    from scripts.scale_check import write_project as write_codegen

    folder.mkdir(parents=True, exist_ok=True)
    write_codegen(folder, components, 5)
    return folder / 'codegen'


class TestNewProject(WindowCase):
    def dialog(self, window, root=None):
        from studio.dialogs import NewProjectDialog

        dialog = NewProjectDialog(window, root)
        dialog.message = self.messages.append
        self.addCleanup(dialog.close)
        dialog.show()
        settle()
        return dialog

    def test_place_in_a_redirected_documents_folder(self):
        from PySide6.QtCore import QStandardPaths
        from studio.dialogs import documents_folder

        codegen = codegen_folder(self.root / 'redirected')
        redirected = self.root / 'OneDrive - C\u00f4ng ty' / 'T\u00e0i li\u1ec7u'
        window = self.window()
        with (patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': ''}),
              patch.object(QStandardPaths, 'writableLocation', lambda *_: str(redirected))):
            self.assertEqual(documents_folder(), redirected)
            dialog = self.dialog(window, codegen)
            wait_until(lambda: dialog.pages.currentIndex() == 1)
        self.assertEqual(dialog.path, redirected / 'ASW SIL' / 'System' / 'project.json')
        self.assertTrue(dialog.path.is_file())

    def test_the_written_project_moves_to_another_place(self):
        codegen = codegen_folder(self.root / 'move')
        documents = self.root / 'move documents'
        target = self.root / 'another place' / 'deeper' / 'mine.json'
        target.parent.mkdir(parents=True)
        window = self.window()
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': str(documents)}):
            dialog = self.dialog(window, codegen)
            wait_until(lambda: dialog.pages.currentIndex() == 1)
        first = dialog.path
        existing = target.with_name('existing.json')
        existing.write_text('mine', encoding='utf-8')
        for answer, message in ((existing, 'never replaced'), (codegen / 'p.json', 'inside the codegen root')):
            dialog.ask_save = lambda *_, answer=answer: str(answer)
            dialog.move_button.click()
            self.assertIn(message, self.messages.pop())
            self.assertEqual((dialog.path, first.is_file()), (first, True))
        self.assertEqual(existing.read_text(encoding='utf-8'), 'mine')
        order = [(entry['instance'], entry['event']) for entry in dialog.entries]
        row = next(row for row in range(len(order)) if dialog.can_move(row, 1))
        dialog.schedule.selectRow(row)
        dialog.down.click()
        moved = [(entry['instance'], entry['event']) for entry in dialog.entries]
        self.assertNotEqual(moved, order)
        dialog.ask_save = lambda *_: str(target)
        dialog.move_button.click()
        self.assertFalse(documents.exists(), 'The first place must not keep a second project')
        self.assertIn(str(target), dialog.answers.text())
        dialog.action.click()
        self.assertEqual(dialog.created, target)
        project = json.loads(target.read_text(encoding='utf-8'))
        self.assertEqual((target.parent / project['root']).resolve(), codegen.resolve())
        self.assertEqual([(entry['instance'], entry['event']) for entry in project['schedule']], moved)

    def test_nothing_is_written_inside_the_codegen_root(self):
        codegen = codegen_folder(self.root / 'inside')
        window = self.window()
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': str(codegen / 'docs')}):
            dialog = self.dialog(window, codegen)
            wait(dialog.finished_step)
        self.assertEqual((dialog.pages.currentIndex(), dialog.place), (0, None))
        self.assertIn('inside the codegen root', dialog.status.text())
        self.assertFalse(dialog.action.isEnabled())
        dialog.ask_save = lambda *_: str(codegen / 'arxml' / 'project.json')
        dialog.choose_place()
        self.assertIn('inside the codegen root', self.messages.pop())
        self.assertIsNone(dialog.place)
        dialog.ask_save = lambda *_: str(self.root / 'inside project' / 'here.json')
        dialog.choose_place()
        self.assertTrue(dialog.action.isEnabled())
        # The folder is made only when the project is written.
        self.assertFalse((self.root / 'inside project').exists())
        dialog.action.click()
        wait_until(lambda: dialog.pages.currentIndex() == 1)
        self.assertTrue((self.root / 'inside project' / 'here.json').is_file())
        self.assertFalse((codegen / 'docs').exists())

    def test_several_compositions_are_the_choice_of_the_user(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from scripts.scale_check import document, named

        codegen = codegen_folder(self.root / 'several')
        (codegen / 'arxml' / 'second.arxml').write_text(
            document('Other', [named('COMPOSITION-SW-COMPONENT-TYPE', 'Second', '<COMPONENTS></COMPONENTS>')]),
            encoding='utf-8')
        window = self.window()
        dialog = self.dialog(window)
        self.assertTrue(dialog.root.hasFocus())
        dialog.ask_folder = lambda *_: str(codegen)
        dialog._browse_root()
        wait(dialog.finished_step)
        self.assertEqual([dialog.compositions.itemText(row) for row in range(dialog.compositions.count())],
                         ['/Other/Second', '/Top/System'])
        self.assertEqual(dialog.compositions.currentIndex(), -1)
        self.assertTrue(dialog.compositions.hasFocus())
        self.assertIn('2 compositions', dialog.status.text())
        self.assertFalse(dialog.action.isEnabled())
        self.assertFalse(dialog.engine.running)
        dialog.compositions.setCurrentIndex(1)
        self.assertEqual(dialog.place.parent.name.split()[0], 'System')
        self.assertFalse(dialog.engine.running)
        QTest.mouseClick(dialog.action, Qt.MouseButton.LeftButton)
        wait_until(lambda: dialog.pages.currentIndex() == 1)
        self.assertTrue(dialog.action.hasFocus())

    def test_cancel_and_change_while_the_project_is_created(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        codegen = codegen_folder(self.root / 'cancel')
        documents = self.root / 'cancel documents'
        window = self.window()
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': str(documents)}):
            dialog = self.dialog(window, codegen)
            wait_until(lambda: dialog._task == 'create')
            self.assertTrue(dialog.progress.isVisible())
            self.assertEqual(dialog.status.text(), 'Creating the project...')
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
            self.assertFalse(dialog.isVisible())
            self.assertFalse(dialog.engine.running)
            self.assertIsNone(dialog.created)
            # Nothing is left of it, also not the folders that were made for it.
            self.assertFalse(documents.exists())

            # Change while it is created: it is written at the chosen place instead.
            dialog = self.dialog(window, codegen)
            wait_until(lambda: dialog._task == 'create')
            other = self.root / 'chosen place' / 'project.json'
            dialog.ask_save = lambda *_: str(other)
            QTest.mouseClick(dialog.change_button, Qt.MouseButton.LeftButton)
            wait_until(lambda: dialog.pages.currentIndex() == 1)
        self.assertTrue(other.is_file())
        self.assertFalse(documents.exists())
        self.assertEqual(self.messages, [])

        # A folder that was there before is not taken for the new project, and stopping leaves it as it was.
        existing = self.root / 'existing documents'
        (existing / 'ASW SIL' / 'System').mkdir(parents=True)
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': str(existing)}):
            dialog = self.dialog(window, codegen)
            wait_until(lambda: dialog._task == 'create')
            self.assertEqual(dialog.path.parent.name, 'System 2')
            dialog.reject()
        self.assertEqual(list((existing / 'ASW SIL').rglob('*')), [existing / 'ASW SIL' / 'System'])
        self.assertEqual(self.messages, [])

    def test_many_stubs_do_not_grow_the_dialog(self):
        window = self.window()
        dialog = self.dialog(window)
        dialog.path = self.root / 'a place' / 'project.json'
        dialog.report = {'responses': ['swc_Dem_Set'], 'automatic': [
            *((f'RP_SWC_IoHwAb_DIO_{number}_Set', []) for number in range(150)),
            *((f'RP_Sensor_{number}_Get', ['value', 'state']) for number in range(150))],
            'schedule': [{'order': order, 'instance': f'SWC_{order}', 'event': 'Step', 'period_ms': 10,
                          'reason': 'proposal: composition order'} for order in range(40)]}
        dialog._show_schedule()
        settle()
        room = dialog.screen().availableGeometry()
        self.assertLessEqual(dialog.width(), room.width())
        self.assertLessEqual(dialog.height(), room.height())
        self.assertLess(dialog.minimumSizeHint().height(), 480)
        self.assertLess(dialog.minimumSizeHint().width(), 900)
        self.assertGreater(dialog.schedule.height(), dialog.stubs.height())
        # Those with made up data come first.
        self.assertEqual((dialog.stubs.rowCount(), dialog.stubs.item(0, 1).text()),
                         (301, 'status 0, zero in value, state'))
        self.assertIn('301 operations have no provider', dialog.stub_note.text())
        before = dialog.schedule.height()
        dialog.resize(dialog.width(), dialog.height() - 150)
        settle()
        self.assertLess(dialog.schedule.height(), before)
        dialog.report.update(responses=[], automatic=[])
        dialog._show_stubs()
        self.assertFalse(dialog.stub_box.isVisible())

    def test_closing_the_order_page_keeps_the_project(self):
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from studio.dialogs import NewProjectDialog

        codegen = codegen_folder(self.root / 'keep')
        window = self.window()
        said, timer = [], QTimer()

        def close():
            dialog = QApplication.activeModalWidget()
            if isinstance(dialog, NewProjectDialog) and dialog.pages.currentIndex() == 1:
                said.append(dialog.answers.text())
                timer.stop()
                dialog.cancel.click()

        timer.timeout.connect(close)
        timer.start(20)
        window.new_project(codegen)
        self.assertEqual(len(said), 1)
        self.assertIn(f'Project written: {window.project}', said[0])
        self.assertIs(window.center.currentWidget(), window.ready)

    def test_engine_errors_stay_visible_and_open_their_file(self):
        empty = self.root / 'empty root'
        empty.mkdir()
        window = self.window()
        dialog = self.dialog(window, empty)
        wait(dialog.finished_step)
        self.assertEqual(dialog.status.text(), 'The ARXML cannot be read.')
        self.assertTrue(dialog.error.isVisible())
        self.assertIn('No composition ARXML export below', dialog.error.toPlainText())
        self.assertTrue(dialog.root.hasFocus())
        self.assertFalse(dialog.open_button.isVisible())

        codegen = codegen_folder(self.root / 'damaged')
        damaged = codegen / 'arxml' / 'composition.arxml'
        damaged.write_bytes(damaged.read_bytes()[:400])
        dialog.root.setText(str(codegen))
        dialog.read_compositions()
        wait(dialog.finished_step)
        self.assertIn('composition.arxml:', dialog.error.toPlainText())
        self.assertTrue(dialog.open_button.isVisible())
        opened = []
        window.open_location = opened.append
        dialog.open_button.click()
        self.assertEqual(Path(opened[0].file), damaged)
        self.assertGreater(opened[0].line, 0)


class TestNewLog(WindowCase):
    """Writing log scenarios needs no engine; the files only have to be there."""

    def project(self, name):
        project = write_project(self.root / name)
        can = project.parent / 'can \u00e4'
        can.mkdir()
        for file in ('vehicle.dbc', 'chassis.dbc', 'signals.xlsx', 'drive.blf', 'night.blf'):
            (can / file).write_bytes(b'')
        return project, can

    def dialog(self, window, project, **options):
        from studio.dialogs import LogScenarioDialog

        dialog = LogScenarioDialog(project, window, **options)
        dialog.message = self.messages.append
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.activateWindow()
        settle()
        return dialog

    def answered(self, window, log, answer):
        """window.new_log_scenario with answer(dialog) in place of the user."""
        from studio.dialogs import LogScenarioDialog

        seen = []

        def exec_(dialog):
            dialog.show()
            settle()
            seen.append(answer(dialog))
            return dialog.result()

        with patch.object(LogScenarioDialog, 'exec', exec_):
            window.new_log_scenario(log)
        return seen[0]

    def first_log(self, window, can):
        def answer(dialog):
            self.assertTrue(dialog.full)
            self.assertEqual(dialog.dbc.rowCount(), 0)
            dialog.add_dbc(can / 'vehicle.dbc', '1')
            dialog.add_dbc(can / 'chassis.dbc')
            dialog.definitions.setText(str(can / 'signals.xlsx'))
            dialog.warmup.setText('2000')
            dialog.create_button.click()
            return dialog.created

        return self.answered(window, can / 'drive.blf', answer)

    def test_the_first_log_asks_for_everything_and_the_next_one_for_nothing(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project, can = self.project('next log')
        window = self.window()
        window.open_project(project)
        first = self.first_log(window, can)
        self.assertEqual(first, project.parent / 'drive.json')

        def answer(dialog):
            self.assertFalse(dialog.full)
            self.assertEqual(dialog.summary.full,
                             'vehicle.dbc (channel 1), chassis.dbc; signals.xlsx; warm-up 2000 ms')
            self.assertIn(str(can / 'chassis.dbc'), dialog.summary.toolTip())
            for hidden in (dialog.dbc, dialog.definitions, dialog.warmup, dialog.start, dialog.duration,
                           dialog.missing):
                self.assertFalse(hidden.isVisible(), hidden)
            self.assertTrue(dialog.create_button.isDefault() and dialog.create_button.hasFocus())
            # The name of the log is taken, so another one is proposed.
            self.assertEqual(dialog.name.text(), 'drive 2')
            QTest.keyClick(dialog, Qt.Key.Key_Return)
            return dialog.created

        second = self.answered(window, can / 'drive.blf', answer)
        self.assertEqual(second, project.parent / 'drive 2.json')
        self.assertEqual(json.loads(second.read_text(encoding='utf-8')), {
            'log': 'can \u00e4/drive.blf', 'signals': 'can \u00e4/signals.xlsx', 'warmup_ms': 2000,
            'dbc': [{'file': 'can \u00e4/vehicle.dbc', 'channel': 1}, 'can \u00e4/chassis.dbc']})
        self.assertEqual(window.scenario(), second)
        self.assertEqual(self.messages, [])

    def test_a_wrong_definitions_file_is_replaced_in_the_scenario(self):
        from studio.dialogs import LogScenarioDialog

        project, can = self.project('wrong file')
        window = self.window()
        window.open_project(project)
        (can / 'other.xlsx').write_bytes(b'')
        path = self.first_log(window, can)
        spec = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps({**spec, 'start_ms': 40}), encoding='utf-8')
        window.fill_scenarios(path)
        window.enable()
        # As after a run that failed because of the file.
        window.output.setPlainText(f'FAIL {path}: 172 problems found in the log scenario\n  Input a: b')
        window.show_error(path)
        window.enable()
        self.assertTrue(window.ready.edit_button.isVisible() and window.act_edit_log.isEnabled())

        def exec_(dialog):
            dialog.show()
            settle()
            self.assertTrue(dialog.full and dialog.start.isVisible())
            self.assertEqual((dialog.log.text(), dialog.definitions.text(), dialog.warmup.text(), dialog.start.text()),
                             (str(can / 'drive.blf'), str(can / 'signals.xlsx'), '2000', '40'))
            self.assertEqual(dialog._dbc_rows(), [(str(can / 'vehicle.dbc'), '1'), (str(can / 'chassis.dbc'), '')])
            dialog.message = self.messages.append
            dialog.definitions.setText(str(can / 'other.xlsx'))
            change(dialog)
            dialog.create_button.click()
            return dialog.result()

        def change(dialog):
            path.write_text(path.read_text(encoding='utf-8') + '\n', encoding='utf-8')

        with patch.object(LogScenarioDialog, 'exec', exec_):
            window.ready.edit_button.click()
            self.assertIn('was changed outside', self.messages.pop())
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['signals'], spec['signals'])
            change = lambda dialog: None  # noqa: E731
            window.ready.edit_button.click()
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')),
                         {**spec, 'signals': 'can \u00e4/other.xlsx', 'start_ms': 40})
        self.assertEqual((window.scenario(), window.verdict.state, self.messages), (path, 'NOT RUN', []))
        self.assertEqual(window._log_inputs()['signals'], str(can / 'other.xlsx'))

        path.write_text('{"log": "x.blf"}', encoding='utf-8')
        window.edit_log_scenario()
        self.assertIn('not a complete log scenario', self.messages.pop())
        window.add_scenario(project.parent / 'normal.csv')
        self.assertFalse(window.act_edit_log.isEnabled() or window.ready.edit_button.isVisible())

    def test_inputs_of_the_newest_log_scenario_and_a_missing_file(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project, can = self.project('from file')
        for name, file, age in (('old.json', 'chassis.dbc', 100), ('newer.json', 'vehicle.dbc', 0)):
            path = project.parent / name
            path.write_text(json.dumps({'log': 'can \u00e4/drive.blf', 'dbc': [f'can \u00e4/{file}'],
                                        'signals': 'can \u00e4/signals.xlsx'}), encoding='utf-8')
            os.utime(path, (path.stat().st_atime, path.stat().st_mtime - age))
        window = self.window()
        window.open_project(project)
        inputs = window._log_inputs()
        self.assertEqual(inputs, {'dbc': [[str(can / 'vehicle.dbc'), '']], 'signals': str(can / 'signals.xlsx'),
                                  'warmup': ''})

        (can / 'vehicle.dbc').unlink()
        dialog = self.dialog(window, project, log=can / 'night.blf', inputs=inputs)
        self.assertFalse(dialog.full)
        self.assertEqual(dialog.missing.text(), 'Missing: vehicle.dbc; replace it with Change.')
        self.assertTrue(dialog.missing.isVisible())
        self.assertFalse(dialog.create_button.isEnabled())
        self.assertTrue(dialog.change_button.hasFocus())
        dialog.create()
        self.assertIn('Missing', self.messages.pop())
        QTest.mouseClick(dialog.change_button, Qt.MouseButton.LeftButton)
        settle()
        self.assertTrue(dialog.full and dialog.dbc.isVisible())
        self.assertFalse(dialog.dbc.item(0, 0).icon().isNull())
        self.assertEqual(dialog.missing.text(), 'Missing: vehicle.dbc; replace it.')
        dialog.dbc.selectRow(0)
        dialog.remove_button.click()
        dialog.add_dbc(can / 'chassis.dbc')
        self.assertTrue(dialog.create_button.isEnabled())
        self.assertFalse(dialog.missing.isVisible())
        # Start and duration are below More and are never taken over.
        self.assertFalse(dialog.start.isVisible())
        dialog.more_button.click()
        self.assertTrue(dialog.start.isVisible() and dialog.duration.isVisible())
        self.assertEqual((dialog.start.text(), dialog.duration.text()), ('', ''))
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertIsNone(dialog.created)
        self.assertEqual(sorted(path.name for path in project.parent.glob('*.json')),
                         ['newer.json', 'old.json', 'project.json'])


@unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools packages are unavailable')
class TestCheckInputs(WindowCase):
    """Check inputs of the log dialog, with the engine and the example of the repository."""

    def test_the_table_follows_the_entered_files(self):
        from studio.dialogs import LogScenarioDialog

        folder = self.root / 'mapping ä'
        shutil.copytree(ROOT / 'examples' / 'mapping', folder)
        window = self.window()
        window.open_project(folder / 'project.json')
        dialog = LogScenarioDialog(folder / 'project.json', window, scenario=folder / 'drive.json')
        dialog.message = self.messages.append
        self.addCleanup(dialog.close)
        dialog.show()
        settle()
        before = sorted(path.name for path in folder.iterdir())
        table = dialog.check_table

        def check():
            dialog.check_button.click()
            self.assertFalse(dialog.check_button.isEnabled())
            wait(dialog.checked)
            return [(table.item(row, 0).text(), table.item(row, 1).text()) for row in range(table.rowCount())]

        dialog.definitions.setText(str(folder / 'mapping.csv'))
        rows = check()
        self.assertTrue(table.isVisible())
        self.assertIn(('OK', 'RP_Vehicle_Speed'), rows)
        self.assertEqual({word for word, _ in rows}, {'OK', 'Constant'}, rows)
        self.assertNotIn('cannot run', dialog.check_status.text())

        # Another file: what was shown is not about it.
        text = (folder / 'mapping.csv').read_text(encoding='utf-8')
        (folder / 'wrong.csv').write_text(text.replace('VehSpd', 'NoSuchSignal'), encoding='utf-8')
        dialog.definitions.setText(str(folder / 'wrong.csv'))
        self.assertFalse(table.isVisible())
        self.assertEqual(dialog.check_status.text(), '')
        rows = check()
        self.assertEqual(rows[0], ('Problem', 'RP_Vehicle_Speed'))
        self.assertIn('NoSuchSignal', table.item(0, 4).text())
        self.assertIn('This scenario cannot run', dialog.check_status.text())

        # A project that cannot be read is said, not shown as an empty table; closing ends a running check.
        project = folder / 'project.json'
        good = project.read_text(encoding='utf-8')
        project.write_text('{', encoding='utf-8')
        check()
        self.assertFalse(table.isVisible())
        self.assertIn('cannot be checked', dialog.check_status.text())
        project.write_text(good, encoding='utf-8')
        dialog.check_button.click()
        self.assertTrue(dialog.engine.running)
        kept = Path(dialog._check_folder.name)
        arguments = dialog.engine.process.arguments()
        # Everything that a stopped engine leaves behind lies in the folder that goes with the dialog.
        self.assertEqual(Path(arguments[arguments.index('--work-dir') + 1]).parent, kept)
        dialog.reject()
        self.assertFalse(dialog.engine.running)
        self.assertFalse(kept.exists())
        self.assertEqual(sorted(path.name for path in folder.iterdir()), sorted([*before, 'wrong.csv']))
        self.assertEqual(self.messages, [])


class TestSignalListAndDetails(WindowCase):
    """The signal list, the preview lane and the bottom area, with hand-made results."""

    def shown(self, name, make=None, home=None):
        from studio.model import Run
        from tests.test_studio_model import hand_made

        project = self.root / name / 'project.json'
        if not project.is_file():
            write_project(project.parent)
        window = self.window()
        window.open_project(project)
        with tempfile.TemporaryDirectory() as folder:
            run = Run.load((make or hand_made)(folder))
        window.show_run(run, {'scenario': window.scenario(), 'settings': window.settings_key()})
        settle()
        return window

    def click(self, window, key, box=False):
        """Click the name, or the check box, of a signal in the list."""
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        tree, item = window.signals.tree, window.signals.items[key]
        parent = item.parent()
        while parent is not None:
            parent.setExpanded(True)
            parent = parent.parent()
        tree.scrollToItem(item)
        settle()
        rect = tree.visualItemRect(item)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(rect.left() + 9, rect.center().y()) if box else rect.center())
        settle()

    def lanes(self, window):
        """The lanes without their prefix; the preview has a star."""
        preview = window.scope.preview
        return [[key.partition(':')[2] + ('*' if key == preview else '') for key in lane]
                for lane in window.scope.lane_keys()]

    def test_a_long_list_starts_closed_except_for_differences(self):
        from PySide6.QtCore import Qt

        window = self.shown('long list')
        tree = window.signals.tree
        tops = [tree.topLevelItem(index) for index in range(tree.topLevelItemCount())]
        self.assertTrue(all(top.isExpanded() for top in tops), 'A short list is open')

        with patch('studio.signals.LONG_LIST', 2):
            window = self.shown('long list 2')
            signals, tree = window.signals, window.signals.tree
            for index in range(tree.topLevelItemCount()):
                top = tree.topLevelItem(index)
                keys = [key for key, item in signals.items.items() if top in (item.parent(), item.parent().parent())]
                current = window.inspector.column.key if window.inspector.column else None
                different = any(not signals.items[key].icon(0).isNull() for key in keys)
                self.assertEqual(top.isExpanded(), different or current in keys, top.text(0))
            closed = next(tree.topLevelItem(index) for index in range(tree.topLevelItemCount())
                          if not tree.topLevelItem(index).isExpanded())
            # A search opens what it finds and closes it again.
            name = next(item.data(0, Qt.ItemDataRole.UserRole + 2) for item in signals.items.values()
                        if closed in (item.parent(), item.parent().parent()))
            signals.search.setText(name)
            self.assertTrue(closed.isExpanded())
            signals.search.setText('')
            self.assertFalse(closed.isExpanded())

    def test_assumptions_stand_in_groups(self):
        window = self.shown('groups')
        run = window.run_data
        run.assumptions = [f'operation S{index} answers status=0' for index in range(30)] + ['input A held at 0']
        window.assumptions.set_run(run)
        tree = window.assumptions.list
        self.assertEqual([(tree.topLevelItem(index).text(0), tree.topLevelItem(index).isExpanded())
                          for index in range(tree.topLevelItemCount())],
                         [('Inputs without data (1)', True), ('Operations answered by a stub (30)', False)])
        window._show_verdict()
        self.assertEqual(window.verdict.assumptions_button.text(), '31 assumptions, 1 without data')

    def test_every_signal_once_under_its_writer(self):
        window = self.shown('list once')
        tree = window.signals.tree

        def walk(item, path):
            key = item.data(0, 0x100)
            if key:
                yield path, key
            for index in range(item.childCount()):
                yield from walk(item.child(index), (*path, item.text(0)))

        entries = [entry for index in range(tree.topLevelItemCount()) for entry in walk(tree.topLevelItem(index), ())]
        self.assertEqual(sorted(key for _, key in entries), sorted(column.key for column in window.run_data.columns))
        self.assertEqual([tree.topLevelItem(index).text(0) for index in (0, 1)], ['2 different', 'Scenario inputs'])
        places = {key: path for path, key in entries}
        # Torque is written by ctrl and read by sink; it differs, so it stands above all components, and there alone.
        self.assertEqual(places['signal:Torque'], ('2 different',))
        self.assertEqual(places['signal:Speed'], ('Scenario inputs',))
        self.assertEqual(places['irv:ctrl.State'], ('ctrl', 'IRVs'))
        ctrl = next(tree.topLevelItem(index) for index in range(tree.topLevelItemCount())
                    if tree.topLevelItem(index).text(0) == 'ctrl')
        closed = {ctrl.child(index).text(0): ctrl.child(index).isExpanded() for index in range(ctrl.childCount())
                  if ctrl.child(index).childCount()}
        self.assertEqual(closed, {'IRVs': False, 'Calls': False})
        torque = window.signals.items['signal:Torque']
        self.assertEqual(torque.text(0), 'Torque')
        self.assertIn('differs from its expected value in 2 ticks, first at 20 ms', torque.toolTip(0))
        self.assertIn('differs from the baseline', torque.toolTip(0))
        self.assertFalse(torque.icon(0).isNull())

    def test_long_names_can_be_told_apart_in_both_lists(self):
        output = {}

        def make(folder):
            path, output['key'] = forty_inputs(folder)
            return path

        window = self.shown('names', make)
        items = [item for key, item in window.signals.items.items() if 'Sensor' in key]
        self.assertEqual(len(items), 38)
        shown = [item.text(0) for item in items]
        self.assertEqual(len(set(shown)), 38, shown[:5])
        metrics, tree = window.signals.tree.fontMetrics(), window.signals.tree
        for item in items:
            self.assertIn('\u2026', item.text(0))
            self.assertLessEqual(metrics.horizontalAdvance(item.text(0)), tree.visualItemRect(item).width() or 10000)
            self.assertIn('R_DoorLeftFront_WindowPosition_Sensor', item.toolTip(0))
        window.select(output['key'])
        settle()
        table = window.inspector.list
        names = [table.item(row, 0) for row in range(1, table.rowCount())]
        self.assertEqual(len({item.text() for item in names}), len(names), [item.text() for item in names[:5]])
        self.assertTrue(all(item.toolTip().startswith('R_') for item in names))

    def test_search_finds_words_of_signals_and_components(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        output = {}

        def make(folder):
            path, output['key'] = forty_inputs(folder)
            return path

        window = self.shown('search', make)
        search, listed = window.signals.search, window.signals.visible_keys
        window.activateWindow()
        QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(search.hasFocus())
        # Several words in any order, against the full name although the list shows a shortened one.
        QTest.keyClicks(search, 'filtered sensor07')
        self.assertEqual(listed(), ['signal:R_DoorLeftFront_WindowPosition_Sensor07_DE_FilteredRawValue'])
        search.setText('antipinch protection movement')
        self.assertEqual(listed(), [output['key']])
        # A component name finds what it writes and what it reads from the scenario.
        search.setText('doorcontrol')
        self.assertEqual(len(listed()), 41)
        search.setText('ratio supply')
        QTest.keyClick(search, Qt.Key.Key_Return)
        key = 'signal:R_Ratio_DE_SupplyVoltageRatio'
        self.assertEqual((window.inspector.target, window.scope.preview), (('column', key), key))
        QTest.keyClick(search, Qt.Key.Key_Escape)
        self.assertEqual((search.text(), len(listed())), ('', 41))

    def test_filters_leave_the_selection_alone(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.shown('filters')
        buttons = window.signals.buttons
        self.assertEqual(buttons['different'].text(), 'Different (2)')
        window.select('signal:Speed')
        for name, expected in (('different', ['signal:Torque', 'signal:Mode']),
                               ('scope', ['signal:Torque', 'signal:Mode']), ('all', None)):
            QTest.mouseClick(buttons[name], Qt.MouseButton.LeftButton)
            self.assertEqual([other for other, button in buttons.items() if button.isChecked()], [name])
            if expected:
                self.assertEqual(window.signals.visible_keys(), expected)
            self.assertEqual(window.inspector.target, ('column', 'signal:Speed'))
        QTest.mouseClick(buttons['scope'], Qt.MouseButton.LeftButton)
        window.follow('signal:Speed')
        self.assertIn('signal:Speed', window.signals.visible_keys())

    def test_a_click_previews_and_the_box_pins(self):
        from PySide6.QtCore import QMimeData, Qt
        from studio.scope import KEYS_MIME

        window = self.shown('preview')
        scope, items = window.scope, window.signals.items
        start = [['Torque'], ['Mode']]
        self.assertEqual(self.lanes(window), start)

        self.click(window, 'signal:Speed')
        self.assertEqual(self.lanes(window), [*start, ['Speed*']])
        self.assertIn('preview', scope.lanes[-1].legend_text)
        self.assertNotIn('preview', scope.lanes[0].legend_text)
        self.assertEqual(items['signal:Speed'].checkState(0), Qt.CheckState.PartiallyChecked)
        self.assertEqual(window.inspector.target, ('column', 'signal:Speed'))
        # The next click takes the place of the preview; walking the list does not add lanes.
        self.click(window, 'irv:ctrl.State')
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State*']])
        self.assertEqual(items['signal:Speed'].checkState(0), Qt.CheckState.Unchecked)
        self.click(window, 'irv:ctrl.State', box=True)
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State']])
        self.assertEqual(items['irv:ctrl.State'].checkState(0), Qt.CheckState.Checked)
        self.assertNotIn('preview', scope.lanes[-1].legend_text)
        # The box neither selects nor shows.
        self.click(window, 'signal:Speed', box=True)
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State'], ['Speed']])
        self.assertEqual(window.inspector.target, ('column', 'irv:ctrl.State'))
        self.click(window, 'signal:Speed', box=True)
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State']])
        self.click(window, 'signal:Speed')
        # A click on what is pinned adds nothing and leaves the preview.
        self.click(window, 'irv:ctrl.State')
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State'], ['Speed*']])
        self.click(window, 'irv:ctrl.State', box=True)
        self.assertEqual(self.lanes(window), [*start, ['Speed*']])
        # Following an input in the inspector uses the same lane.
        window.follow('signal:Torque')
        window.inspector.followed.emit('irv:ctrl.State')
        self.assertEqual(self.lanes(window), [*start, ['ctrl.State*']])
        # A pinned signal goes above the preview, which stays last.
        scope.add_column('signal:Speed')
        self.assertEqual(self.lanes(window), [*start, ['Speed'], ['ctrl.State*']])
        scope.remove_column('signal:Speed')

        # Dragging keeps it, from the list or as a lane.
        data = QMimeData()
        data.setData(KEYS_MIME, json.dumps(['irv:ctrl.State']).encode())
        scope.drop(data, 0)
        self.assertEqual((self.lanes(window), scope.preview), ([['Torque', 'ctrl.State'], ['Mode']], None))
        window.follow('signal:Speed')
        scope.move_lane(2, -2)
        self.assertEqual((self.lanes(window)[0], scope.preview), (['Speed'], None))

    def test_the_preview_is_not_stored_as_part_of_the_view(self):
        window = self.shown('stored preview')
        window.follow('signal:Speed')
        # A new result of the same project keeps it.
        window.show_run(window.run_data, window.run_context)
        settle()
        self.assertEqual(self.lanes(window), [['Torque'], ['Mode'], ['Speed*']])
        window.close()
        window = self.shown('stored preview')
        self.assertEqual(self.lanes(window), [['Torque'], ['Mode']])

    def test_the_highlight_follows_the_inspector(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtTest import QTest

        window = self.shown('highlight')
        tree, items = window.signals.tree, window.signals.items

        def marked():
            return [key for key, item in items.items() if item.isSelected()]

        self.assertEqual((marked(), tree.currentItem()), (['signal:Torque'], items['signal:Torque']))
        QTest.mouseClick(window.verdict.action_button, Qt.MouseButton.LeftButton)
        self.assertEqual(marked(), ['signal:Mode'])
        window.follow('irv:ctrl.State')
        self.assertEqual(marked(), ['irv:ctrl.State'])
        self.assertTrue(items['irv:ctrl.State'].parent().isExpanded())
        QTest.mouseClick(window.inspector.back, Qt.MouseButton.LeftButton)
        self.assertEqual(marked(), ['signal:Mode'])
        QTest.mouseClick(window.inspector.forward, Qt.MouseButton.LeftButton)
        self.assertEqual(marked(), ['irv:ctrl.State'])
        window.inspector.show_component('sink')
        self.assertEqual(marked(), [])

        # A click in the list leaves the list where it is, also for an item that is only partly in view.
        window.close()
        window = self.shown('highlight long', lambda folder: forty_inputs(folder)[0])
        tree, items = window.signals.tree, window.signals.items
        bar = tree.verticalScrollBar()
        # Low enough for a scroll bar with the small rows of any font.
        window.resize(1280, 520)
        settle()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(0)
        settle()
        # At least three pixels of it, or the click below would meet the row above.
        low = max((item for item in items.values() if tree.visualItemRect(item).top() < tree.viewport().height() - 2),
                  key=lambda item: tree.visualItemRect(item).top())
        key = next(key for key, item in items.items() if item is low)
        other = 'signal:R_Ratio_DE_SupplyVoltageRatio'
        rect = tree.visualItemRect(low)
        # On the name, in the part that is in view.
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=QPoint(rect.center().x(), min(rect.center().y(), tree.viewport().height() - 2)))
        settle()
        self.assertEqual((bar.value(), window.inspector.target), (0, ('column', key)))
        # Chosen elsewhere, the list moves to it.
        window.select(other)
        self.assertGreater(bar.value(), 0)
        window.select(key)
        self.assertGreaterEqual(tree.visualItemRect(low).top(), 0)
        self.assertLessEqual(tree.visualItemRect(low).bottom(), tree.viewport().height())

    def test_the_bottom_area_opens_when_asked_and_is_remembered(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        left, ctrl = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(self.root / 'details home')}):
            window = self.shown('details')
            dock, buttons = window.bottom_dock, window.detail_buttons

            def state():
                return None if dock.isHidden() else next(name for name, widget in window.details.items()
                                                         if window.tabs.currentWidget() is widget)

            # Closed also after a FAIL; the bar says how much there is.
            self.assertEqual((window.verdict.state, state()), ('FAIL', None))
            self.assertEqual([button.text() for button in buttons.values()],
                             ['1 assumption, 1 without data', 'Log'])
            QTest.mouseClick(buttons['log'], left)
            self.assertEqual((state(), buttons['log'].isChecked()), ('log', True))
            QTest.mouseClick(buttons['log'], left)
            self.assertEqual((state(), buttons['log'].isChecked()), (None, False))
            QTest.mouseClick(window.verdict.assumptions_button, left)
            self.assertEqual(state(), 'assumptions')
            window.show_log()
            self.assertEqual(state(), 'log')

            # The keyboard: Ctrl+1 to 4, Space on a button of the bar, and Escape from inside.
            window.activateWindow()
            QTest.keyClick(window, Qt.Key.Key_3, ctrl)
            self.assertEqual(state(), 'assumptions')
            window.assumptions.list.setFocus()
            QTest.keyClick(window.assumptions.list, Qt.Key.Key_Escape)
            self.assertIsNone(state())
            self.assertTrue(buttons['assumptions'].hasFocus())
            QTest.keyClick(buttons['assumptions'], Qt.Key.Key_Space)
            self.assertEqual(state(), 'assumptions')
            # Ctrl+1 turns the list to the signals that differ and back, Ctrl+2 shows the connections.
            window.suite_dock.raise_()
            QTest.keyClick(window, Qt.Key.Key_1, ctrl)
            settle()
            self.assertEqual((window.signals.isVisible(), window.signals.mode(), len(window.signals.visible_keys())),
                             (True, 'different', 2))
            QTest.keyClick(window, Qt.Key.Key_1, ctrl)
            self.assertEqual(window.signals.mode(), 'all')
            QTest.keyClick(window, Qt.Key.Key_2, ctrl)
            settle()
            self.assertTrue(window.connections.isVisible())
            self.assertFalse(window.scope.scroll.isVisible())
            window.close()

            # Another project, another window: it was left open on the assumptions.
            window = self.shown('details two')
            dock, buttons = window.bottom_dock, window.detail_buttons
            self.assertEqual(state(), 'assumptions')

            def passed(folder):
                return forty_inputs(folder)[0]

            # A result without differences has none to show.
            window.close()
            window = self.shown('details none', passed)
            dock, buttons = window.bottom_dock, window.detail_buttons
            QTest.keyClick(window, Qt.Key.Key_1, ctrl)
            self.assertEqual((state(), window.signals.mode()), ('assumptions', 'all'))
            QTest.mouseClick(buttons['log'], left)
            QTest.mouseClick(buttons['log'], left)
            window.close()
            window = self.shown('details two')
            dock = window.bottom_dock
            self.assertIsNone(state())

    def test_help_names_the_buttons_and_shortcuts_of_the_window(self):
        from PySide6.QtGui import QAction, QKeySequence, QShortcut
        from PySide6.QtWidgets import QAbstractButton
        from studio.dialogs import HELP, LogScenarioDialog, NewProjectDialog

        def plain(text):
            text = re.sub(r' \([^)]*\)$', '', text.replace('&', '').replace('\u25be', '').strip())
            return text.replace('...', '').strip()

        window = self.shown('help')
        window.inspector.tick_section.set_open(True)
        project = window.project
        from studio.case_editor import CaseEditor
        widgets = [window, NewProjectDialog(window), LogScenarioDialog(project, window), CaseEditor(project)]
        for dialog in widgets[1:]:
            self.addCleanup(dialog.close)
        window.project_menu.aboutToShow.emit()
        window.compare_menu.aboutToShow.emit()
        names = {plain(item.text()) for widget in widgets
                 for kind in (QAbstractButton, QAction) for item in widget.findChildren(kind)}
        # Texts that a button takes only in a state of its own.
        names |= {plain(window._run_again()[0]), plain(widgets[1].action.text()), 'Use this order', 'Stop'}
        named = [plain(name) for name in re.findall(r'<b>(.*?)</b>', HELP)]
        self.assertGreater(len(named), 15)
        self.assertEqual([name for name in named if name not in names], [])
        self.assertIn("'Use this order'", (ROOT / 'studio' / 'dialogs.py').read_text(encoding='utf-8'))

        table = HELP.split('<h2>Shortcuts</h2>')[1]
        listed = {QKeySequence(keys).toString() for cell in re.findall(r'<tr><td>(.*?)</td>', table)
                  for keys in cell.split(' / ')}
        bound = {action.shortcut().toString() for action in window.actions() if not action.shortcut().isEmpty()}
        bound |= {shortcut.key().toString() for shortcut in window.findChildren(QShortcut)}
        self.assertEqual(listed - bound, set(), 'Help names a shortcut that the window does not have')
        self.assertEqual(bound - listed, set(), 'The window has a shortcut that Help does not name')


class TestDialogs(WindowCase):
    def drag(self, table, row, before):
        """Let the table handle the drop of its line in front of another one, or below the last."""
        from unittest.mock import Mock
        from PySide6.QtCore import QPointF, Qt

        table.selectRow(row)
        last = before == table.rowCount()
        area = table.visualItemRect(table.item(before - last, 1))
        point = QPointF(area.center().x(), area.bottom() - 1 if last else area.top() + 1)
        event = Mock()
        event.source.return_value = table
        event.position.return_value = point
        table.dropEvent(event)
        event.setDropAction.assert_called_once_with(Qt.DropAction.IgnoreAction)

    def test_new_project_from_codegen_folders(self):
        from studio.dialogs import NewProjectDialog

        codegen = codegen_folder(self.root / 'code gen')
        documents = self.root / 'Documents'
        window = self.window()
        dialog = NewProjectDialog(window, codegen)
        self.addCleanup(dialog.close)
        # One composition and the proposed place: nothing is left to ask, so the order is shown.
        wait_until(lambda: dialog.pages.currentIndex() == 1)
        target = documents / 'ASW SIL' / 'System' / 'project.json'
        self.assertEqual((dialog.compositions.currentText(), dialog.path), ('/Top/System', target))
        self.assertEqual(dialog.schedule.rowCount(), 6)
        for row in range(6):
            why = dialog.schedule.item(row, 4)
            self.assertTrue(why.text().startswith('Proposal: '), why.text())
            self.assertFalse(why.icon().isNull())
        self.assertEqual(dialog.count_label.text(),
                         '6 of 6 lines are only a proposal: check them against your scheduler.')
        self.assertIn(f'Project written: {target}', dialog.answers.text())
        self.assertEqual(dialog.action.text(), 'Use this order')
        order = [(entry['instance'], entry['event']) for entry in dialog.entries]
        # Init events stay before periodic ones, also when a line is dragged.
        self.assertFalse(dialog.can_move(1, 1))
        for row, before in ((0, 4), (3, 1), (5, 0), (1, 6)):
            dialog.schedule.dropped.emit(row, before)
            self.assertEqual([(entry['instance'], entry['event']) for entry in dialog.entries], order)
            self.assertEqual(dialog.warning.text(), 'Init events run before all periodic events.')
        self.drag(dialog.schedule, 5, 2)
        dragged = [(entry['instance'], entry['event']) for entry in dialog.entries]
        self.assertEqual(dragged, [*order[:2], order[5], *order[2:5]])
        self.assertEqual((dialog.schedule.rowCount(), dialog.schedule.currentRow()), (6, 2))
        # Down again: a line that is dropped below the last one becomes the last one.
        self.drag(dialog.schedule, 2, 6)
        self.assertEqual([(entry['instance'], entry['event']) for entry in dialog.entries], order)
        dialog.schedule.selectRow(2)
        dialog.move(1)
        dialog.action.click()
        self.assertEqual(dialog.created, target)
        saved = json.loads(target.read_text(encoding='utf-8'))['schedule']
        order[2], order[3] = order[3], order[2]
        self.assertEqual([(entry['instance'], entry['event']) for entry in saved], order)
        self.assertEqual([entry['order'] for entry in saved], list(range(6)))
        stored = target.read_bytes()

        # A project is there now: another place is proposed, and the file is never replaced.
        again = NewProjectDialog(window, codegen)
        self.addCleanup(again.close)
        wait_until(lambda: again.pages.currentIndex() == 1)
        self.assertEqual(again.path, documents / 'ASW SIL' / 'System 2' / 'project.json')
        third = NewProjectDialog(window)
        self.addCleanup(third.close)
        third.message = self.messages.append
        third.ask_save = lambda *_: str(target)
        third.choose_place()
        self.assertIn('never replaced', self.messages.pop())
        self.assertIsNone(third.place)
        third.root.setText(str(codegen))
        third.ask_save = lambda *_: str(self.root / 'by hand')
        third.choose_place()
        # The file appears after it was chosen.
        (self.root / 'by hand.json').write_bytes(stored)
        third.read_compositions()
        wait(third.finished_step)
        self.assertIn('exists already', self.messages.pop())
        self.assertEqual((third.pages.currentIndex(), third.created), (0, None))
        self.assertEqual(target.read_bytes(), stored)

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

        settings = RunSettingsDialog(RunSettings('10', 'p.json', ['/DA=1', '/DB=2'], ['A=1'], '20'), window).settings()
        self.assertEqual(settings.arguments(),
                         ['--warmup-ms', '10', '--policy', 'p.json', '--cflag=/DA=1', '--cflag=/DB=2',
                          '--tolerance=A=1', '--time-tolerance-ms', '20'])
        # A line that the engine cannot read keeps the dialog open.
        dialog = RunSettingsDialog(RunSettings(tolerances=['Speed 0.5']), window)
        dialog.message = lambda text: self.messages.append(text)
        dialog._accept()
        self.assertIn('write SIGNAL=VALUE', self.messages.pop())
        self.assertEqual(dialog.result(), 0)
        dialog.tolerances.setPlainText('Speed=0.5')
        dialog._accept()
        self.assertEqual(dialog.result(), 1)
        self.assertTrue(HelpDialog(window).windowTitle())


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestReviewFindings(WindowCase):
    """One test or more for each finding of the review of the screens."""

    def codegen(self, name):
        codegen = codegen_folder(self.root / name)
        documents = self.root / f'{name} documents'
        environment = patch.dict(os.environ, {'ASW_SIL_STUDIO_DOCUMENTS': str(documents)})
        environment.start()
        self.addCleanup(environment.stop)
        return codegen, documents / 'ASW SIL'

    def new_dialog(self, window, codegen):
        return TestNewProject.dialog(self, window, codegen)

    def test_a_folder_that_another_window_makes_is_not_shared(self):
        codegen, base = self.codegen('race')
        original = Path.mkdir

        def mkdir(path, *args, **kwargs):
            # The other window wins the folder between the proposal and the creation.
            if path == base / 'System' and not path.exists():
                os.makedirs(path)
            return original(path, *args, **kwargs)

        window = self.window()
        with patch.object(Path, 'mkdir', mkdir):
            dialog = self.new_dialog(window, codegen)
            wait_until(lambda: dialog.pages.currentIndex() == 1)
        self.assertEqual(dialog.path, base / 'System 2' / 'project.json')
        self.assertEqual(list((base / 'System').iterdir()), [])
        self.assertEqual([path.name for path in (base / 'System 2').iterdir()], ['project.json'])

    def test_stopping_keeps_a_project_that_another_window_wrote(self):
        codegen, _ = self.codegen('foreign')
        window = self.window()
        dialog = self.new_dialog(window, codegen)
        wait_until(lambda: dialog._task == 'create')
        place = dialog.path
        place.write_text('theirs', encoding='utf-8')
        dialog.reject()
        self.assertEqual(place.read_text(encoding='utf-8'), 'theirs')
        self.assertEqual([path.name for path in place.parent.iterdir()], ['project.json'])

        # The same file appears while the engine runs to its end: it is not replaced and not taken for ours.
        dialog = self.new_dialog(window, codegen)
        wait_until(lambda: dialog._task == 'create')
        place = dialog.path
        place.write_text('theirs', encoding='utf-8')
        wait(dialog.finished_step)
        self.assertEqual(place.read_text(encoding='utf-8'), 'theirs')
        self.assertEqual([path.name for path in place.parent.iterdir()], ['project.json'])
        self.assertIsNone(dialog.created)
        self.assertIn('never replaced', dialog.status.text())

    def test_a_project_changed_outside_is_neither_moved_nor_written_over(self):
        codegen, _ = self.codegen('changed')
        window = self.window()
        dialog = self.new_dialog(window, codegen)
        wait_until(lambda: dialog.pages.currentIndex() == 1)
        first, target = dialog.path, self.root / 'changed target' / 'project.json'
        target.parent.mkdir()
        theirs = json.dumps({'root': 'theirs', 'schedule': []})
        first.write_text(theirs, encoding='utf-8')
        dialog.ask_save = lambda *_: str(target)
        dialog.move_button.click()
        self.assertEqual(first.read_text(encoding='utf-8'), theirs)
        self.assertFalse(target.exists())
        self.assertIn('changed outside', self.messages.pop())
        dialog.action.click()
        self.assertEqual(first.read_text(encoding='utf-8'), theirs)
        self.assertIn('changed outside', self.messages.pop())

    def test_export_writes_what_was_asked_for_and_only_complete_files(self):
        from studio.model import Run

        window = TestInspector.shown(self, 'export')
        folder = window.project.parent
        with tempfile.TemporaryDirectory() as other_folder:
            other = Run.load(forty_inputs(other_folder)[0])
        target = folder / 'signals.csv'

        def ask(*_):
            # A run ends while the dialog is open.
            window.show_run(other, {'scenario': window.scenario(), 'settings': window.settings_key()})
            return str(target)

        window.ask_save = ask
        window.export_csv()
        self.assertIn('Torque', target.read_text(encoding='utf-8-sig').splitlines()[0])

        def half(path):
            Path(path).write_text('half', encoding='utf-8')

        def broken_csv(run, columns, path, physical):
            half(path)
            raise OSError('disk full')

        class BrokenPicture:
            def save(self, path, *_):
                half(path)
                return False

        for name, export, broken in (
                ('signals.csv', window.export_csv, patch('studio.mainwindow.export_csv', broken_csv)),
                ('scope.png', window.export_png, patch.object(window.scope, 'grab_image', BrokenPicture))):
            (folder / name).write_text('the earlier file', encoding='utf-8')
            before = sorted(folder.iterdir())
            window.ask_save = lambda *_, name=name: str(folder / name)
            with broken:
                export()
            self.assertEqual((folder / name).read_text(encoding='utf-8'), 'the earlier file')
            self.assertEqual(sorted(folder.iterdir()), before)
            self.assertIn('Cannot write', self.messages.pop())

    def test_a_project_created_again_inherits_nothing(self):
        from studio.session import RunSettings

        project = write_project(self.root / 'again')
        window = self.window()
        window.open_project(project)
        window.run_settings = RunSettings('300', str(project.parent / 'old.json'), ['-DOLD'])
        window.extra_scenarios = [str(project.parent / 'wrong.csv')]
        window.baseline_folder, window.comparing = str(project.parent), True
        window.save_state()
        window.settings.setValue(window._key('log_inputs'), '{"dbc": []}')

        class Created:
            """A New project dialog that has just written the file at the same place again."""

            def __init__(self, *_):
                self.created = project

            def exec(self):
                return 0

        with patch('studio.dialogs.NewProjectDialog', Created):
            window.new_project()
        self.assertEqual(window.run_settings, RunSettings())
        self.assertEqual((window.comparing, window.baseline_folder, window.extra_scenarios), (False, '', []))
        self.assertFalse(window.settings.value(window._key('log_inputs'), ''))

    def test_the_ready_page_names_run_settings(self):
        from studio.session import RunSettings

        project = write_project(self.root / 'named')
        window = self.window()
        window.open_project(project)
        button = window.ready.settings_button
        self.assertFalse(button.isVisible())
        answers = [RunSettings('300', str(project.parent / 'x.json'), ['-DX=1']), RunSettings()]

        class Dialog:
            def __init__(self, *_):
                pass

            def exec(self):
                return 1

            def settings(self):
                return answers.pop(0)

        with patch('studio.dialogs.RunSettingsDialog', Dialog):
            window.act_settings.trigger()
            settle()
            self.assertTrue(button.isVisible())
            self.assertEqual(button.text(), 'warm-up 300 ms, 1 compiler argument, policy x.json')
            self.assertIn('-DX=1', button.toolTip())
            # A click opens the settings; with all at their defaults nothing is shown.
            button.click()
            settle()
        self.assertEqual(answers, [])
        self.assertFalse(button.isVisible())

    def test_an_input_read_before_it_was_written_is_marked(self):
        window = TestInspector.shown(self, 'order')
        inspector, table = window.inspector, window.inspector.list
        self.assertEqual([table.horizontalHeaderItem(column).text() for column in (1, 2)],
                         ['End of tick', 'Tick before'])
        self.assertIn('end of this tick', table.horizontalHeaderItem(1).toolTip())

        def event(instance, name, period=10):
            return {'instance': instance, 'name': name, 'period': period, 'offset': 0}

        def notes(schedule, tick):
            window.run_data.composition['schedule'] = schedule
            window.scope.set_cursor(tick)
            inspector.refresh()
            text = inspector.order_note.text()
            return text and [text]

        read, write = event('sink', 'Apply'), event('ctrl', 'Step')
        # sink reads Torque of ctrl.
        inspector.show_component('sink')
        self.assertEqual(notes([read, write], 3), ['Values of ctrl: read before it was written: used the tick before'])
        self.assertEqual(notes([read, write], 0), ['Values of ctrl: read before it was written: used the initial value'])
        self.assertEqual(notes([write, read], 3), '')
        self.assertEqual(notes([write, read, event('ctrl', 'Late')], 3),
                         ['Values of ctrl: mixed order: the value used depends on the runnable'])
        self.assertEqual(notes([read, event('ctrl', 'Rare', 1000)], 3), '', 'The writer did not run')
        self.assertEqual(notes([write], 3), '', 'The reader did not run')
        # A server function runs when it is called, which the schedule does not show: no value is named then.
        window.run_data.composition['services'][0]['server'] = 'ctrl'
        self.assertEqual(notes([read, write], 2), ['Values of ctrl: order not known: reader or writer also ran as a server'])
        self.assertEqual(notes([read, write], 3), ['Values of ctrl: read before it was written: used the tick before'],
                         'No call in this tick')
        window.run_data.composition['services'][0]['server'] = None
        # An external input is set before the tick.
        inspector.show_component('ctrl')
        self.assertEqual(notes([write, read], 3), '')

    def test_stored_values_of_another_shape_fall_back(self):
        from PySide6.QtCore import QSettings
        from studio.session import RunSettings, project_id

        project = write_project(self.root / 'shape')
        home = self.root / 'shape home'
        home.mkdir()
        stored = QSettings(str(home / 'settings.ini'), QSettings.Format.IniFormat)
        prefix = f'projects/{project_id(project)}'
        for name, value in (('extra_scenarios', '5'), ('cflags', '"-DX"'), ('lanes', '[1, 2]'), ('range', '["a"]'),
                            ('cursor', '"x"'), ('baseline_folders', '7'), ('warmup', 'soon')):
            stored.setValue(f'{prefix}/{name}', value)
        stored.setValue('studio/open_sections', '5')
        stored.setValue('studio/details', ['log', 'log'])
        stored.setValue('recent/projects', '{"a": 1}')
        stored.sync()
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(home)}):
            window = self.window()
            window.open_project(project)
            self.assertEqual(window.run_settings, RunSettings())
            self.assertEqual((window.extra_scenarios, window.baseline_folders), ([], []))
            self.assertEqual(window.view_state, {'lanes': None, 'ranges': [], 'range': None, 'cursor': 0})
            self.assertEqual(window.recent_projects(), [str(project)])
            self.assertEqual(window.inspector.open_sections(), [])

    def test_a_result_that_cannot_be_shown_ends_the_run(self):
        project = write_project(self.root / 'unshown')
        window = self.window()
        window.open_project(project)
        show = window.signals.set_run

        def broken(run):
            if run is not None:
                raise KeyError('broken list')
            show(run)

        with patch.object(window.signals, 'set_run', broken):
            self.assertTrue(window.run())
            wait_until(lambda: not window.engine.running)
            settle()
        self.assert_state(window, 'ERROR')
        self.assertIn('cannot be shown', window.verdict.sentence.full)
        self.assertIn('broken list', window.output.toPlainText())
        self.assertIsNone(window.run_data)
        self.assertTrue(window.act_run.isEnabled())

    def test_windows_keep_each_others_recent_projects(self):
        first, second, third = (write_project(self.root / f'recent {name}') for name in ('a', 'b', 'c'))
        home = self.root / 'recent home'
        with patch.dict(os.environ, {'ASW_SIL_STUDIO_HOME': str(home)}):
            window = self.window()
            # Another Studio, a process of its own, opens two projects while this window shows its start screen.
            code = ('import json, sys; from PySide6.QtCore import QSettings; '
                    's = QSettings(sys.argv[1], QSettings.Format.IniFormat); '
                    "s.setValue('recent/projects', json.dumps([sys.argv[2], sys.argv[3]])); s.sync()")
            subprocess.run([sys.executable, '-c', code, str(home / 'settings.ini'), str(second), str(first)],
                           check=True)
            window.open_project(third)
            self.assertEqual(window.recent_projects(), [str(third), str(second), str(first)])

    def test_back_and_forward_take_the_curve_along(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = TestInspector.shown(self, 'travel')
        window.follow('signal:Speed')
        window.follow('irv:ctrl.State')
        self.assertEqual(window.scope.preview, 'irv:ctrl.State')
        QTest.mouseClick(window.inspector.back, Qt.MouseButton.LeftButton)
        self.assertEqual((window.inspector.target, window.scope.preview), (('column', 'signal:Speed'), 'signal:Speed'))
        QTest.mouseClick(window.inspector.forward, Qt.MouseButton.LeftButton)
        self.assertEqual(window.scope.preview, 'irv:ctrl.State')
        window.connections.travel.emit(-1)
        self.assertEqual(window.scope.preview, 'signal:Speed')

    def test_the_log_opens_only_through_the_bottom_area(self):
        from studio.session import debug_workspace

        window = TestInspector.shown(self, 'debug log')
        workspace = debug_workspace(window.project)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        workspace.write_text('{}', encoding='utf-8')
        with (patch('studio.mainwindow.find_vscode', return_value=Path('Code.exe')),
              patch('studio.mainwindow.open_vscode', lambda *_: None)):
            window.close_details()
            window._debug_prepared(0, False)
            window._debug_prepared(0, True)
            self.assertTrue(window.bottom_dock.isHidden(), 'A closed area stays closed')
            window.open_details('assumptions')
            window._debug_prepared(0, False)
            self.assertIs(window.tabs.currentWidget(), window.output)
            self.assertTrue(window.detail_buttons['log'].isChecked())
            self.assertFalse(window.detail_buttons['assumptions'].isChecked())
            window.close_details()
            window._debug_prepared(1, False)
        self.assertFalse(window.bottom_dock.isHidden(), 'A failure is shown')
        self.assertIs(window.tabs.currentWidget(), window.output)
        self.assertIn('Cannot prepare the debug session', self.messages.pop())

    def test_save_as_baseline_changes_the_comparison_only_once_it_is_there(self):
        project = write_project(self.root / 'later')
        earlier = str(project.parent / 'earlier release')
        window = self.window()
        window.open_project(project)
        window.baseline_folder, window.comparing = earlier, True
        self.assertTrue(window.save_baseline())
        self.assertEqual((window.comparing, window.baseline_folder), (True, earlier))
        window.act_stop.trigger()
        wait(window.run_finished)
        settle()
        self.assertEqual((window.comparing, window.baseline_folder), (True, earlier))
        self.assertTrue(window.save_baseline())
        wait(window.run_finished)
        settle()
        self.assertEqual((window.comparing, window.baseline_folder), (False, str(project.parent / 'baselines')))


class TestRedesignFindings(WindowCase):
    """One test for each finding of the review of the new look."""

    def shown(self, name, change=lambda metadata, entries: None):
        """The hand-made result, after a change of its content."""
        from sil_result import read_result, write_result
        from studio.model import Run
        from tests.test_studio_model import hand_made

        window = self.window()
        window.open_project(write_project(self.root / name))
        with tempfile.TemporaryDirectory() as folder:
            path = hand_made(folder)
            metadata, entries = read_result(path)
            change(metadata, entries)
            path.unlink()
            write_result(path, metadata, entries)
            run = Run.load(path)
        window.show_run(run, {'scenario': window.scenario(), 'settings': window.settings_key()})
        settle()
        return window

    def test_a_lane_is_green_only_where_all_its_signals_were_compared(self):
        window = self.shown('merged')
        scope = window.scope

        def lanes(*keys):
            """One lane with these signals."""
            for lane in list(scope.lane_keys()):
                for key in lane:
                    scope.remove_column(key)
            for key in keys:
                scope.add_column(key)
            for index in range(len(scope.lanes) - 1, 0, -1):
                scope.merge(index, index - 1)
            settle()
            self.assertEqual([sorted(lane) for lane in scope.lane_keys()], [sorted(keys)])

        def green():
            return [len(lane.judged['checked'].pairs) for lane in scope.lanes]

        lanes('signal:Mode')
        self.assertGreater(green()[0], 0)
        self.assertIn('compared', scope.lanes[0].keys)
        # Nobody compared the speed, so nothing may say that the lane is right.
        lanes('signal:Speed', 'signal:Mode')
        self.assertEqual(green(), [0])
        self.assertNotIn('compared', scope.lanes[0].keys)
        # Two compared signals are right together, and a difference of either is red.
        lanes('signal:Torque', 'signal:Mode')
        self.assertGreater(green()[0], 0)
        self.assertEqual(window.run_data.ticks, 8)
        wrong = {tick for start, end in scope.lanes[0].judged['wrong'].pairs / 10 for tick in range(int(start), int(end))}
        self.assertEqual(wrong, {2, 5, 6})

    def test_a_missed_limit_is_shown_beside_a_met_value(self):
        """The value -3 was met, but "at most -4" also holds in that tick: "is -3, expected -3" explains nothing."""
        from sil_result import pack

        def limit(metadata, entries):
            none = float('nan')
            entries['expected/0'] = pack([5, 15, -25, 35, 45, 55, 65, 75], 'sint16')
            entries['mismatch/0'] = pack([2], 'uint32')
            entries['judged/0'] = pack(list(range(8)), 'uint32')
            entries['low/0'], entries['high/0'] = pack([none] * 8, 'float64'), pack([none, none, -4.0] + [none] * 5, 'float64')
            metadata['expected'][0].update(judged='judged/0', low='low/0', high='high/0', checks=[])
            metadata['mismatches'][0].update(count=1, first_tick=2)

        window = self.shown('both', limit)
        window.follow('signal:Torque')
        window.scope.show_view('connections')
        window.scope.set_cursor(2)
        settle()
        self.assertEqual(window.connections.delta.text(), '')
        both = '-3 and at most -4'
        self.assertEqual(wanted(window), both)
        self.assertIn('expected -3  [Nm] and at most -4  [Nm]', window.signals.items['signal:Torque'].toolTip(0))
        self.assertIn(f'expected {both};', window.verdict.sentence.full)
        self.assertIn('expected -3 Nm and at most -4 Nm',
                      re.sub('<[^>]+>', '', window.scope.lanes[window.scope.lane_of('signal:Torque')].legend_text))
        window.inspector.values_section.set_open(True)
        table = window.inspector.values.table
        self.assertIn(both, [table.item(row, column).text() for row in range(table.rowCount())
                             for column in range(table.columnCount()) if table.item(row, column)])

    def test_every_reader_of_a_wrong_signal_has_a_red_link(self):
        from studio.connections import Link

        window = self.shown('readers', lambda metadata, _: metadata['composition']['signals'][1]['readers'].append('sensor'))
        window.follow('signal:Torque')
        window.scope.show_view('connections')
        window.scope.set_cursor(2)
        settle()
        links = [link for column, _, link, _ in window.connections.texts if column.key == 'signal:Torque']
        self.assertEqual(len(links), 2)
        self.assertEqual({link.pen().color().name() for link in links}, {theme_color('bad')})
        self.assertTrue(all(isinstance(link, Link) for link in links))

    def test_a_list_away_from_the_other_one_has_a_title_to_drag(self):
        from PySide6.QtCore import Qt

        window = self.shown('docks')
        docks = window.suite_dock, window.signal_dock
        # One above the other, each has its own title.
        self.assertEqual([dock.titleBarWidget() for dock in docks], [None, None])
        window.tabifyDockWidget(*docks)
        window._title_docks()
        self.assertTrue(all(dock.titleBarWidget() is not None for dock in docks))
        window.signal_dock.setFloating(True)
        settle()
        self.assertEqual([dock.titleBarWidget() for dock in docks], [None, None])
        window.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, window.signal_dock)
        window.signal_dock.setFloating(False)
        settle()
        self.assertFalse(window.signal_dock.isFloating())
        self.assertIsNone(window.signal_dock.titleBarWidget())
        window.tabifyDockWidget(window.suite_dock, window.signal_dock)
        window._title_docks()
        self.assertTrue(all(dock.titleBarWidget() is not None for dock in docks))

    def test_many_differences_are_not_filled(self):
        """Filling them took most of a second for every step of the wheel."""
        import numpy as np
        from PySide6.QtGui import QBrush
        from studio.scope import Between

        random, times = np.random.default_rng(1), np.arange(4000.0)
        area = Between(QBrush())
        area.set_lines(times, random.random(4000), random.random(4000))
        self.assertTrue(area.path.isEmpty())
        area.set_lines(times[:100], random.random(100), random.random(100))
        self.assertGreater(area.path.elementCount(), 100)

    def test_the_key_of_the_connections_needs_a_result(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.window()
        QTest.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        window.open_project(write_project(self.root / 'early'))
        QTest.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)
        settle()
        self.assertEqual(window.scope.shown_view, 'scope')


class TestInputFaults(TestViews):
    """Faults that random mouse and key input has found."""

    # Those of the base class run there.
    test_mouse_and_keys = test_lanes_connections_state_and_export = test_log_picture_elements = None

    def menus(self):
        from PySide6.QtWidgets import QApplication, QMenu

        return [widget for widget in QApplication.topLevelWidgets() if isinstance(widget, QMenu) and widget.isVisible()]

    def test_a_double_click_on_run_does_not_stop_the_run(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project = write_project(self.root / 'double run')
        window = self.window()
        window.open_project(project)
        settle()
        for button in (window.ready.button, window.run_button):
            QTest.mouseDClick(window.windowHandle(), Qt.MouseButton.LeftButton,
                              pos=button.mapTo(window, button.rect().center()))
            self.assertTrue(window.engine.running)
            wait(window.run_finished)
            settle()
            self.assert_state(window, 'PASS')

    def test_a_double_click_on_a_recent_project_only_opens_it(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        project = write_project(self.root / 'double open')
        window = self.window()
        window._set_recent([str(project)])
        settle()
        handle, left = window.windowHandle(), Qt.MouseButton.LeftButton
        window.open_project(project)
        settle()
        # Where Run will stand; the entry is put there for the first click.
        place = window.ready.button.mapTo(window, window.ready.button.rect().center())
        window.project = None
        window._show_idle()
        settle()
        window.start.recent.setGeometry(window.start.recent.parentWidget().mapFrom(window, place).x() - 40,
                                        window.start.recent.parentWidget().mapFrom(window, place).y() - 10, 400, 140)
        QTest.mouseDClick(handle, left, pos=place)
        settle()
        self.assertEqual(window.project, project)
        self.assertFalse(window.engine.running)

    def test_held_keys_and_help(self):
        from PySide6.QtGui import QShortcut
        from PySide6.QtWidgets import QApplication
        from studio.dialogs import HelpDialog

        window = self.window()
        self.assertEqual([action.text() for action in window._tips if action.autoRepeat()], ['Next difference'])
        self.assertEqual({shortcut.key().toString() for shortcut in window.findChildren(QShortcut)
                          if shortcut.autoRepeat()}, {'Left', 'Right', 'Shift+Left', 'Shift+Right',
                                                        'Ctrl+Left', 'Ctrl+Right'})
        for _ in range(3):
            window.act_help.trigger()
        self.assertEqual(sum(isinstance(widget, HelpDialog) and widget.isVisible()
                             for widget in QApplication.topLevelWidgets()), 1)
        window.help_dialog.close()
        window.act_help.trigger()
        self.assertTrue(window.help_dialog.isVisible())
        window.help_dialog.close()

    def test_scope_beside_the_curves(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtTest import QTest

        window, _ = self.shown('beside')
        scope = window.scope
        left, right, nobody = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.MouseButton.NoButton
        scope.set_x_range(150, 350)
        scope.set_cursor(20)
        axis = QPoint(30, self.point(window, 0, 200).y())
        QTest.mouseClick(scope.view.viewport(), left, pos=axis)
        self.assertEqual(scope.cursor, 20)
        # The lane menu, also from the axis; it goes with the lanes that it is about.
        QTest.mouseClick(scope.view.viewport(), right, pos=axis)
        self.assertEqual([menu.actions()[0].text() for menu in self.menus()], ['Move up'])
        scope.add_column('signal:Out_High')
        self.assertEqual(self.menus(), [])
        # The time axis has no menu; that of pyqtgraph offered an export that fails.
        ruler = scope.ruler.viewport()
        QTest.mouseClick(ruler, right, pos=ruler.rect().center())
        settle()
        self.assertEqual(self.menus(), [])

        # The cursor stops at the edge of the view.
        scope.remove_column('signal:Out_High')
        scope.set_x_range(100, 200)
        scope.set_cursor(15)
        start, end = self.point(window, 0, 150), self.point(window, 0, 90)
        self.mouse(window, QEvent.Type.MouseButtonPress, start, left, left)
        for position in ((start + end) / 2, end):
            self.mouse(window, QEvent.Type.MouseMove, position, nobody, left)
        self.mouse(window, QEvent.Type.MouseButtonRelease, end, left, nobody)
        self.assertEqual(scope.cursor, 10)

    def test_lanes_replaced_while_a_button_is_down(self):
        from PySide6.QtCore import QMimeData, QPointF, Qt
        from PySide6.QtGui import QDragEnterEvent
        from studio.scope import LANE_MIME

        window, _ = self.shown('replaced')
        scope = window.scope
        old = scope.lanes[0].box
        scope.set_cursor(7)
        scope.add_column('signal:Out_High')

        class Event:
            def __init__(self, button):
                self.accept, self.button = lambda: None, lambda: button
                self.scenePos = self.buttonDownScenePos = lambda: QPointF(200, 20)

        for button in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            old.mouseClickEvent(Event(button))
        old.mouseDragEvent(Event(Qt.MouseButton.LeftButton))
        self.assertEqual((scope.cursor, self.menus()), (7, []))

        # A lane that is gone by the time of the drop, and one of another window.
        lanes, data = scope.lane_keys(), QMimeData()
        data.setData(LANE_MIME, b'7')
        for target in (None, 0):
            scope.drop(data, target)
        self.assertEqual(scope.lane_keys(), lanes)
        enter = QDragEnterEvent(self.point(window, 0, 200), Qt.DropAction.MoveAction, data,
                                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        scope.view.dragEnterEvent(enter)
        self.assertFalse(enter.isAccepted())

    def test_the_first_click_after_a_lane_was_dragged(self):
        from PySide6.QtCore import QEvent, QPoint, Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication
        import studio.scope

        window, _ = self.shown('lane drag')
        scope, started = window.scope, []
        scope.add_column('signal:Out_High')
        settle()

        class Drag:
            """Windows ends a drag without a release event for the window; the lanes are replaced meanwhile."""

            def __init__(self, _):
                self.setMimeData = started.append

            def exec(self, _):
                scope.drop(started[-1], 0)

        left, nobody = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        start = QPoint(30, self.point(window, 1, 200).y())
        with patch.object(studio.scope, 'QDrag', Drag), \
                patch.object(QApplication, 'mouseButtons', lambda: left):
            self.mouse(window, QEvent.Type.MouseButtonPress, start, left, left)
            for step in (15, 30):
                self.mouse(window, QEvent.Type.MouseMove, start - QPoint(0, step), nobody, left)
            settle()
        self.assertEqual(len(started), 1)
        self.assertEqual(scope.lane_keys(), [['signal:Out_Value', 'signal:Out_High']])
        QTest.mouseClick(scope.view.viewport(), left, pos=self.point(window, 0, 105))
        self.assertEqual(scope.cursor, 10)

    def test_an_empty_check_box_can_be_seen(self):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor

        window, _ = self.shown('boxes')
        tree, item = window.signals.tree, window.signals.items['signal:Out_High']
        self.assertEqual(item.checkState(0), Qt.CheckState.Unchecked)
        picture, row = tree.viewport().grab().toImage(), tree.visualItemRect(item)
        scale = picture.devicePixelRatio()
        darkest = min(QColor(picture.pixel(int((row.left() + x) * scale), int(row.center().y() * scale))).lightness()
                      for x in range(6))
        self.assertLess(darkest, 160)

    def test_keys_in_lists(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QApplication

        projects = [str(write_project(self.root / f'recent {number}')) for number in range(3)]
        window = self.window()
        window._set_recent(projects)
        recent = window.start.recent
        recent.setCurrentRow(1)
        QTest.keyClick(recent, Qt.Key.Key_Delete)
        self.assertEqual((window.recent_projects(), recent.currentRow()), ([projects[0], projects[2]], 1))
        # A held key stops at the first one.
        QApplication.sendEvent(recent, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete,
                                                 Qt.KeyboardModifier.NoModifier, '', True))
        self.assertEqual(recent.count(), 2)
        # The list is filled again whenever the window becomes active.
        window.start.set_recent(window.recent_projects())
        self.assertEqual(recent.currentRow(), 1)

        window.open_project(projects[0])
        self.run_scenario(window, 'wrong.csv')
        window.scope.set_cursor(0)
        window.signal_dock.raise_()
        settle()
        window.signals.tree.setCurrentItem(window.signals.items['signal:Out_Value'])
        QTest.keyClick(window.signals.tree, Qt.Key.Key_Return)
        self.assertEqual(window.scope.cursor, 25)
        window.signal_dock.setFloating(True)
        window.focus_search()
        settle()
        self.assertTrue(window.signals.search.hasFocus())
        window.signal_dock.setFloating(False)

    def test_numbers_and_size_of_dialogs(self):
        from PySide6.QtCore import QLocale
        from PySide6.QtTest import QTest
        from studio.dialogs import LogScenarioDialog, RunSettingsDialog

        project = write_project(self.root / 'numbers')
        window = self.window()
        window.open_project(project)
        self.addCleanup(QLocale.setDefault, QLocale())
        for name, text in (('en_US', '1,000'), ('vi_VN', '1.000'), ('en_US', '+1000')):
            QLocale.setDefault(QLocale(name))
            dialog = RunSettingsDialog(window.run_settings, window)
            dialog.show()
            QTest.keyClicks(dialog.warmup, text)
            self.assertEqual(dialog.settings().warmup_ms, '1000')
            dialog.close()
        dialog = LogScenarioDialog(project, window)
        dialog.show()
        settle()
        first = dialog.width()
        dialog.more_button.click()
        settle()
        self.assertEqual(dialog.width(), first)
        dialog.resize(1000, 700)
        settle()
        QTest.keyClicks(dialog.definitions, 'a')
        settle()
        self.assertEqual((dialog.width(), dialog.height()), (1000, 700))
        dialog.close()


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
