"""The parts that help to repeat an analysis: recorded results, sessions, the two screens, the difference strip,
layout presets, problems and vector pictures."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from studio import recorded
# The module, not its classes: a class in this namespace would run its tests a second time.
import test_studio_window as base
from test_studio_window import HAVE_QT, scenario, settle, wait, write_project


SETTINGS = ('', '', ('-O2',), (), '')


class TestRecorded(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.result = self.root / 'result.silrun'
        self.result.write_bytes(b'first result')

    def add(self, history):
        return history.add(self.result, self.root / 'wrong.csv', 'FAIL', SETTINGS, None)

    def test_a_recorded_result_is_a_checked_copy(self):
        history = recorded.History(self.root / 'history')
        self.assertEqual(history.entries(), [])
        entry = self.add(history)
        self.result.write_bytes(b'the next run')
        self.assertEqual(history.entries(), [entry])
        self.assertEqual(history.path(entry).read_bytes(), b'first result')
        self.assertEqual(recorded.settings_value(entry['settings']), SETTINGS)
        history.path(entry).write_bytes(b'edited by hand')
        with self.assertRaisesRegex(ValueError, 'changed after it was recorded'):
            history.path(entry)

    def test_only_the_newest_results_are_kept(self):
        history = recorded.History(self.root / 'history')
        with patch.object(recorded, 'KEPT', 2):
            entries = [self.add(history) for _ in range(3)]
        self.assertEqual(history.entries(), [entries[2], entries[1]])
        self.assertFalse((history.folder / entries[0]['file']).exists())
        with patch.object(recorded, 'KEPT_BYTES', 1):
            newest = self.add(history)
        self.assertEqual(history.entries(), [newest])

    def test_a_list_that_cannot_be_read_is_reported_and_never_written_over(self):
        history = recorded.History(self.root / 'history')
        self.add(history)
        index = history.folder / recorded.INDEX
        for damaged in (b'{', b'{"file": 1}', b'\xff\xfe\x00'):
            index.write_bytes(damaged)
            for use in (history.read, history.entries, lambda: self.add(history)):
                with self.assertRaisesRegex(ValueError, 'left as it is'):
                    use()
            self.assertEqual(index.read_bytes(), damaged)
        # There, but not a file that can be opened at all.
        index.unlink()
        index.mkdir()
        with self.assertRaisesRegex(ValueError, 'left as it is'):
            history.read()
        # No copy was made beside a list that cannot be read.
        self.assertEqual(len(list(history.folder.glob('record-*'))), 1)

    def test_entries_that_cannot_be_used_are_reported_and_stay(self):
        history = recorded.History(self.root / 'history')
        entry = self.add(history)
        index = history.folder / recorded.INDEX
        outside, short = {**entry, 'file': '../result.silrun'}, {**entry, 'settings': ['']}
        missing = {**entry, 'file': 'record-gone.silrun'}
        index.write_text(json.dumps([outside, short, 'text', missing, entry]), encoding='utf-8')
        usable, problems = history.read()
        self.assertEqual((usable, len(problems)), ([entry], 4))
        self.assertIn('is damaged', problems[0])
        self.assertIn('is gone', problems[3])
        newest = self.add(history)
        self.assertEqual(json.loads(index.read_text(encoding='utf-8')),
                         [newest, entry, outside, short, 'text', missing])

    def test_a_result_that_changed_after_it_was_read_is_not_recorded(self):
        history = recorded.History(self.root / 'history')
        with self.assertRaisesRegex(ValueError, 'changed after it was read'):
            history.add(self.result, self.root / 'wrong.csv', 'FAIL', SETTINGS, None, sha='0' * 64)
        self.assertEqual((history.entries(), list(history.folder.glob('record-*'))), ([], []))

    def test_a_save_that_fails_keeps_the_earlier_session(self):
        folder, project = self.root / 'session', self.root / 'project.json'
        sha = recorded.digest(self.result)
        first = recorded.save_session(folder, project, {'cursor': 7}, self.result, sha)
        self.result.write_bytes(b'changed after it was read')
        with self.assertRaisesRegex(ValueError, 'changed after it was read'):
            recorded.save_session(folder, project, {'cursor': 8}, self.result, sha)
        with self.assertRaisesRegex(ValueError, 'cannot be verified'):
            recorded.save_session(folder, project, {'cursor': 8}, self.result)
        sha = recorded.digest(self.result)
        with patch.object(recorded, 'write_json', side_effect=OSError('disk full')), self.assertRaises(OSError):
            recorded.save_session(folder, project, {'cursor': 8}, self.result, sha)
        _, state, result, _ = recorded.load_session(folder, project)
        self.assertEqual((state, result, result.read_bytes()), ({'cursor': 7}, first, b'first result'))
        self.assertEqual(list(folder.glob('session-*')), [first])
        # A save that works leaves its own copy only.
        second = recorded.save_session(folder, project, {'cursor': 8}, self.result, sha)
        self.assertEqual(list(folder.glob('session-*')), [second])

    def test_a_session_is_restored_only_for_its_project_and_unchanged_result(self):
        folder, project = self.root / 'session', self.root / 'project.json'
        with self.assertRaisesRegex(ValueError, 'no session was saved'):
            recorded.load_session(folder, project)
        sha = recorded.digest(self.result)
        copy = recorded.save_session(folder, project, {'cursor': 7}, self.result, sha)
        _, state, result, stored = recorded.load_session(folder, project)
        self.assertEqual((state, result, stored, result.read_bytes()), ({'cursor': 7}, copy, sha, b'first result'))
        with self.assertRaisesRegex(ValueError, 'another project'):
            recorded.load_session(folder, self.root / 'other.json')
        result.write_bytes(b'edited by hand')
        with self.assertRaisesRegex(ValueError, 'changed after it was saved'):
            recorded.load_session(folder, project)
        result.unlink()
        with self.assertRaisesRegex(ValueError, 'gone'):
            recorded.load_session(folder, project)


@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestWorkspace(base.WindowCase):
    def failed(self, name):
        """A window with a result that differs at 250, 270 and 290 ms."""
        window = self.window()
        project = write_project(self.root / name)
        scenario(project.parent / 'wrong.csv', expected=1, wrong={25: 999, 27: 999, 29: 999})
        window.open_project(project)
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')
        return window

    def test_the_strip_walks_the_differing_samples_and_says_where_they_are(self):
        window = self.failed('strip')
        strip = window.strip
        self.assertTrue(strip.isVisible())
        self.assertEqual((strip.word.text(), strip.count.text(), window.scope.cursor), ('MISMATCH', '1 / 3', 25))
        for part in ('Actual 2.6', 'Expected 99.9', '\u0394 -97.3'):
            self.assertIn(part, strip.values.full)
        visited = []
        for _ in range(3):
            strip.later.click()
            visited.append((window.scope.cursor, strip.count.text()))
        self.assertEqual(visited, [(27, '2 / 3'), (29, '3 / 3'), (25, '1 / 3')])
        strip.previous.click()
        self.assertEqual(window.scope.cursor, 29)
        # Away from them, the place of the difference and that of the cursor are told apart.
        window.scope.set_cursor(5)
        self.assertEqual(strip.count.text(), '\u2014 / 3')
        self.assertEqual(strip.location.full, 'starts in ctrl, differs 250\u2013290 ms, 3 spans; cursor at 50 ms')
        self.assertIn('\u0394 \u2014', strip.values.full)
        strip.later.click()
        self.assertEqual(window.scope.cursor, 25)

    def test_a_result_without_differences_or_comparison_has_no_strip(self):
        window = self.window()
        window.open_project(write_project(self.root / 'quiet'))
        for name, state in (('good.csv', 'PASS'), ('open.csv', 'NOT CHECKED')):
            self.run_scenario(window, name)
            self.assert_state(window, state)
            self.assertFalse(window.strip.isVisible(), name)
        window.select('signal:Out_Value')
        self.assertIn('Not compared', window.inspector.delta.text())

    def test_the_menu_of_a_signal_reaches_the_views(self):
        from PySide6.QtWidgets import QApplication, QMenu

        window = self.failed('menu')

        def action(key, text):
            menu = window.signal_menu(key)
            self.addCleanup(menu.deleteLater)
            return next(item for item in menu.actions() if item.text() == text)

        menu = window.signal_menu('signal:Out_Value')
        self.addCleanup(menu.deleteLater)
        self.assertEqual([item.text() for item in menu.actions() if not item.isSeparator()],
                         ['Remove from Scope', 'Show in System', 'Trace source', 'Show consumers',
                          'Copy name', 'Copy value', 'Copy path'])
        action('signal:Out_Value', 'Copy value').trigger()
        self.assertEqual(QApplication.clipboard().text(), '2.6')
        action('signal:Out_Value', 'Copy path').trigger()
        self.assertEqual(QApplication.clipboard().text(), 'ctrl.Out_Value')
        action('signal:Out_Value', 'Trace source').trigger()
        self.assertEqual(window.scope.shown_view, 'trace')
        action('signal:In_Value', 'Trace source').trigger()
        self.assertEqual((window.scope.shown_view, window.inspector.column.key), ('connections', 'signal:In_Value'))
        consumers = next(item for item in menu.findChildren(QMenu) if item.title() == 'Show consumers')
        consumers.actions()[0].trigger()
        self.assertEqual(window.inspector.target, ('component', 'sink'))
        action('signal:Out_Value', 'Remove from Scope').trigger()
        self.assertIsNone(window.scope.lane_of('signal:Out_Value'))

    def lines(self, window):
        model = window.scope.changes.model
        return [tuple(model.index(row, section).data() for section in range(model.columnCount()))
                for row in range(model.rowCount())]

    def test_a_line_of_the_changes_is_followed_and_filtered(self):
        window = self.failed('lines')
        changes = window.scope.changes
        window.scope.set_cursor(25)
        row = [line[0] for line in self.lines(window)].index('Out_Twice')
        changes.table.selectRow(row)
        self.assertEqual(window.inspector.column.key, 'signal:Out_Twice')
        self.assertIs(changes.debug_button.defaultAction(), window.act_debug)
        changes.search.setText('twice')
        self.assertEqual([line[0] for line in self.lines(window)], ['Out_Twice'])

    def test_values_inside_a_component_are_left_to_the_debugger(self):
        window = self.failed('inside')
        changes, run = window.scope.changes, window.scope.run_data
        window.scope.set_cursor(7)
        whole, inside = len(changes.changed), sum(column.kind == 'irv' for column in changes.changed)
        self.assertGreater(inside, 0)
        twice = next(column for column in changes.changed if column.name == 'Out_Twice')
        with patch.object(twice, 'kind', 'irv'):
            changes.show_tick(run, 7, True, None)
            self.assertNotIn(twice, changes.model.columns)
            self.assertIn(f'{whole - inside - 1} changed (+{inside + 1} internal)', changes.title.text())
            # A wrong one is never hidden.
            with patch.object(changes.model, 'tone', lambda *_: 'bad'):
                changes._fill()
                self.assertIn(twice, changes.model.columns)
            changes.internal.setChecked(True)
            self.assertEqual(len(self.lines(window)), whole)

    def test_the_result_and_the_test_case_are_two_screens(self):
        window = self.failed('screens')
        buttons = window.screen_buttons
        self.assertEqual((buttons['result'].isChecked(), 'Write a test case' in buttons['test'].toolTip()), (True, True))
        folder = window.project.parent / 'tests'
        folder.mkdir()
        case = folder / 'case.json'
        case.write_text(json.dumps({'steps': [
            {'time_ms': 0, 'set': {'In_Value': 0}}, {'time_ms': 100, 'set': {'In_Value': 1}},
            {'time_ms': 200, 'expect': {'Out_Value': 999}}, {'time_ms': 400}]}), encoding='utf-8')
        self.assertTrue(window.suite.open(folder))
        window.suite.show('case.json')
        self.assertIn('Edit the steps', buttons['test'].toolTip())
        buttons['test'].click()
        editor = window.case_editor
        wait(editor.loaded)
        self.assertTrue(editor.isVisible() and buttons['test'].isChecked())
        self.assertFalse(window.center.isVisible() or window.signal_dock.isVisible())
        # A run is looked at on the other screen; the test case waits as it is, and opens at the step of the cursor.
        window.act_run.trigger()
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'FAIL')
        self.assertTrue(window.scope.isVisible() and window.signal_dock.isVisible() and buttons['result'].isChecked())
        self.assertFalse(editor.isVisible())
        self.assertEqual(window.scope.cursor, 20)
        buttons['test'].click()
        settle()
        self.assertIs(window.case_editor, editor)
        self.assertTrue(editor.isVisible())
        self.assertEqual(editor.view.currentIndex().row(), 2)
        # Looking at the result loses nothing that is not saved yet.
        editor.document.set_comment(1, 'not saved')
        self.assertTrue(editor.document.dirty)
        buttons['result'].click()
        settle()
        self.assertTrue(window.scope.isVisible())
        self.assertTrue(window.case_editor is editor and editor.document.dirty)
        editor.document.mark_saved()

    def test_run_and_next_difference_mean_the_result_that_is_looked_at(self):
        window = self.failed('behind')
        window.screen_buttons['test'].click()
        wait(window.case_editor.loaded)
        self.assertTrue(window.editing)
        # The verdict stays in sight beside the test case, and its buttons lead to the result.
        window.act_next.trigger()
        self.assertTrue(window.scope.isVisible() and not window.editing)
        window.show_editor()
        window.strip.later.click()
        self.assertTrue(window.scope.isVisible() and not window.editing)
        # A test case that is open behind the result of another scenario is not what runs.
        window.act_run.trigger()
        self.assertTrue(window.engine.running, self.messages)
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'FAIL')
        self.assertIsNone(window.case_editor)

        # One with changes is closed only if the user lets it.
        window.new_test_case()
        editor = window.case_editor
        wait(editor.loaded)
        editor.document.set_comment(0, 'not saved')
        editor.ask_to_save = lambda: 'cancel'
        window.show_result_screen()
        window.act_run.trigger()
        self.assertFalse(window.engine.running)
        self.assertIs(window.case_editor, editor)
        editor.document.mark_saved()

    def test_the_start_of_a_difference_is_looked_up_for_every_result(self):
        window = self.failed('origin')
        run = window.scope.run_data
        column = run.by_key['signal:Out_Value']
        self.assertEqual(window._origin(run, column), 'starts in ctrl')
        self.assertIs(window._origin_of[0], run.entries)
        with patch('studio.workspace.Trace') as looked:
            looked.return_value.origins = []
            self.assertEqual(window._origin(run, column), 'starts in ctrl')
            looked.assert_not_called()
            other = type('Result', (), {'entries': dict(run.entries)})()
            self.assertIsNone(window._origin(other, column))

    def test_a_session_of_an_earlier_version_opens_in_a_view_that_there_is(self):
        from studio.workspace import check_session

        window = self.failed('earlier')
        for view in ('overview', 'execution'):
            state = {**window._session_state(), 'view': view, 'watch': ['signal:Out_Value'], 'watch_collapsed': True}
            check_session(state)
            window._apply_session(state, None, None, None, window.saveState())
        self.assertIn(window.scope.shown_view, ('scope', 'connections'))

    def test_changes_list_only_what_differs_from_the_tick_before(self):
        window = self.failed('changes')
        changes = window.scope.changes
        window.scope.set_cursor(7)
        lines = self.lines(window)
        # The cause stands above what follows from it; Out_High stays the same and is not listed.
        self.assertEqual([line[0] for line in lines if not line[0].startswith('Count')],
                         ['In_Value', 'Out_Value', 'Out_Twice'])
        self.assertEqual(lines[0], ('In_Value', 'external input', '0.6', '0.7'))
        self.assertEqual(next(line for line in lines if line[0] == 'Out_Value'), ('Out_Value', 'ctrl', '0.7', '0.8'))
        self.assertIn('60 \u2192 70 ms', changes.title.text())
        self.assertEqual(changes.ran.full, 'Ran: ctrl.Step, sink.Run')
        for tick in range(window.run_data.ticks):
            self.assertEqual({column.key for column in window.run_data.changed(tick)},
                             {column.key for column in window.run_data.columns
                              if tick in window.run_data.change_ticks(column)})

        window.scope.set_physical(False)
        self.assertEqual(self.lines(window)[0][2:], ('6', '7'))
        changes.step.emit(-1)
        self.assertEqual((window.scope.cursor, self.lines(window)[0][2:]), (6, ('5', '6')))
        window.scope.set_cursor(0)
        self.assertEqual(self.lines(window), [])
        self.assertIn('no tick before', changes.empty.text())

    def test_problems_keep_errors_apart_from_failures(self):
        window = self.failed('problems')
        title_errors, title_failures, _ = window.problems.TITLES
        self.assertEqual(window.problems.lines(title_errors), [])
        self.assertEqual(window.problems.lines(title_failures),
                         ['Out_Value differs from its expected value at 250 ms'])
        self.assertFalse(window.bottom_dock.isVisible())
        self.assertEqual(window.status.buttons['problems'].text(), 'Problems (1)')
        self.assertTrue(window.build_log.toPlainText().startswith('> sil.py'))
        self.assertTrue(window.output.toPlainText().startswith(window.build_log.toPlainText()))
        self.assertLess(len(window.build_log.toPlainText()), len(window.output.toPlainText()))
        window.act_problems.trigger()
        self.assertTrue(window.problems.isVisible())

        source = window.project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8').replace('++runs;', 'missing_name++;'), encoding='utf-8')
        self.run_scenario(window)
        self.assert_state(window, 'ERROR')
        self.assertEqual(len(window.problems.lines(title_errors)), 1)
        self.assertEqual(window.problems.lines(title_failures), [])

    def test_a_recorded_result_opens_again_with_its_origin(self):
        window = self.failed('history')
        self.run_scenario(window, 'good.csv')
        history = window._history()
        entries = history.entries()
        self.assertEqual([(Path(entry['scenario']).name, entry['verdict']) for entry in entries],
                         [('good.csv', 'PASS'), ('wrong.csv', 'FAIL')])
        self.assertTrue(window.open_recorded(entries[1]))
        settle()
        self.assert_state(window, 'FAIL')
        self.assertEqual(window.scenario().name, 'wrong.csv')
        self.assertTrue(window.verdict.sentence.full.startswith(f'Recorded {entries[1]["time"]}. At 250 ms'))

        source = window.project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8') + '\n/* later */\n', encoding='utf-8')
        self.assertTrue(window.open_recorded(entries[1]))
        self.assert_state(window, 'OUTDATED')
        self.assertIn('ctrl.c changed', window.verdict.sentence.full)

        history.path(entries[0]).write_bytes(b'edited')
        self.assertFalse(window.open_recorded(entries[0]))
        self.assertIn('changed after it was recorded', self.messages[-1])
        self.assertEqual(window.scenario().name, 'wrong.csv')

    def test_a_saved_session_comes_back(self):
        window = self.failed('session')
        self.addCleanup(window.set_theme, 'light')
        self.assertFalse(window.act_restore_session.isEnabled())
        window.set_theme('dark')
        window.scope.show_view('scope')
        window.scope.set_cursor(27)
        window.scope.set_second(10)
        self.assertTrue(window.save_session())
        self.assertTrue(window.act_restore_session.isEnabled())

        window.set_theme('light')
        window.scope.show_view('connections')
        self.run_scenario(window, 'good.csv')
        self.assertTrue(window.restore_session(), self.messages)
        settle()
        self.assert_state(window, 'FAIL')
        self.assertEqual((window.theme_choice(), window.scope.shown_view, window.scope.cursor, window.scope.second),
                         ('dark', 'scope', 27, 10))
        self.assertEqual(window.scenario().name, 'wrong.csv')
        self.assertIn('Recorded ', window.verdict.sentence.full)

        saved, = window._session_folder().glob('session-*.silrun')
        saved.write_bytes(b'edited')
        window.scope.set_cursor(3)
        self.assertFalse(window.restore_session())
        self.assertIn('changed after it was saved', self.messages[-1])
        self.assertEqual(window.scope.cursor, 3)

    def test_the_visible_curves_and_system_are_exported_as_vectors(self):
        window = self.failed('vectors')
        for view, name in (('connections', 'system'), ('scope', 'scope')):
            path = window.project.parent / f'{name}.svg'
            window.ask_save = lambda *_: str(path)
            window.scope.show_view(view)
            self.assertTrue(window.export_svg(view), self.messages)
            self.assertIn('<svg', path.read_text(encoding='utf-8'))
        window.scope.show_view('scope')
        self.assertFalse(window.act_svg_system.isEnabled())
        self.assertFalse(window.export_svg('connections'))

    def test_a_history_that_cannot_be_read_is_told_and_blocks_nothing(self):
        window = self.failed('damaged history')
        index = window._history().folder / recorded.INDEX
        index.write_text('{', encoding='utf-8')
        self.run_scenario(window, 'good.csv')
        self.assert_state(window, 'PASS')
        self.assertEqual(index.read_text(encoding='utf-8'), '{')
        files = window.problems.TITLES[2]
        lines = window.problems.lines(files)
        self.assertEqual(len(lines), 2, lines)
        self.assertIn('not recorded', lines[0])
        self.assertIn('left as it is', lines[1])
        self.assertIn('left as it is', window.history.hint.text())
        self.assertIn('not recorded', window.output.toPlainText())

        other = self.window()
        self.assertTrue(other.open_project(window.project))
        self.assertEqual(len(other.problems.lines(files)), 1)
        self.assertEqual(other.status.buttons['problems'].text(), 'Problems (1)')

    def test_escape_in_a_panel_of_the_status_line_goes_back_to_its_button(self):
        window = self.failed('escape')
        for name, action, inside in (('problems', window.act_problems, window.problems.list),
                                     ('build', window.act_build_log, window.build_log),
                                     ('history', window.act_history, window.history.list)):
            action.trigger()
            settle()
            inside.setFocus()
            self.assertIs(window.focusWidget(), inside, name)
            window.close_details()
            self.assertTrue(window.bottom_dock.isHidden(), name)
            # The button that opened it, or the result where the menu did.
            self.assertIs(window.focusWidget(), window.status.buttons.get(name, window.scope), name)

    def test_the_inspector_names_no_check_that_the_result_does_not_name(self):
        window = self.failed('limits')
        delta = window.inspector.delta
        self.assertIn('\u0394 -97.3   Below expected', delta.text())
        # The equality failed; the value is within the limit that the tick has as well.
        with patch.object(window.run_data, 'limit_text', return_value='at most 200'):
            window.inspector.refresh()
        self.assertEqual(delta.text(), '\u0394 \u2014   Does not meet what was expected')

    def test_the_verdict_and_the_strip_do_not_say_the_same_twice(self):
        from PySide6.QtWidgets import QLabel

        window = self.failed('once')
        sentence, word = window.verdict.sentence, window.verdict.word
        self.assertTrue(window.strip.isVisible())
        self.assertFalse(sentence.isVisible())
        self.assertEqual(word.toolTip(), sentence.full)
        self.assertTrue(sentence.full.startswith('At 250 ms'))
        self.assertNotIn('Engineering Workbench', [label.text() for label in window.toolbar.findChildren(QLabel)])
        # What only the sentence tells stays.
        self.assertTrue(window.open_recorded(window._history().entries()[0]))
        self.assertTrue(sentence.isVisible())
        self.assertEqual(word.toolTip(), '')
        self.run_scenario(window, 'good.csv')
        self.assertTrue(sentence.isVisible())

    def test_a_result_that_changed_on_disk_is_not_saved(self):
        window = self.failed('tampered')
        self.assertTrue(window.save_session(), self.messages)
        self.run_scenario(window, 'wrong.csv')
        Path(window.run_context['record']).write_bytes(b'edited')
        self.assertFalse(window.save_session())
        self.assertIn('changed after it was read', self.messages[-1])
        # The earlier session is whole.
        self.assertTrue(window.restore_session(), self.messages)
        self.assert_state(window, 'FAIL')

    def test_a_session_restores_its_test_folder_or_nothing(self):
        window = self.failed('folder')
        self.addCleanup(window.set_theme, 'light')
        folder = window.project.parent / 'tests'
        folder.mkdir()
        scenario(folder / 'case.csv', expected=1)
        self.assertTrue(window.suite.open(folder))
        self.assertTrue(window.save_session(), self.messages)
        window.suite.close()
        window.set_theme('dark')

        away = folder.with_name('tests away')
        folder.rename(away)
        self.assertFalse(window.restore_session())
        self.assertIn('cannot be restored', self.messages[-1])
        away.rename(folder)
        with patch.object(window.suite, 'open', return_value=False):
            self.assertFalse(window.restore_session())
        self.assertIn('test folder', self.messages[-1])
        self.assertEqual((window.theme_choice(), window.suite.folder), ('dark', None))

        self.assertTrue(window.restore_session(), self.messages)
        self.assertEqual(window.suite.folder, folder.resolve())
        self.assertNotEqual(window.theme_choice(), 'dark')

    def test_a_session_without_a_result_or_folder_leaves_none_on_the_screen(self):
        window = self.window()
        window.open_project(write_project(self.root / 'empty session'))
        self.assertTrue(window.save_session(), self.messages)
        self.run_scenario(window, 'wrong.csv')
        folder = window.project.parent / 'tests'
        folder.mkdir()
        scenario(folder / 'case.csv', expected=1)
        self.assertTrue(window.suite.open(folder))

        self.assertTrue(window.restore_session(), self.messages)
        settle()
        self.assertIsNone(window.run_data)
        self.assertIsNone(window.suite.folder)
        self.assert_state(window, 'NOT RUN')
        self.assertIs(window.center.currentWidget(), window.ready)
        self.assertFalse(window.strip.isVisible())
        self.assertEqual(window.scenario().name, 'good.csv')

    def test_results_of_a_test_folder_are_not_recorded_but_can_be_saved(self):
        window = self.window()
        window.open_project(write_project(self.root / 'suite history'))
        folder = window.project.parent / 'tests'
        folder.mkdir()
        scenario(folder / 'case.csv', expected=1)
        self.assertTrue(window.suite.open(folder))
        self.assertTrue(window.suite.run())
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'PASS')
        self.assertEqual(window._history().entries(), [])
        self.assertIn(window.history.SCOPE_NOTE, window.history.hint.text())
        self.assertTrue(window.save_session(), self.messages)

    def test_the_run_configuration_names_what_is_built_and_judged(self):
        window = self.failed('configuration')
        dialog = window.show_run_configuration()
        self.addCleanup(dialog.close)
        self.assertEqual(Path(dialog.rows['Scenario']).name, 'wrong.csv')
        self.assertEqual(dialog.rows['Comparison policy'], 'exact')
        self.assertTrue(dialog.run_button.isEnabled())
        self.assertIn('wrong.csv', window.status.next.full)


    def test_plot_only_presents_no_outcome_and_keeps_the_result(self):
        window = self.failed('plot only')
        engine = window.run_data
        window.scope.set_cursor(27)
        window.act_plot_only.trigger()
        settle()
        self.assert_state(window, 'PLOT ONLY')
        self.assertIn('Display mode', window.verdict.sentence.full)
        self.assertIs(window.run_data, engine)
        self.assertEqual((engine.verdict, len(engine.differences()), window.comparing), ('FAIL', 1, False))
        self.assertEqual((window.scope.cursor, window.scope.run_data.differences()), (27, []))
        self.assertFalse(window.strip.isVisible())
        self.assertFalse(window.act_next.isEnabled())
        self.assertFalse(window.scope.trace_button.isEnabled())
        self.assertIsNone(window.scope.run_data.expected(window.scope.run_data.by_key['signal:Out_Value']))
        self.assertIn('Comparison hidden', window.inspector.delta.text())
        self.assertEqual(window.compare_button.text(), 'Display: plot only \u25be')
        self.assertEqual(window.problems.lines(window.problems.TITLES[1]), [])
        self.assertIn('plot-only', window.problems.hint.text())
        self.assertEqual(window.history.list.topLevelItem(0).text(2), 'PLOT ONLY')
        window.act_plot_only.trigger()
        settle()
        self.assert_state(window, 'FAIL')
        self.assertEqual((len(window._differences), window.scope.cursor), (1, 27))
        self.assertTrue(window.strip.isVisible())
        self.assertEqual(window.history.list.topLevelItem(0).text(2), 'FAIL')

    def test_plot_only_keeps_what_is_unresolved_and_stays_with_the_project(self):
        window = self.window()
        project = write_project(self.root / 'plot states')
        window.open_project(project)
        self.run_scenario(window, 'good.csv')
        self.assert_state(window, 'PASS')
        window.act_plot_only.trigger()
        self.assert_state(window, 'PLOT ONLY')
        self.assertNotIn('PASS', window.last_run(project))
        self.run_scenario(window, 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        source = project.parent / 'ctrl.c'
        source.write_text(source.read_text(encoding='utf-8').replace('++runs;', 'missing_name++;'), encoding='utf-8')
        self.run_scenario(window, 'good.csv')
        self.assert_state(window, 'ERROR')
        self.assertEqual(len(window.problems.lines(window.problems.TITLES[0])), 1)
        window.close()

        other = self.window()
        other.open_project(project)
        self.assertEqual((other.plot_only, other.act_plot_only.isChecked(), other.comparing), (True, True, False))
        self.assertEqual(other.compare_button.text(), 'Display: plot only \u25be')

    def test_plot_only_names_no_passed_or_failed_test(self):
        window = self.window()
        window.open_project(write_project(self.root / 'plot suite'))
        folder = window.project.parent / 'tests'
        folder.mkdir()
        scenario(folder / 'case.csv', expected=1)
        scenario(folder / 'bad.csv', expected=1, wrong={25: 999})
        self.assertTrue(window.suite.open(folder))
        self.assertTrue(window.suite.run())
        wait(window.run_finished)
        settle()
        self.assert_state(window, 'FAIL')
        panel = window.suite.panel

        def hidden():
            return [name for name in ('bad.csv', 'case.csv') if panel.items[name].isHidden()]

        panel.only_bad.setChecked(True)
        self.assertEqual(hidden(), ['case.csv'])
        window.act_plot_only.trigger()
        settle()
        self.assert_state(window, 'PLOT ONLY')
        # No test is called good, so the failed one is not taken for one: none is hidden or left out of a run.
        self.assertEqual((hidden(), panel.only_bad.isEnabled()), ([], False))
        self.assertEqual(sorted(window.suite.not_good()), ['bad.csv', 'case.csv'])
        for name in ('case.csv', 'bad.csv'):
            self.assertEqual((panel.items[name].text(1), panel.items[name].childCount()), ('PLOT ONLY', 0), name)
        for text in (panel.summary.full, window.status.totals.text()):
            for word in ('PASS', 'FAIL', 'passed', 'failed'):
                self.assertNotIn(word, text)
        found = dict(window.found_by_search())['Tests and scenarios']
        self.assertEqual({entry.note for entry in found if entry.text in ('case.csv', 'bad.csv')}, {'PLOT ONLY'})

        window.act_plot_only.trigger()
        settle()
        self.assertEqual(panel.items['bad.csv'].text(1), 'FAIL')
        self.assertGreater(panel.items['bad.csv'].childCount(), 0)
        self.assertEqual((hidden(), window.suite.not_good()), (['case.csv'], ['bad.csv']))

    def test_playback_moves_the_cursor_and_pauses_when_something_else_is_shown(self):
        window = self.failed('playback')
        playback = window.scope.playback
        last = window.run_data.ticks - 1
        self.assertTrue(playback.isVisible())
        playback.slider.setValue(12)
        self.assertEqual(window.scope.cursor, 12)
        window.scope.set_cursor(5)
        self.assertEqual((playback.slider.value(), playback.label.text()), (5, f'50 / {last * 10} ms'))
        playback.next_button.click()
        self.assertEqual(window.scope.cursor, 6)
        playback.previous_button.click()
        self.assertEqual(window.scope.cursor, 5)

        playback.play_button.click()
        self.assertEqual((playback.playing, playback.play_button.text()), (True, 'Pause'))
        playback._advance()
        self.assertEqual(window.scope.cursor, 6)
        window.scope.show_view('connections')
        self.assertEqual((playback.playing, playback.play_button.text()), (False, 'Play'))

        # At the end it starts again, and stops there.
        playback.slider.setValue(last)
        playback.toggle()
        self.assertEqual(window.scope.cursor, 0)
        for _ in range(last + 1):
            if not playback.playing:
                break
            playback._advance()
        self.assertEqual((playback.playing, window.scope.cursor), (False, last))

        window.scope.show_view('scope')
        playback.slider.setValue(0)
        playback.toggle()
        self.run_scenario(window, 'good.csv')
        self.assertFalse(playback.playing)
        playback.toggle()
        window.open_project(write_project(self.root / 'playback too'))
        self.assertFalse(playback.playing)
        self.assertFalse(playback.isVisible())

    def test_a_search_finds_scenarios_and_signals_beside_the_commands(self):
        window = self.failed('search')

        def choose(words, name):
            dialog = window.show_commands()
            self.assertNotIn(name, dialog.names())
            dialog.field.setText(words)
            self.assertIn(name, dialog.names())
            dialog.run(next(item for item in dialog._items() if item.text(0) == name and not item.isHidden()))
            settle()

        choose('in_val', 'In_Value')
        self.assertEqual(window.inspector.target, ('column', 'signal:In_Value'))
        self.assertIsNotNone(window.scope.lane_of('signal:In_Value'))
        choose('good', 'good.csv')
        self.assertEqual(window.scenario().name, 'good.csv')


@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestStripKinds(base.WindowCase):
    def test_a_strip_names_the_kind_of_the_tick_of_the_cursor(self):
        import numpy as np
        from studio.strip import FailureStrip

        column = SimpleNamespace(key='signal:X', label='X', unit='', enum={}, scaled=False, is_float=False)

        def run(mismatch, change):
            marked = {'mismatch': np.array(mismatch, dtype=np.int64), 'change': np.array(change, dtype=np.int64)}
            sample = SimpleNamespace(raw=1, physical=1.0, expected=3.0, baseline=2.0)
            return SimpleNamespace(
                ticks=10, marked_ticks=lambda _, kind: marked[kind], sample=lambda *_: sample,
                limit_text=lambda *_: '', wanted_text=lambda _, __, equal, *___: equal, time_ms=lambda tick: 10 * tick)

        strip = FailureStrip()
        self.addCleanup(strip.deleteLater)
        for marks, tick, word, against in (
                (([2], [5]), 2, 'MISMATCH', 'Expected 3'), (([2], [5]), 5, 'CHANGE', 'Baseline 2'),
                (([2], [5]), 0, 'MISMATCH / CHANGE', 'Expected 3'), (([2], [2]), 2, 'MISMATCH', 'Expected 3'),
                (([], [5]), 0, 'CHANGE', 'Baseline 2')):
            with self.subTest(marks=marks, tick=tick):
                strip.show_column(run(*marks), column, tick)
                self.assertEqual(strip.word.text(), word)
                self.assertIn(against, strip.values.full)


if __name__ == '__main__':
    unittest.main()
