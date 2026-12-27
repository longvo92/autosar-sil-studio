"""The engineering workbench: the system above the curves, the header, the status line, the overview and the layout."""
import unittest

# The module, not its classes: a class in this namespace would run its tests a second time.
import test_studio_window as base
from test_studio_window import HAVE_QT, settle, write_project


@unittest.skipUnless(HAVE_QT, 'PySide6, pyqtgraph and numpy are needed')
class TestSystemView(base.WindowCase):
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
        window.settings.setValue('studio/layout_2', QByteArray(b'junk'))
        window.settings.setValue('window/geometry', QByteArray(b'junk'))
        window.settings.sync()
        other = self.window()
        other.open_project(write_project(self.root / 'damaged'))
        self.run_scenario(other, 'wrong.csv')
        self.assertTrue(other.inspector_dock.isVisible() and other.connections.isVisible())
        other.move(100000, 100000)
        other._keep_on_screen()
        self.assertTrue(other.screen().availableGeometry().intersects(other.frameGeometry()))


if __name__ == '__main__':
    unittest.main()
