"""The engineering workbench: the system above the curves, the header, the status line, the overview and the layout."""
import json
import unittest

# The module, not its classes: a class in this namespace would run its tests a second time.
import test_studio_window as base
from test_studio_window import HAVE_QT, settle, wait_until, write_project


@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestSystemView(base.WindowCase):
    def test_the_wheel_moves_the_drawing_with_shift_to_the_sides_and_zooms_with_ctrl(self):
        from PySide6.QtCore import QPoint, QPointF, Qt
        from PySide6.QtGui import QWheelEvent
        from PySide6.QtWidgets import QApplication

        window = self.failed('wheel')
        window.scope.show_view('connections')
        settle()
        connections, view = window.connections, window.connections.view

        def place():
            return view.mapFromScene(connections.boxes[connections.center_title].sceneBoundingRect().topLeft())

        plain, shift, control = (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier,
                                 Qt.KeyboardModifier.ControlModifier)

        def turn(angle, modifier=plain, at=None):
            before, at = place(), QPointF(at or view.viewport().rect().center())
            QApplication.sendEvent(view.viewport(), QWheelEvent(
                at, QPointF(view.viewport().mapToGlobal(at.toPoint())), QPoint(), QPoint(0, angle),
                Qt.MouseButton.NoButton, modifier, Qt.ScrollPhase.NoScrollPhase, False))
            settle()
            return place() - before

        connections.fit()
        settle()
        start, scale = place(), view.transform().m11()
        for angle, modifier, wanted in ((-120, plain, (0, -60)), (120, plain, (0, 60)),
                                        (-120, shift, (-60, 0)), (120, shift, (60, 0))):
            moved = turn(angle, modifier)
            self.assertEqual((moved.x(), moved.y()), wanted)
        self.assertEqual(view.transform().m11(), scale)
        # Nothing adds up over many steps, also at a zoom without whole pixels, and with the steps of a touchpad.
        for zoom in (1, 1.37):
            connections.zoom(zoom)
            # Up, where the low drawing has the most room before it would leave the view.
            turn(120)
            before = place()
            for modifier in (plain, shift):
                for angle in (*[60, -60] * 40, *[8, -8] * 40):
                    turn(angle, modifier)
                self.assertEqual(place(), before)
        # The zoom keeps what is below the mouse.
        connections.fit()
        settle()
        at = place() + QPoint(15, 10)
        spot, scale = view.mapToScene(at), view.transform().m11()
        for angle in (120, 120, -120):
            turn(angle, control, at)
            away = view.mapFromScene(spot) - at
            self.assertLessEqual(max(abs(away.x()), abs(away.y())), 2)
        self.assertGreater(view.transform().m11(), scale)
        # However far it is turned, a part of the drawing stays, and Fit brings it back.
        for modifier in (plain, shift):
            for _ in range(60):
                turn(-120, modifier)
        shown = view.mapToScene(view.viewport().rect()).boundingRect()
        self.assertTrue(shown.intersects(connections.scene.sceneRect()))
        connections.fit()
        settle()
        self.assertEqual(place(), start)

    def failed(self, name):
        window = self.window()
        window.open_project(write_project(self.root / name))
        self.run_scenario(window, 'wrong.csv')
        return window

    def test_a_result_shows_the_system_above_the_curves(self):
        window = self.failed('system')
        scope = window.scope
        self.assertEqual(scope.shown_view, 'connections')
        self.assertTrue(window.connections.isVisible() and scope.scroll.isVisible() and scope.ruler.isVisible())
        # Both show the tick of the cursor.
        scope.set_cursor(7)
        texts = {column.label: text.value.text() for column, text, _, _ in window.connections.texts}
        self.assertEqual(texts['Out_Value'], '0.8')

    def test_the_curves_alone_are_kept_as_the_choice(self):
        window = self.failed('choice')
        window.scope.view_buttons['scope'].click()
        settle()
        self.assertFalse(window.connections.isVisible())
        other = self.window()
        other.open_project(window.project)
        self.run_scenario(other, 'wrong.csv')
        self.assertEqual(other.scope.shown_view, 'scope')
        # A look at the trace is not a choice.
        other.scope.view_buttons['trace'].click()
        self.assertEqual(other.view_choice(), 'scope')

    def test_a_double_click_opens_the_signal_in_the_curves_at_the_same_tick(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window = self.failed('double')
        window.scope.set_cursor(25)
        connections = window.connections
        column, text, _, _ = next(item for item in connections.texts if item[0].label == 'In_Value')
        view = connections.view
        point = view.mapFromScene(text.sceneBoundingRect().center())
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        self.assertEqual(window.scope.shown_view, 'connections')
        QTest.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
        settle()
        self.assertEqual(window.scope.shown_view, 'scope')
        self.assertEqual(window.scope.cursor, 25)
        self.assertEqual(window.inspector.column.key, column.key)

    def test_a_component_with_several_outputs_lets_the_user_choose(self):
        from PySide6.QtCore import QPoint

        window = self.failed('outputs')
        connections, opened = window.connections, []
        connections.opened.connect(opened.append)
        lanes = window.scope.lane_keys()
        connections._open_component('ctrl', QPoint(0, 0))
        self.assertEqual([action.text() for action in connections.menu.actions()],
                         ['Show Out_Value in Scope', 'Show Out_High in Scope'])
        self.assertEqual((opened, window.scope.lane_keys()), ([], lanes))
        connections.menu.close()
        connections._open_component('sink', QPoint(0, 0))
        self.assertEqual(len(opened), 1)




@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestShell(base.WindowCase):
    def test_the_status_line_tells_state_time_and_tick(self):
        window = self.window()
        window.open_project(write_project(self.root / 'status'))
        self.assertEqual((window.status.state.text(), window.status.cursor.text()), ('Ready', ''))
        self.run_scenario(window, 'wrong.csv')
        window.scope.set_cursor(7)
        self.assertEqual(window.status.state.text(), 'FAIL')
        self.assertIn('Duration 400 ms', window.status.run.text())
        self.assertEqual(window.status.cursor.text(), 'Cursor 70 ms  \u00b7  Tick 7')

    def test_run_is_split_while_a_folder_of_tests_is_open(self):
        window = self.window()
        project = write_project(self.root / 'split')
        window.open_project(project)
        self.assertIsNone(window.run_button.menu())
        window.suite.open(project.parent)
        window.enable()
        self.assertEqual([action.text() for action in window.run_button.menu().actions()],
                         ['Run', 'Run all', 'Run not good (3)'])
        self.assertIs(window.run_button.defaultAction(), window.act_run)
        window.act_suite_close.trigger()
        self.assertIsNone(window.run_button.menu())

    def test_the_split_of_the_system_view_is_kept_and_reset(self):
        window = self.window()
        window.open_project(write_project(self.root / 'layout'))
        self.run_scenario(window, 'wrong.csv')
        height = sum(window.scope.splitter.sizes())
        window.scope.splitter.setSizes([height * 3 // 10, height * 7 // 10])
        kept = window.scope.splitter.sizes()
        window.close()
        other = self.window()
        other.open_project(window.project)
        self.run_scenario(other, 'wrong.csv')
        self.assertAlmostEqual(other.scope.splitter.sizes()[0], kept[0], delta=20)
        other.show_panel('inspector', False)
        other.act_reset_layout.trigger()
        settle()
        self.assertTrue(other.inspector_dock.isVisible())
        first, second = other.scope.splitter.sizes()
        self.assertGreater(first, second * 0.8)

    def test_damaged_and_off_screen_layouts_do_not_hurt(self):
        from PySide6.QtCore import QByteArray

        window = self.window()
        for wrong in ('[1]', '[0, 5]', '["a", "b"]', '{', '[1.5, 2]'):
            window.settings.setValue('studio/system_split', wrong)
            window._restore_split()
        window.settings.setValue('studio/layout_4', QByteArray(b'junk'))
        window.settings.setValue('window/geometry', QByteArray(b'junk'))
        window.settings.sync()
        other = self.window()
        other.open_project(write_project(self.root / 'damaged'))
        self.run_scenario(other, 'wrong.csv')
        self.assertTrue(other.inspector_dock.isVisible() and other.connections.isVisible())
        other.move(100000, 100000)
        other._keep_on_screen()
        self.assertTrue(other.screen().availableGeometry().intersects(other.frameGeometry()))




@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestOverviewAndExplorer(base.WindowCase):
    def test_the_overview_names_the_run_and_leads_to_a_difference(self):
        window = self.window()
        window.open_project(write_project(self.root / 'overview'))
        self.run_scenario(window, 'wrong.csv')
        window.scope.view_buttons['overview'].click()
        settle()
        overview = window.scope.overview
        self.assertTrue(overview.isVisible())
        self.assertEqual(overview.verdict.text(), 'FAIL')
        facts = {name: label.text() for name, label in overview.facts.items()}
        self.assertEqual((facts['Scenario'], facts['Components'], facts['Files']),
                         ('wrong.csv', '2', 'Unchanged since the run'))
        self.assertEqual(overview.differences.item(0, 0).text(), 'Out_Value')
        window.scope.set_cursor(0)
        overview.differences.cellClicked.emit(0, 0)
        settle()
        self.assertEqual((window.scope.shown_view, window.scope.cursor), ('connections', 25))
        # An edited input is told there as well.
        (window.project.parent / 'wrong.csv').write_text('time_ms,set.In_Value\n0,1\n', encoding='utf-8')
        window.scope.view_buttons['overview'].click()
        window.check_outdated()
        settle()
        self.assertIn('Changed since the run', overview.facts['Files'].text())

    def test_tests_stand_above_the_signals(self):
        window = self.window()
        window.open_project(write_project(self.root / 'explorer'))
        self.run_scenario(window, 'wrong.csv')
        self.assertTrue(window.suite_dock.isVisible() and window.signal_dock.isVisible())
        self.assertFalse(window.tabifiedDockWidgets(window.suite_dock))
        self.assertLess(window.suite_dock.geometry().top(), window.signal_dock.geometry().top())

    def test_a_project_says_what_it_is_and_a_legacy_one_why_it_cannot_run_here(self):
        window = self.window()
        window.open_project(write_project(self.root / 'ready'))
        self.assertEqual(window.ready.kind.text(), 'Manifest: 2 components, 4 signals, 2 runnables')
        self.assertEqual(window.ready.readiness.text(), 'Ready to run')
        window.open_project(base.ROOT / 'examples' / 'demo' / 'project.json')
        self.assertIn('Not supported here', window.ready.readiness.text())
        self.assertFalse(window.act_run.isEnabled())
        self.assertIn('command line', window.act_run.toolTip())
        self.assertFalse(window.run())  # run() itself has to refuse as well




@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestCards(base.WindowCase):
    def result(self, name, scenario='wrong.csv'):
        window = self.window()
        window.open_project(write_project(self.root / name))
        self.run_scenario(window, scenario)
        return window

    def test_the_writer_of_a_wrong_value_is_marked_at_that_tick_only(self):
        from studio import theme

        window = self.result('marked')
        window.follow('signal:Out_Value')
        view = window.connections
        window.scope.set_cursor(25)
        box = view.boxes['ctrl']
        self.assertEqual(box.pen().color().name(), theme.color('bad'))
        self.assertEqual(view.delta.text(), '\u0394 -97.3')
        window.scope.set_cursor(24)
        self.assertEqual(box.pen().color().name(), theme.color('box_mark'))
        self.assertEqual(view.delta.text(), '')

    def test_no_difference_without_a_comparison(self):
        window = self.result('open', 'open.csv')
        window.follow('signal:Out_Value')
        self.assertEqual(window.connections.delta.text(), '')
        self.assertFalse(window.inspector.differs.isVisible())

    def test_raw_delta_uses_the_original_baseline_scaling(self):
        window = self.window()
        project = write_project(self.root / 'baseline scaling')
        window.open_project(project)
        folder = project.parent / 'baselines'
        self.run_scenario(window, 'open.csv', save_baseline=folder)
        write_project(project.parent, step=2)
        manifest = json.loads(project.read_text(encoding='utf-8'))
        manifest['signals']['Out_Value']['scaling']['numerator'][1] = '2'
        project.write_text(json.dumps(manifest), encoding='utf-8')
        self.assertTrue(window.compare_with(folder))
        wait_until(lambda: not window.engine.running)
        self.assert_state(window, 'CHANGED')
        window.follow('signal:Out_Value')
        window.scope.set_cursor(25)
        self.assertEqual(window.connections.delta.text(), '\u0394 +2.8')
        window.scope.set_physical(False)
        self.assertEqual(window.connections.delta.text(), '\u0394 +1')

    def test_the_inspector_steps_through_the_differing_ticks(self):
        window = self.result('steps')
        window.follow('signal:Out_Value')
        inspector = window.inspector
        self.assertEqual(inspector.difference.text(), 'Differs from 250 ms  \u00b7  1 tick')
        window.scope.set_cursor(0)
        self.assertFalse(inspector.earlier.isEnabled())
        inspector.later.click()
        self.assertEqual(window.scope.cursor, 25)
        window.scope.set_cursor(30)
        inspector.earlier.click()
        self.assertEqual(window.scope.cursor, 25)

    def test_zoom_fit_and_the_count_of_hidden_neighbors(self):
        window = self.result('zoom')
        view = window.connections
        window.follow('signal:Out_Value')
        view.zoom(10)
        self.assertAlmostEqual(view.view.transform().m11(), 3.0)
        view.fit()
        self.assertLessEqual(view.view.transform().m11(), 1.0)
        self.assertEqual((view.hidden_neighbors('ctrl', set()), view.hidden_neighbors('ctrl', {'sink'})), (1, 0))




@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestCurves(base.WindowCase):
    def test_the_time_of_the_cursor_is_written_once_below_the_lanes(self):
        window = self.window()
        window.open_project(write_project(self.root / 'label'))
        self.run_scenario(window, 'wrong.csv')
        scope = window.scope
        scope.set_cursor(7)
        self.assertTrue(scope.time_label.isVisible())
        self.assertEqual(scope.time_label.toPlainText(), '70 ms')
        scope.set_x_range(200, 300)
        self.assertFalse(scope.time_label.isVisible())

    def test_no_color_of_a_signal_is_taken_for_a_difference(self):
        from studio import theme

        for name, colors in theme.THEMES.items():
            for index in range(theme.LANES):
                for state in ('wrong', 'changed'):
                    one, two = (colors[role] for role in (theme.lane_color(index), state))
                    distance = sum((int(one[at:at + 2], 16) - int(two[at:at + 2], 16)) ** 2 for at in (1, 3, 5)) ** 0.5
                    with self.subTest(theme=name, lane=index, state=state):
                        self.assertGreater(distance, 80)

    def test_a_jump_from_the_overview_shows_the_curve(self):
        window = self.window()
        window.open_project(write_project(self.root / 'jump'))
        self.run_scenario(window, 'wrong.csv')
        window.scope.view_buttons['overview'].click()
        window.act_next.trigger()
        settle()
        self.assertEqual((window.scope.shown_view, window.scope.cursor), ('connections', 25))


@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestWhatIsClaimed(base.WindowCase):
    """Findings of the review of the redesign."""

    def opened(self, name, scenario):
        window = self.window()
        window.open_project(write_project(self.root / name))
        self.run_scenario(window, scenario)
        window.scope.view_buttons['overview'].click()
        settle()
        return window, window.scope.overview

    def test_a_run_without_comparison_does_not_claim_that_nothing_differs(self):
        window, overview = self.opened('unchecked', 'open.csv')
        self.assert_state(window, 'NOT CHECKED')
        self.assertEqual(overview.heading.text(), 'Nothing was compared')
        self.assertEqual(overview.facts['Compared with'].text(), 'nothing')

    def test_the_overview_names_what_the_shown_result_was_judged_by(self):
        window, overview = self.opened('judged', 'wrong.csv')
        self.assertEqual(overview.facts['Compared with'].text(), 'expected values')
        # Another selected scenario is not a changed file.
        window.choose_scenario(window.project.parent / 'good.csv')
        window.scenario_chosen()
        settle()
        self.assertEqual(overview.facts['Files'].text(), 'Unchanged since the run')

    def test_expected_values_are_not_claimed_when_warmup_covers_the_run(self):
        window = self.window()
        window.open_project(write_project(self.root / 'full warmup'))
        window.run_settings.warmup_ms = '10000'
        self.run_scenario(window, 'good.csv')
        self.assert_state(window, 'NOT CHECKED')
        self.assertTrue(window.run_data.judged_columns())
        window.scope.view_buttons['overview'].click()
        settle()
        self.assertEqual(window.scope.overview.facts['Compared with'].text(), 'nothing')

    def test_a_refused_baseline_is_not_claimed_as_a_comparison(self):
        window = self.window()
        project = write_project(self.root / 'refused baseline')
        window.open_project(project)
        folder = project.parent / 'baselines'
        self.run_scenario(window, 'open.csv', save_baseline=folder)
        scenario = project.parent / 'open.csv'
        lines = scenario.read_text(encoding='utf-8').splitlines()
        lines[1] = '0,123'
        scenario.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        self.assertTrue(window.compare_with(folder))
        wait_until(lambda: not window.engine.running)
        self.assert_state(window, 'ERROR')
        self.assertEqual(window.run_data.baseline_info['verdict'], 'ERROR')
        window.scope.view_buttons['overview'].click()
        settle()
        self.assertEqual(window.scope.overview.facts['Compared with'].text(), 'nothing')

    def test_a_baseline_stays_named_after_comparing_is_switched_off(self):
        window = self.window()
        window.open_project(write_project(self.root / 'kept'))
        folder = window.project.parent / 'baselines'
        self.run_scenario(window, 'open.csv', save_baseline=folder)
        window.compare_with(folder)
        wait_until(lambda: not window.engine.running)
        self.assert_state(window, 'UNCHANGED')
        window.compare_with(None)
        wait_until(lambda: not window.engine.running)
        window.scope.view_buttons['overview'].click()
        settle()
        # Comparing with nothing is the choice for the next run; the shown result still comes from the baseline.
        self.assert_state(window, 'UNCHANGED')
        self.assertIn('baseline open', window.scope.overview.facts['Compared with'].text())

    def test_no_run_of_a_folder_starts_for_a_legacy_project(self):
        window = self.window()
        window.open_project(base.ROOT / 'examples' / 'demo' / 'project.json')
        window.suite.open(window.project.parent)
        window.enable()
        self.assertFalse(window.act_suite_run.isEnabled() or window.act_suite_bad.isEnabled())
        self.assertFalse(window.suite.run(window.suite.not_good()))
        self.assertEqual(window.status.state.text(), 'Cannot run here')

    def test_signals_of_one_lane_never_share_a_color(self):
        from unittest.mock import patch

        from studio import theme

        window, _ = self.opened('colors', 'wrong.csv')
        scope = window.scope
        keys = [column.key for column in window.run_data.columns][:3]
        with patch.object(theme, 'LANES', 2):
            scope._rebuild([[window.run_data.by_key[key] for key in keys[:2]]])
        self.assertEqual(len(set(scope.lanes[0].colors.values())), 2)

    def test_the_zoom_stays_while_the_result_is_looked_at(self):
        window, _ = self.opened('zoomed', 'wrong.csv')
        window.scope.view_buttons['connections'].click()
        window.follow('signal:Out_Value')
        window.connections.zoom(2)
        window.follow('signal:Out_Twice')
        self.assertAlmostEqual(window.connections.view.transform().m11(), 2.0)

    def test_reset_layout_holds_while_a_test_case_is_edited(self):
        window, _ = self.opened('editing', 'wrong.csv')
        window._bench_layout = window.saveState()
        window.reset_layout()
        self.assertIsNone(window._bench_layout)

    def test_opening_a_test_case_hides_the_result_docks_until_the_editor_closes(self):
        window, _ = self.opened('open editor', 'good.csv')
        self.assertTrue(window.signal_dock.isVisible() and window.inspector_dock.isVisible())
        case = window.project.parent / 'case.json'
        case.write_text('{"steps": [{"time_ms": 0, "set": {"In_Value": 0}}]}', encoding='utf-8')
        window._open_editor(case)
        settle()
        self.assertTrue(window.case_editor.isVisible() and window.scope.isVisible())
        self.assertFalse(window.signal_dock.isVisible() or window.inspector_dock.isVisible())
        self.assertTrue(window._close_editor())
        settle()
        self.assertTrue(window.signal_dock.isVisible() and window.inspector_dock.isVisible())


if __name__ == '__main__':
    unittest.main()
