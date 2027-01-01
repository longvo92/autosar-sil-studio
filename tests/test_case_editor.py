"""The test case window: its cell notation, the document with undo, and the way from an edit over a run to a check."""
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from sil_casetable import EXPECT, SET, case_csv, format_cell, load_case, parse_cell, read_case
from sil_codegen import generate_code
from sil_testcase import Names, Quantity, find_problems
from studio.testcase import CaseDocument, with_value
from tests.test_studio_window import HAVE_QT, WindowCase, settle, wait, wait_until


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'mapping'
LIMIT, SPEED = 'PP_Control_SpeedLimit', 'RP_Vehicle_Speed'


class TestNotation(unittest.TestCase):
    def test_a_name_given_twice(self):
        # The engine refuses such a file, and saving it from the table would drop the first value.
        with self.assertRaisesRegex(ValueError, 'A'):
            CaseDocument.read(b'{"steps": [{"time_ms": 0, "set": {"A": 1, "A": 2}}]}')
        self.assertEqual(parse_cell(SET, '{"raw": 1, "raw": 2}'), '{"raw": 1, "raw": 2}')

    def test_what_is_typed_and_what_is_shown(self):
        for text, value, shown in (
                ('80', 80, '80'), (' 5.50 ', 5.5, '5.5'), ('TRUE', True, 'true'), ('Off', 'Off', 'Off'),
                ('80 +/- 0.5', {'equals': 80, 'tolerance': 0.5}, '80 \u00b1 0.5'),
                ('80 \u00b1 0.5, +/- 20 ms', {'equals': 80, 'tolerance': 0.5, 'time_tolerance_ms': 20},
                 '80 \u00b1 0.5, \u00b1 20 ms'),
                ('80 +/- 20 ms', {'equals': 80, 'time_tolerance_ms': 20}, '80, \u00b1 20 ms'),
                ('<=80 until 490', {'max': 80, 'until_ms': 490}, '<= 80, until 490 ms'),
                ('5..80', {'min': 5, 'max': 80}, '5 .. 80'), ('>= -5', {'min': -5}, '>= -5'),
                ('0 within 20ms', {'equals': 0, 'within_ms': 20}, '0, within 20 ms'),
                ('Off, until 90 ms', {'equals': 'Off', 'until_ms': 90}, 'Off, until 90 ms'),
                ('raw 7 +/- 2', {'raw': True, 'equals': 7, 'tolerance': 2}, 'raw 7 \u00b1 2'),
                # Not a notation: a text, which the engine refuses by name.
                ('abc within', 'abc within', 'abc within'), ('80 +/- x', '80 +/- x', '80 +/- x')):
            self.assertEqual(parse_cell(EXPECT, text), value, text)
            self.assertEqual(format_cell(EXPECT, value), shown)
        self.assertEqual(parse_cell(SET, 'raw 7'), {'raw': 7})
        # The texts of the signal go before the notation.
        self.assertEqual(parse_cell(EXPECT, 'true', ['true', 'false']), 'true')
        self.assertEqual(parse_cell(SET, 'raw 5', ['raw 5']), 'raw 5')

    def test_every_value_survives_a_cell(self):
        values = [5, -1.5, 1e30, True, False, '5', 'true', 'raw 5', 'a .. b', 'x, until 5 ms', ' a', '', '>= 3', '\u00e4 "b"',
                  {'raw': 3}, {'equals': 'Off', 'within_ms': 5}, {'min': 1, 'foo': 2}, {'equals': 1, 'raw': False},
                  {'equals': '5', 'until_ms': 9}, {'max': 2, 'raw': True, 'time_tolerance_ms': 10}, {}, [1], None]
        for part in (SET, EXPECT):
            for value in values:
                text = format_cell(part, value)
                if value in ([1], None):
                    continue
                found = parse_cell(part, text)
                self.assertEqual(json.dumps(found, sort_keys=True), json.dumps(value, sort_keys=True), (part, text))

    def test_a_replaced_value_keeps_its_time(self):
        old = {'equals': 5, 'tolerance': 0.5, 'until_ms': 90}
        self.assertEqual(with_value(old, 7), {'equals': 7, 'tolerance': 0.5, 'until_ms': 90})
        self.assertEqual(with_value(old, 'Off'), {'equals': 'Off', 'until_ms': 90})
        # A physical tolerance means nothing beside a raw value.
        self.assertEqual(with_value(old, {'raw': True, 'equals': 7}), {'raw': True, 'equals': 7, 'until_ms': 90})
        self.assertEqual(with_value({'max': 5}, 7), 7)


class TestDocument(unittest.TestCase):
    def test_a_file_survives_and_undo_goes_back_to_it(self):
        data = (EXAMPLE / 'plug.json').read_bytes()
        document = CaseDocument.read(data)
        self.assertEqual(json.loads(document.dumps()), json.loads(data))
        self.assertEqual(CaseDocument.read(document.dumps().encode()).dumps(), document.dumps())
        self.assertEqual((document.held_row(4, SPEED), document.held_row(1, 'unknown')), (2, None))
        first = document.spec()

        self.assertFalse(document.set_cells({(0, SET, SPEED): 50, (1, SET, SPEED): None}))
        self.assertFalse(document.dirty or document.can_undo)
        # 50.0 is another text than 50.
        self.assertTrue(document.set_cells({(0, SET, SPEED): 50.0}))
        self.assertEqual(document.set_time(1, 600), 3)
        self.assertEqual([step.time for step in document.steps], [0, 200, 500, 600, 700])
        for action, message in ((lambda: document.set_time(0, 700), '700 ms already'),
                                (lambda: document.merge([(50, {}, 'x'), (-1, {}, None)]), 'before 0 ms'),
                                (lambda: document.delete_steps(range(5)), 'one step')):
            before = document.spec()
            with self.assertRaisesRegex(ValueError, message):
                action()
            self.assertEqual(document.spec(), before)
        self.assertEqual(document.add_step(0, 10), 1)
        self.assertEqual(document.steps[1].time, 100)
        self.assertEqual(document.add_step(5, 10, copy=True), 6)
        self.assertEqual((document.steps[6].time, document.steps[6].data['comment']), (800, 'and removed again'))
        document.merge([(100, {(SET, SPEED): 1}, None), (105, {(EXPECT, LIMIT): 2}, 'new')])
        self.assertEqual(document.steps[2].data, {'time_ms': 105, 'comment': 'new', 'expect': {LIMIT: 2}})
        document.remove_signal(EXPECT, LIMIT)
        self.assertEqual(document.names(EXPECT), [])
        document.set_head('requirement', '')
        self.assertNotIn('requirement', document.head)
        last = document.spec()
        while document.can_undo:
            document.undo()
        self.assertEqual((document.spec(), document.dirty), (first, False))
        while document.can_redo:
            document.redo()
        self.assertEqual(document.spec(), last)
        full = CaseDocument({'steps': [{'time_ms': 0}, {'time_ms': 10}]})
        with self.assertRaisesRegex(ValueError, 'no tick between'):
            full.add_step(0, 10)

    def test_files_that_a_table_cannot_show(self):
        for text, message in (('{', 'Expecting'), ('{"steps": []}', 'not a test case'), ('{"steps": [5]}', 'no time_ms'),
                              ('{"steps": [{"time_ms": 5}, {"time_ms": 5}]}', 'not after'),
                              ('{"steps": [{"time_ms": 5, "set": 3}]}', 'must be objects')):
            with self.assertRaisesRegex(ValueError, message):
                CaseDocument.read(text.encode())


class TestEngine(unittest.TestCase):
    def test_every_problem_has_its_place(self):
        with tempfile.TemporaryDirectory() as folder:
            project = generate_code(EXAMPLE / 'project.json', Path(folder) / 'out')[0]
        names = Names(project.fields, project.model)
        spec = json.loads((EXAMPLE / 'plug.json').read_text(encoding='utf-8'))
        self.assertEqual(find_problems(spec, names, 10), [])
        del spec['steps'][0]['set']['out.RP_Nv_ReadLimit.Limit']
        spec['steps'][0]['set'][SPEED] = 'fast'
        spec['steps'][1]['expect'][LIMIT] = {'equals': 5, 'time_tolerance_ms': 400}
        spec['steps'][3]['time_ms'] = 505
        spec['duration_ms'] = 20
        found = dict((place, text) for text, place in find_problems(spec, names, 10))
        self.assertIn('"fast" is not one of its texts', found[1, SET, SPEED])
        self.assertIn('505 is not a multiple', found[4, 'time_ms', ''])
        self.assertIn('overlap', found[2, EXPECT, LIMIT])
        self.assertIn('must last', found[None])
        self.assertEqual(find_problems({'steps': []}, names, 10)[0][1], None)

    def test_a_raw_value_is_written_so_that_it_is_read_back(self):
        def quantity(kind, scaling=None, texts=None, unknown=False):
            return Quantity({'type': kind, 'scaling': scaling}, texts or {}, unknown)

        for item, raw, written in ((quantity('uint16', ['0', '1', '10']), 125, 12.5), (quantity('uint8'), 7, 7),
                                   (quantity('uint8', None, {1: 'On', 2: 'x', 3: 'x'}), 1, 'On'),
                                   (quantity('uint8', None, {1: 'On', 2: 'x', 3: 'x'}), 2, 2),
                                   (quantity('uint8', None, None, True), 7, {'raw': 7}),
                                   (quantity('uint8', 'unsupported'), 7, {'raw': 7}),
                                   (quantity('uint32'), 2**32 - 1, 2**32 - 1),
                                   (quantity('float32'), 0.10000000149011612, 0.1), (quantity('boolean'), 1, True)):
            self.assertEqual(json.dumps(item.written(raw)), json.dumps(written))
        thirds = quantity('uint16', ['0', '1', '3'])
        self.assertTrue(all(thirds.single(thirds.written(raw)) == raw for raw in range(0, 65536, 7)))


@unittest.skipUnless(HAVE_QT, 'Optional PySide6, pyqtgraph and numpy are unavailable')
class TestEditor(WindowCase):
    def editor(self, name, file='plug.json'):
        folder = self.root / name
        shutil.copytree(EXAMPLE, folder)
        window = self.window()
        self.assertTrue(window.open_project(folder / 'project.json'))
        if file is None:
            window.new_test_case()
        else:
            window.add_scenario(folder / file)
            window.edit_test_case()
        editor = window.case_editor
        editor.message = lambda text: self.messages.append(text)
        editor.ask_to_save = lambda: 'discard'
        wait(editor.loaded)
        settle()
        return window, editor

    @staticmethod
    def put(editor, row, part, name, text):
        table = editor.table
        return table.setData(table.index(list(table.rows).index(row), table.columns.index((part, name))), text)

    @staticmethod
    def shown(editor, row, part, name, role=None):
        from PySide6.QtCore import Qt

        table = editor.table
        index = table.index(list(table.rows).index(row), table.columns.index((part, name)))
        return table.data(index, Qt.ItemDataRole.DisplayRole if role is None else role)

    def test_edit_run_and_take_over(self):
        from PySide6.QtCore import Qt

        window, editor = self.editor('edit')
        path = editor.path
        self.assertIn('Nothing is wrong', editor.status.text())
        self.assertFalse(editor.save_button.isEnabled())
        # A held value is shown, but it is not in the cell.
        self.assertEqual(self.shown(editor, 1, SET, SPEED), '50')
        self.assertEqual(self.shown(editor, 1, SET, SPEED, Qt.ItemDataRole.EditRole), '')
        self.assertIn('Held since 0 ms', self.shown(editor, 1, SET, SPEED, Qt.ItemDataRole.ToolTipRole))

        self.put(editor, 2, SET, SPEED, 'fast')
        editor.check()
        self.assertIn('"fast" is not one of its texts', self.shown(editor, 2, SET, SPEED, Qt.ItemDataRole.ToolTipRole))
        self.assertTrue(editor.problem_button.isVisible())
        editor.save_and_run()
        self.assertIn('cannot run yet', self.messages.pop())
        self.assertFalse(window.engine.running)
        editor.undo()
        self.assertFalse(editor.document.dirty)
        self.put(editor, 1, EXPECT, LIMIT, '55 +/- 0.5')
        self.put(editor, 1, 'comment', '', 'too high')
        editor.save_and_run()
        self.assertTrue(window.engine.running)
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'FAIL')
        self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['steps'][1],
                         {'time_ms': 100, 'comment': 'too high',
                          'expect': {LIMIT: {'equals': 55, 'tolerance': 0.5}}})
        uid = editor.document.steps[1].uid
        self.assertEqual(list(editor.table.failures), [(uid, EXPECT, LIMIT)])
        self.assertIn(f'at 100 ms {LIMIT} is 50', editor.table.failures[uid, EXPECT, LIMIT])
        editor.next_problem()
        self.assertEqual((editor.view.currentIndex().row(), editor.table.columns[editor.view.currentIndex().column()]),
                         (1, (EXPECT, LIMIT)))

        # Only the selected cell is filled; the tolerance that was written stays.
        editor.select([(1, EXPECT, LIMIT), (0, SET, SPEED)])
        self.assertTrue(editor.take_button.isEnabled())
        editor.take_outputs()
        self.assertEqual(editor.document.value(1, EXPECT, LIMIT), {'equals': 50, 'tolerance': 0.5})
        self.assertEqual((editor.document.value(0, EXPECT, LIMIT), editor.table.failures), (None, {}))
        # After a change of an input the outputs of the last run say nothing about this test case.
        self.put(editor, 0, SET, SPEED, '40')
        editor.select([(1, EXPECT, LIMIT)])
        self.assertFalse(editor.take_button.isEnabled())
        self.assertIn('run it again', editor.take_button.toolTip())
        editor.undo()
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'PASS')

        # A later window of the same file knows the result that is shown.
        self.assertTrue(editor.close())
        window.edit_test_case()
        again = window.case_editor
        self.assertIsNot(again, editor)
        wait(again.loaded)
        again.select([(4, EXPECT, LIMIT)])
        self.assertTrue(again.take_button.isEnabled())

    def test_the_table_and_the_result_are_one_place(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from studio.case_editor import SignalPicker

        window, editor = self.editor('bench')
        self.assertIs(editor.window(), window)
        self.put(editor, 1, EXPECT, LIMIT, '55')
        # F5 means the test case that is edited, from every place of the window.
        QTest.keyClick(window, Qt.Key.Key_F5)
        self.assertTrue(window.engine.running)
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'FAIL')
        # The result comes to the front, and the test case waits behind it.
        self.assertTrue(window.scope.isVisible() and window.signal_dock.isVisible())
        self.assertFalse(editor.isVisible())
        window.screen_buttons['test'].click()
        settle()
        self.assertTrue(editor.isVisible())
        self.assertFalse(window.scope.isVisible() or window.signal_dock.isVisible())
        # A step shows its time in the drawing, a failed cell where it failed and what was there.
        editor.next_problem()
        self.assertEqual((window.scope.band, window.scope.cursor), ((100, 200), 10))
        self.assertIn(f'at 100 ms {LIMIT} is 50', editor.status.text())
        editor.show_cell(4, SET, SPEED)
        self.assertEqual((window.scope.band, window.scope.cursor), ((700, 1000), 70))
        self.assertEqual([tuple(pair) for pair in window.scope.lanes[0].band.pairs], [(700, 1000)])
        with patch.object(SignalPicker, 'exec', lambda _: opened.append(True)):
            opened = []
            QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(opened, [True])

        # What is typed is not what ran. Nothing runs by itself, and taking it back makes the result valid again.
        self.put(editor, 1, EXPECT, LIMIT, '50')
        self.assert_state(window, 'OUTDATED')
        self.assertIn('not saved', window.verdict.sentence.full)
        self.assertIn('not saved', editor.title.full)
        self.assertFalse(window.engine.running)
        editor.undo()
        self.assert_state(window, 'FAIL')

        # Another scenario of the list replaces the test case only if the user lets it.
        self.put(editor, 1, EXPECT, LIMIT, '50')
        path, other = editor.path, editor.path.with_name('drive.json')
        editor.ask_to_save = lambda: 'cancel'
        window.suite.show(str(other))
        self.assertEqual((window.scenario(), window.case_editor), (path, editor))
        window.add_scenario(other)
        self.assertEqual((window.scenario(), window.case_editor), (path, editor))
        editor.ask_to_save = lambda: 'discard'
        window.suite.show(str(other))
        settle()
        self.assertEqual((window.scenario(), window.case_editor, window.scope.band), (other, None, None))
        self.assertTrue(window.signal_dock.isVisible())
        # The docks slide to their size.
        wait_until(lambda: window.signal_dock.width() > 250, 10)

    def test_closing_the_window_while_editing_keeps_the_layout(self):
        window, editor = self.editor('layout')
        window.settings.remove('studio/layout_2')
        window._layout = None
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        # The docks of this first result were never on the screen, so there is no layout to remember.
        self.assertTrue(window.close())
        self.assertIsNone(window.settings.value('studio/layout_2'))
        again = self.window()
        again.open_project(window.project)
        again.run()
        wait(again.run_finished)
        wait_until(lambda: again.signal_dock.width() > 250, 10)
        # A result that comes while a test case is edited does not squeeze the layout that is stored by now.
        self.assertTrue(again.close())
        third = self.window()
        third.open_project(window.project)
        third.edit_test_case()
        # As wide as with a larger font.
        third.case_editor.setMinimumWidth(1000)
        wait(third.case_editor.loaded)
        third.case_editor.save_and_run()
        wait(third.run_finished)
        settle()
        third._close_editor()
        wait_until(lambda: third.signal_dock.width() > 250, 10)

    def test_every_way_to_run_takes_the_test_case_as_it_is_shown(self):
        window, editor = self.editor('ways')
        path, folder = editor.path, editor.path.parent

        def on_disk():
            return json.loads(path.read_text(encoding='utf-8'))['description']

        editor.save_and_run()
        wait(window.run_finished)
        for text, action in (('again', lambda: window.verdict.action_button.click()), ('record', window.save_baseline),
                             ('compare', lambda: window.compare_with(folder / 'baselines'))):
            editor.document.set_head('description', text)
            editor._show_state()
            self.assert_state(window, 'OUTDATED')
            action()
            self.assertTrue(window.engine.running, text)
            self.assertEqual(on_disk(), text)
            wait(window.run_finished)
            settle()
            self.assertNotEqual(window.verdict.state, 'OUTDATED', text)
        # What cannot run is no baseline either, and the file on the disk is not taken in its place.
        self.put(editor, 0, SET, SPEED, 'fast')
        for action in (window.save_baseline, window.run, lambda: window.compare_with(folder / 'baselines')):
            self.assertFalse(action())
            self.assertIn('cannot run yet', self.messages.pop())
        self.assertEqual(on_disk(), 'compare')

    def test_the_cursor_of_the_drawing_goes_to_the_step(self):
        window, editor = self.editor('follow')
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        editor.show_cell(1, SET, SPEED)
        window.activateWindow()
        window.scope.view.setFocus()
        settle()
        window.scope.set_cursor(55)
        index = editor.view.currentIndex()
        self.assertEqual((index.row(), editor.table.columns[index.column()]), (3, (SET, SPEED)))
        self.assertEqual((window.scope.cursor, window.scope.band), (55, (500, 700)))

    def test_leaving_the_folder_of_the_test_case(self):
        window, editor = self.editor('leave')
        folder = window.project.parent / 'cases'
        folder.mkdir()
        test = folder / 'one.json'
        shutil.copy(editor.path, test)
        window._close_editor()
        self.assertTrue(window.suite.open(folder))
        window.suite.show('one.json')
        window.edit_test_case()
        editor = window.case_editor
        editor.ask_to_save = lambda: 'cancel'
        wait(editor.loaded)
        self.put(editor, 0, SET, SPEED, '40')
        window.act_suite_close.trigger()
        self.assertFalse(window.suite.open(window.project.parent))
        self.assertEqual((window.suite.folder, window.scenario(), window.case_editor), (folder, test, editor))
        editor.ask_to_save = lambda: 'discard'
        # A search that nobody can see any more hides nothing.
        window.suite.panel.search.setText('one.json')
        window.act_suite_close.trigger()
        self.assertIsNone(window.case_editor)
        self.assertFalse([item.text(0) for item in window.suite.panel.items.values() if item.isHidden()])

    @unittest.skipUnless(os.name == 'nt', 'A junction of Windows')
    def test_a_file_saved_through_another_name_of_its_folder(self):
        window, editor = self.editor('alias')
        folder = window.project.parent
        link = folder.with_name('alias link')
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(folder)], check=True, capture_output=True)
        editor.ask_save = lambda *_: str(link / 'other.json')
        self.assertTrue(editor.save_as())
        self.assertIs(window.case_editor, editor)
        self.assertEqual((editor.path, window.scenario()), (folder / 'other.json', folder / 'other.json'))

    def test_a_new_test_case(self):
        window, editor = self.editor('new', None)
        self.assertIn('Choose the signals', editor.status.text())
        path = window.project.parent / 'mine.json'
        # A problem in a signal without a column: going there shows it.
        editor.document.set_cells({(0, SET, SPEED): 'fast'})
        editor.check()
        self.assertEqual(editor.table.shown[SET], [])
        editor.next_problem()
        self.assertEqual(editor.table.shown[SET], [SPEED])
        self.put(editor, 0, SET, SPEED, '')
        editor.show_signals(set=['out.RP_IoHwAb_DIO_Get.Level', 'out.RP_Nv_ReadLimit.Limit', SPEED], expect=[LIMIT])
        self.put(editor, 0, SET, 'out.RP_IoHwAb_DIO_Get.Level', 'false')
        self.put(editor, 0, SET, 'out.RP_Nv_ReadLimit.Limit', '80')
        editor.add_step()
        self.assertEqual([step.time for step in editor.document.steps], [0, 100])
        self.put(editor, 1, SET, SPEED, '30')
        editor.check()
        self.assertEqual((editor.table.problems, editor.general), ({}, []))
        self.assertIn('NOT CHECKED', editor.status.text())
        editor.ask_save = lambda *_: str(path.with_suffix(''))
        self.assertTrue(editor.save())
        self.assertEqual((editor.path, window.scenario()), (path, path))
        self.assertTrue(window.act_edit_test.isEnabled())
        self.assertFalse(window.act_edit_log.isEnabled())
        self.assertFalse(editor.save_as())
        self.assertIn('exists already', self.messages.pop())

    def test_signals_are_added_one_after_the_other_in_place(self):
        _, editor = self.editor('adding')
        table, resets, inserted = editor.table, [], []
        table.modelReset.connect(lambda: resets.append(1))
        table.columnsInserted.connect(lambda _, first, last: inserted.append((first, last)))
        editor.view.setCurrentIndex(table.index(2, 0))
        editor.view.setColumnWidth(0, 133)
        before = list(table.columns)
        offers = table.offers()
        self.assertFalse({(part, name) for part, name in offers} & set(before))
        for part, name in (offers[0], next(offer for offer in offers if offer[0] == EXPECT)):
            editor.adder.setFocus()
            editor.adder.refresh()
            editor.adder.setText(name.lower() if part == SET else f'{part} {name}')
            editor.adder.returnPressed.emit()
            settle()
            self.assertIn((part, name), table.columns)
            self.assertEqual(editor.adder.text(), '')
            self.assertNotIn((part, name), table.offers())
        self.assertEqual([column for column in table.columns if column in before], before)
        # A table that is built again loses its place and gets slower with every signal.
        self.assertEqual((resets, len(inserted)), ([], 2))
        self.assertEqual((editor.view.currentIndex().row(), editor.view.columnWidth(0)), (2, 133))
        self.assertFalse(editor.document.dirty)
        editor.adder.setText('no such signal')
        editor.adder.returnPressed.emit()
        self.assertEqual(len(table.columns), len(before) + 2)
        # Several at once, one taken away, and another order.
        editor.show_signals(set=[], expect=[LIMIT])
        self.assertEqual(table.columns, [('time', ''), (EXPECT, LIMIT), ('comment', '')])
        names = [name for part, name in table.offers() if part == SET]
        editor.show_signals(set=names)
        self.assertEqual([name for part, name in table.columns if part == SET], names)
        self.assertEqual((resets, len(inserted)), ([], 3))
        editor.show_signals(set=names[::-1])
        self.assertEqual([name for part, name in table.columns if part == SET], names[::-1])

    def test_the_viewer_reads_and_exports_what_is_edited(self):
        from studio.case_view import NAME, VALUE, CaseView

        window, editor = self.editor('viewer')
        editor.document.set_cells({(0, SET, SPEED): 42})
        self.assertTrue(window.act_view_test.isEnabled() and window.act_export_test.isEnabled())
        window.act_view_test.trigger()
        settle()
        view, = window.findChildren(CaseView)
        view.search.setText('speed')
        view.kind.setCurrentIndex(1)
        self.assertEqual([view.lines.index(0, column).data() for column in (NAME, VALUE)], [SPEED, '42'])
        self.assertEqual({line[2] for line in view.lines.lines}, {SET})
        target = self.root / 'viewer.csv'
        with patch.object(window, 'ask_save', return_value=str(target)):
            view.export_button.click()
        self.assertEqual(read_case(target.read_bytes()), editor.document.spec())
        view.close()
        editor.document.mark_saved()

    def test_a_csv_test_case_is_edited_run_and_written_as_json(self):
        from studio.session import drop_kind, is_test_case

        folder = self.root / 'both forms'
        shutil.copytree(EXAMPLE, folder)
        path = folder / 'plug-table.csv'
        path.write_bytes(case_csv(load_case(EXAMPLE / 'plug.json')))
        self.assertEqual((drop_kind(path), is_test_case(path)), ('scenario', True))
        window = self.window()
        self.assertTrue(window.open_project(folder / 'project.json'))
        window.add_scenario(path)
        self.assertEqual(self.run_scenario(window), 'PASS')
        self.assertTrue(window.act_edit_test.isEnabled())
        window.edit_test_case()
        editor = window.case_editor
        editor.message = lambda text: self.messages.append(text)
        wait(editor.loaded)
        settle()
        self.assertEqual(editor.document.head['requirement'], 'synthetic')
        # Another limit fails, and the failure is shown in the table of the CSV file as well.
        self.put(editor, 4, EXPECT, LIMIT, '70')
        editor.run_button.click()
        wait(window.run_finished)
        settle()
        self.assertEqual((window.verdict.state, len(editor.table.failures), self.messages), ('FAIL', 1, []))
        self.assertEqual(read_case(path.read_bytes()), editor.document.spec())
        self.assertIn(b'Step,Time (ms)', path.read_bytes())
        target = folder / 'again.json'
        with patch.object(window, 'ask_save', return_value=str(target)) as asked:
            window.act_export_test.trigger()
        self.assertTrue(asked.call_args.args[1].endswith('.json'))
        self.assertEqual(json.loads(target.read_text(encoding='utf-8')), editor.document.spec())

    def test_paste_filter_columns_and_tolerance(self):
        from unittest.mock import patch
        from PySide6.QtGui import QGuiApplication
        from studio.case_editor import SignalPicker, ToleranceDialog

        _, editor = self.editor('paste')
        clipboard = QGuiApplication.clipboard()
        editor.view.setCurrentIndex(editor.table.index(0, 0))
        clipboard.setText('100\t60\n300\t70\n')
        editor.paste()
        self.assertEqual([(step.time, step.data.get(SET, {}).get(SPEED)) for step in editor.document.steps],
                         [(0, 50), (100, 60), (200, 95.5), (300, 70), (500, None), (700, None)])
        editor.undo()
        self.assertFalse(editor.document.dirty)
        editor.view.setCurrentIndex(editor.table.index(0, 0))
        clipboard.setText('100\t60\nsoon\t70\n')
        editor.paste()
        self.assertIn('Nothing was pasted', self.messages.pop())
        self.assertFalse(editor.document.dirty)
        editor.select([(0, SET, SPEED), (1, SET, SPEED)])
        editor.copy()
        self.assertEqual(clipboard.text(), '50\n')
        clipboard.setText('7')
        editor.paste()
        self.assertEqual([editor.document.value(row, SET, SPEED) for row in (0, 1)], [7, 7])
        editor.select([(1, SET, SPEED)])
        editor.clear_cells()
        self.assertIsNone(editor.document.value(1, SET, SPEED))

        editor.select([(0, SET, SPEED)])
        editor.filter_box.setChecked(True)
        self.assertEqual(list(editor.table.rows), [0, 2])
        self.assertEqual(self.shown(editor, 2, SET, SPEED), '95.5')
        editor.add_step()
        self.assertEqual(len(editor.table.rows), 3, 'the new step is hidden by the filter')
        editor.undo()
        editor.filter_box.setChecked(False)
        self.assertEqual(len(editor.table.rows), 5)

        # Units come from the project; without any there is no column for them. Arguments of services have units too.
        self.assertTrue(SignalPicker(editor.table, editor).tree.isColumnHidden(3))
        services = editor.table.names.model['description']['services']
        service, argument = next((service, argument) for service in services for client in service['clients']
                                 for argument in client['arguments'] if argument['name'] == 'Limit')
        with patch.dict(argument, unit='km/h'):
            editor.table.set_catalog(editor.table.names, editor.table.tick)
        picker = SignalPicker(editor.table, editor)
        self.assertFalse(picker.tree.isColumnHidden(3))
        self.assertEqual(picker.items[f'out.{service["name"]}.Limit'].text(3), 'km/h')
        editor.table.set_catalog(editor.table.names, editor.table.tick)

        picker = SignalPicker(editor.table, editor)
        picker.search.setText('speed limit')
        self.assertEqual([name for name, item in picker.items.items() if not item.isHidden()], [LIMIT])
        self.assertEqual(picker.chosen(SET, editor.table.shown[SET]), editor.table.shown[SET])
        editor.hide_signal(EXPECT, LIMIT)
        self.assertIn('1 used signal has no column', editor.status.text())
        self.assertIn(LIMIT, editor.document.names(EXPECT))
        editor.show_signals(expect=[LIMIT])

        with patch.object(ToleranceDialog, 'exec', lambda dialog: (dialog.value.setText('0.5'),
                                                                    dialog.time.setText('10'))):
            editor.edit_tolerance(LIMIT)
        self.assertEqual(editor.document.head['tolerances'], {LIMIT: {'value': 0.5, 'time_ms': 10}})
        column = editor.table.columns.index((EXPECT, LIMIT))
        from PySide6.QtCore import Qt
        self.assertIn('\u00b1 0.5, \u00b1 10 ms', editor.table.headerData(column, Qt.Orientation.Horizontal))

    def test_a_draft_is_approved(self):
        window, editor = self.editor('draft')
        self.assertFalse(editor.draft.isChecked())
        editor.draft.click()
        self.assertTrue(editor.save())
        self.assertIs(json.loads(editor.path.read_text(encoding='utf-8'))['draft'], True)
        editor.check()
        self.assertEqual(editor.general, [])
        editor.draft.click()
        self.assertTrue(editor.save())
        self.assertNotIn('draft', json.loads(editor.path.read_text(encoding='utf-8')))
        editor.undo()
        self.assertTrue(editor.draft.isChecked())

    def test_nothing_is_lost(self):
        window, editor = self.editor('keep')
        path, answers = editor.path, ['cancel', 'save']
        editor.ask_to_save = lambda: answers.pop(0)
        self.put(editor, 0, SET, SPEED, '40')
        other = path.read_text(encoding='utf-8').replace('synthetic', 'changed elsewhere')
        path.write_text(other, encoding='utf-8')
        self.assertFalse(editor.save())
        self.assertIn('changed outside this window', self.messages.pop())
        self.assertEqual(path.read_text(encoding='utf-8'), other)
        # The project does not change under an unsaved test case.
        self.assertFalse(window.open_project(window.project))
        self.assertTrue(editor.isVisible())
        # Saving fails for the reason above, so the window stays as well.
        self.assertFalse(window.open_project(window.project))
        self.assertIn('changed outside this window', self.messages.pop())
        editor.ask_to_save = lambda: 'discard'
        self.assertTrue(window.open_project(window.project))
        self.assertIsNone(window.case_editor)

        (path.parent / 'odd.json').write_text('{"steps": [{"time_ms": "0"}]}', encoding='utf-8')
        window.add_scenario(path.parent / 'odd.json')
        window.edit_test_case()
        self.assertIn('cannot be edited as a table', self.messages.pop())
        self.assertIsNone(window.case_editor)

    def test_typing_a_time_moves_the_step(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from PySide6.QtWidgets import QComboBox, QLineEdit

        _, editor = self.editor('type')
        view, table = editor.view, editor.table
        index = table.index(1, 0)
        view.setCurrentIndex(index)
        view.edit(index)
        box = view.findChild(QLineEdit)
        box.setText('600')
        QTest.keyClick(box, Qt.Key.Key_Return)
        settle()
        self.assertEqual([step.time for step in editor.document.steps], [0, 200, 500, 600, 700])
        self.assertEqual(view.currentIndex().row(), 3)
        self.assertFalse(table.setData(table.index(0, 0), '700'))
        self.assertIn('700 ms already', self.messages.pop())
        # A boolean offers its values, and Escape does not close the window.
        index = table.index(0, table.columns.index((SET, 'RP_Vehicle_Enable')))
        view.edit(index)
        box = view.viewport().findChild(QComboBox)
        self.assertEqual([box.itemText(row) for row in range(box.count())], ['false', 'true'])
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.assertTrue(editor.isVisible())

    def type_into(self, editor, row, part, name, text):
        """Open the editor of a cell and type, as a person does, without ending it."""
        from PySide6.QtTest import QTest

        index = editor.table.index(row, editor.table.columns.index((part, name)))
        editor.view.setFocus()
        editor.view.setCurrentIndex(index)
        editor.view.edit(index)
        box = editor.focusWidget()
        QTest.keyClicks(box, text)
        return box

    def test_what_is_being_typed_is_never_lost(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        _, editor = self.editor('typing')
        document = editor.document
        # The check of the last change repaints the table while the next value is half typed.
        self.put(editor, 0, SET, SPEED, '40')
        box = self.type_into(editor, 2, SET, SPEED, '')
        box.selectAll()
        QTest.keyClicks(box, '8')
        editor.check()
        QTest.keyClicks(box, '1')
        QTest.keyClick(box, Qt.Key.Key_Return)
        settle()
        self.assertEqual(document.value(2, SET, SPEED), 81)

        # A key that changes the table takes over the open cell first.
        for key, modifier in ((Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier),
                              (Qt.Key.Key_Insert, Qt.KeyboardModifier.NoModifier)):
            steps = len(document.steps)
            box = self.type_into(editor, 1, SET, SPEED, '')
            box.setText('61')
            QTest.keyClick(box, key, modifier)
            settle()
            self.assertEqual((document.value(1, SET, SPEED), len(document.steps)), (61, steps + 1))
            editor.undo()
            editor.undo()
            settle()
            self.assertIsNone(document.value(1, SET, SPEED))

        # Ins in a field above the table has nothing to do with steps.
        editor.description.setFocus()
        QTest.keyClick(editor.description, Qt.Key.Key_Insert)
        self.assertEqual(len(document.steps), 5)

    def test_save_with_a_cell_still_open(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        _, editor = self.editor('open_cell')
        self.assertFalse(editor.save_button.isEnabled())
        box = self.type_into(editor, 1, SET, SPEED, '')
        box.setText('62')
        QTest.keyClick(box, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        settle()
        self.assertFalse(editor.document.dirty)
        self.assertEqual(json.loads(editor.path.read_text(encoding='utf-8'))['steps'][1]['set'], {SPEED: 62})

    def test_tab_goes_on_from_the_time_to_the_next_cell(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        _, editor = self.editor('tab')
        name = editor.table.columns[1][1]
        for text, row in (('150', 1), ('600', 3)):
            uid = editor.document.steps[1].uid
            box = self.type_into(editor, 1, 'time', '', '')
            box.setText(text)
            QTest.keyClick(box, Qt.Key.Key_Tab)
            settle()
            current = editor.view.currentIndex()
            self.assertEqual((current.row(), current.column()), (row, 1))
            box = editor.focusWidget()
            box.setText('60')
            QTest.keyClick(box, Qt.Key.Key_Return)
            settle()
            step = editor.document.steps[row]
            self.assertEqual((step.uid, step.time, step.data['set'][name]), (uid, int(text), 60))

    def test_take_over_only_from_a_run_of_this_test_case(self):
        window, editor = self.editor('match')
        path = editor.path

        def ready():
            editor.select([(1, EXPECT, LIMIT)])
            return editor.take_button.isEnabled()

        editor.save_and_run()
        wait(window.run_finished)
        settle()
        self.assertTrue(ready())
        # Saved with other inputs while a run is active: when it ends, its outputs belong to the inputs before.
        self.put(editor, 0, SET, SPEED, '40')
        self.assertTrue(editor.save())
        editor.show_result(window.run_data)
        self.assertFalse(ready())
        editor.save_and_run()
        wait(window.run_finished)
        settle()
        self.assertTrue(ready())

        # The code changed since the run.
        source = next(path.parent.rglob('control.c'))
        code = source.read_bytes()
        source.write_bytes(code + b'/* new */\n')
        editor.take_outputs()
        self.assertIn('control.c changed since the run', self.messages.pop())
        self.assertEqual(editor.document.value(1, EXPECT, LIMIT), 50)
        self.assertFalse(ready())
        source.write_bytes(code)

        # The file changed outside: neither run here nor taken as what this window shows.
        path.write_text(path.read_text(encoding='utf-8').replace(f'"{SPEED}": 40', f'"{SPEED}": 30'), encoding='utf-8')
        editor.save_and_run()
        self.assertIn('changed outside this window', self.messages.pop())
        self.assertFalse(window.engine.running)
        self.assertFalse(window.run())
        self.assertIn('changed outside this window', self.messages.pop())
        with patch.object(window, 'save_edited', lambda: True):
            window.run()
        wait(window.run_finished)
        settle()
        self.assertFalse(ready())

    def test_take_over_where_the_check_is_judged(self):
        window, editor = self.editor('due')
        # The plug is detected at 500 ms, so what the check at 490 ms waits for is there later.
        editor.document.set_time(3, 490)
        editor.document.set_cells({(3, SET, 'out.RP_IoHwAb_DIO_Get.Level'): None})
        document = editor.document
        document.merge([(500, {(SET, 'out.RP_IoHwAb_DIO_Get.Level'): True}, None)])
        document.set_cells({(2, EXPECT, LIMIT): None})
        editor._changed()
        row = next(row for row, step in enumerate(document.steps) if step.time == 490)
        for text, wanted in (('1, within 20 ms', {'equals': 0, 'within_ms': 20}),
                             ('1, +/- 20 ms', {'equals': 0, 'time_tolerance_ms': 20}), ('1', 80)):
            self.put(editor, row, EXPECT, LIMIT, text)
            editor.save_and_run()
            wait(window.run_finished)
            settle()
            self.assert_state(window, 'FAIL')
            editor.select([(row, EXPECT, LIMIT)])
            editor.take_outputs()
            self.assertEqual(document.value(row, EXPECT, LIMIT), wanted)
            editor.save_and_run()
            wait(window.run_finished)
            settle()
            self.assert_state(window, 'PASS')
        # A tolerance of the whole file counts as well.
        document.set_head('time_tolerance_ms', 20)
        self.assertEqual(editor._due(row, LIMIT), 51)

    def test_a_long_test_case_stays_fluent(self):
        """300 signals over 4300 steps, as a converted log of 43 seconds has them."""
        from PySide6.QtWidgets import QApplication
        from studio.case_editor import CaseEditor

        folder = self.root / 'long'
        folder.mkdir()
        names = [f'In_{number:03d}' for number in range(300)]
        (folder / 'c.c').write_text('#include "Rte.h"\nvoid Step(void) {}\n', encoding='utf-8')
        (folder / 'project.json').write_text(json.dumps({
            'components': {'c': {'sources': ['c.c'], 'cs': {}, 'sr': {
                f'In.{name}': {'direction': 'read', 'api': f'Rte_Read_In_{name}', 'type': 'uint16'} for name in names}}},
            'signals': {name: {'readers': [f'c.In.{name}'], 'scaling': {'numerator': ['0', '1'], 'denominator': '10'}}
                        for name in names}, 'services': {},
            'schedule': [{'instance': 'c', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}]}),
            encoding='utf-8')
        source = random.Random(1)
        steps = [{'time_ms': 10 * tick, 'set': {name: source.randrange(1000) / 10 for name in
                                                (names if not tick else names[:45])}} for tick in range(4300)]
        (folder / 'long.json').write_text(json.dumps({'steps': steps}), encoding='utf-8')

        def seconds(action):
            start = time.perf_counter()
            action()
            QApplication.processEvents()
            return time.perf_counter() - start

        made = []
        opened = seconds(lambda: (made.append(CaseEditor(folder / 'project.json', folder / 'long.json')), made[0].show()))
        editor, = made
        self.addCleanup(editor.deleteLater)
        editor.ask_to_save = lambda: 'discard'
        self.addCleanup(editor.close)
        wait(editor.loaded)
        self.assertEqual(editor.table.problems, {})
        self.assertIn('240 used signals have no column', editor.status.text())
        scrolled = seconds(lambda: [(editor.view.verticalScrollBar().setValue(row), QApplication.processEvents())
                                    for row in range(0, 4000, 400)]) / 10
        edited = seconds(lambda: self.put(editor, 2000, SET, 'In_001', '5'))
        added = seconds(lambda: (editor.view.setCurrentIndex(editor.table.index(4299, 1)), editor.add_step()))
        checked = seconds(editor.check)
        timings = {'open': opened, 'scroll': scrolled, 'edit': edited, 'add': added, 'check': checked}
        if os.environ.get('SIL_PRINT_TIMINGS'):
            print({name: round(value * 1000) for name, value in timings.items()}, 'ms')
        # Far above what a PC needs, far below what one widget or one scan of the file per cell would take.
        for name, limit in (('open', 5), ('scroll', 0.5), ('edit', 0.5), ('add', 1), ('check', 8)):
            self.assertLess(timings[name], limit, timings)
