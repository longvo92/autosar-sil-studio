"""The colors of the Studio: in one place, readable in both looks, and changed while a result is open."""
from pathlib import Path
import re
import unittest

from tests.test_studio_window import WindowCase, settle, write_project


STUDIO = Path(__file__).resolve().parents[1] / 'studio'


class TestTheme(WindowCase):
    def test_no_other_module_names_a_color(self):
        number = re.compile(r'''['"]#[0-9a-fA-F]{3,8}\b|QColor\(\s*(\d|['"])|mk(Brush|Pen|Color)\(\s*(\d|['"])''')
        found = [f'{path.name}: {line.strip()}' for path in sorted(STUDIO.glob('*.py')) if path.name != 'theme.py'
                 for line in path.read_text(encoding='utf-8').splitlines() if number.search(line)]
        self.assertEqual(found, [])

    def test_both_looks_have_every_color_and_can_be_read(self):
        from studio import theme

        self.assertEqual(theme.LIGHT.keys(), theme.DARK.keys())
        surfaces = {'text': ('window', 'base', 'button', 'title', 'bad_back', 'change_back', 'cell_problem', 'cell_failed',
                             'cell_set', 'cell_expect', 'box', 'box_center'),
                    'soft': ('window', 'base', 'box', 'box_center'), 'accent': ('window', 'base'),
                    'selected_text': ('selected',), 'accent_text': ('accent',), 'run_text': ('run', 'run_hover'),
                    'set': ('window', 'button'),
                    'expect': ('window', 'button'), 'busy': ('box',), 'bad': ('window', 'base'),
                    'warn': ('window', 'base'), 'change': ('window', 'base'), 'ok': ('window', 'base'),
                    'header_text': ('header', 'header_button', 'header_hover'),
                    'header_soft': ('header', 'header_button'),
                    **{f'lane{index}': ('base',) for index in range(theme.LANES)}}
        for name, colors in theme.THEMES.items():
            pairs = [(text, back) for text, backs in surfaces.items() for back in backs]
            pairs += [(state, f'{state}_back') for state in ('bad', 'warn', 'change', 'ok', 'busy', 'old', 'idle')]
            for text, back in pairs:
                with self.subTest(theme=name, text=text, back=back):
                    self.assertGreaterEqual(theme.contrast(colors[text], colors[back]), 4.5)

    def test_a_wrong_value_and_the_wanted_one_are_easy_to_tell_apart(self):
        """They lie on each other in the scope. Brown on red was as bright and nearly as red."""
        from studio import theme

        for name, colors in theme.THEMES.items():
            for value, other in (('wrong', 'wanted'), ('changed', 'baseline')):
                parts = [[int(colors[role][at:at + 2], 16) for at in (1, 3, 5)] for role in (value, other)]
                distance = sum((one - two) ** 2 for one, two in zip(*parts)) ** 0.5
                with self.subTest(theme=name, value=value):
                    self.assertTrue(theme.contrast(colors[value], colors[other]) > 1.9 or distance > 150, distance)

    def test_the_look_changes_with_an_open_result_and_is_remembered(self):
        from studio import theme

        window = self.window()
        window.open_project(write_project(self.root / 'theme'))
        self.run_scenario(window, 'wrong.csv')
        self.assert_state(window, 'FAIL')

        def state():
            return (window.scope.lane_keys(), window.scope.cursor, window.scope.x_range, window.inspector.target,
                    window.verdict.sentence.full, window.scenario(),
                    sorted(key for key, item in window.signals.items.items() if item.checkState(0).value == 2))

        def corner(picture):
            return picture.toImage().pixelColor(2, 2).name()

        before = state()
        self.assertEqual(theme.current(), 'light')
        window.theme_actions['dark'].trigger()
        settle()
        self.assertEqual((theme.current(), state()), ('dark', before))
        self.assertIn(theme.DARK['bad'], window.verdict.styleSheet())
        self.assertEqual(corner(window.scope.grab_image()), theme.DARK['base'])
        # A picture for a document stays black on white, and taking it changes nothing in the window.
        self.assertEqual(corner(window.scope.paper_image()), theme.LIGHT['base'])
        self.assertEqual((theme.current(), corner(window.scope.grab_image()), state()),
                         ('dark', theme.DARK['base'], before))
        again = self.window()
        self.assertEqual((theme.current(), again.theme_choice()), ('dark', 'dark'))
        window.set_theme('light')
        self.assertEqual((theme.current(), state()), ('light', before))
        window.settings.setValue('studio/theme', 'pink')
        self.assertEqual(window.theme_choice(), 'system')

    def unreadable(self, root):
        """The texts and icons of a window that hardly stand out from what is really drawn behind them."""
        from collections import Counter

        from PySide6.QtCore import QRect
        from PySide6.QtWidgets import QAbstractButton, QGraphicsSimpleTextItem, QLabel
        from studio import theme
        from studio.connections import Connections

        settle()
        picture = root.grab().toImage()
        scale, places = picture.devicePixelRatio(), []
        for widget in [*root.findChildren(QLabel), *root.findChildren(QAbstractButton)]:
            if widget.isVisible() and widget.isEnabled() and widget.window() is root and widget.text():
                shown = widget.visibleRegion().boundingRect()
                places.append((widget.text(), QRect(widget.mapTo(root, shown.topLeft()), shown.size())))
        view = root.findChild(Connections)
        if view is not None and view.isVisible():
            for item in view.scene.items():
                if isinstance(item, QGraphicsSimpleTextItem) and item.text():
                    area = view.view.mapFromScene(item.sceneBoundingRect()).boundingRect()
                    places.append((item.text(), QRect(view.view.viewport().mapTo(root, area.topLeft()), area.size())))
        found = []
        for text, area in places:
            area = area.intersected(root.rect())
            colors = Counter(picture.pixelColor(int(x * scale), int(y * scale)).name()
                             for x in range(area.left(), area.right()) for y in range(area.top(), area.bottom()))
            if len(colors) > 1:
                back = colors.most_common(1)[0][0]
                if max(theme.contrast(back, color) for color in colors) < 4:
                    found.append((text, back))
        return len(places), found

    def test_every_text_can_be_read_as_it_is_drawn(self):
        """The pairs of colors say nothing about a text that never got its color, such as one of a scene."""
        window = self.window()
        self.addCleanup(window.set_theme, 'light')
        window.open_project(write_project(self.root / 'read'))
        for name in ('light', 'dark'):
            window.set_theme(name)
            with self.subTest(theme=name, screen='ready'):
                self.assertEqual(self.unreadable(window)[1], [])
        self.run_scenario(window, 'wrong.csv')
        for name in ('light', 'dark'):
            window.set_theme(name)
            for view in ('scope', 'trace', 'connections'):
                window.scope.show_view(view)
                with self.subTest(theme=name, screen=view):
                    count, found = self.unreadable(window)
                    self.assertGreater(count, 20)
                    self.assertEqual(found, [])

    def test_no_view_has_the_background_of_the_window_inside_its_panel(self):
        from studio import theme
        from studio.scope import CONNECTIONS, EXECUTION, OVERVIEW, SCOPE, TRACE

        window = self.window()
        self.addCleanup(window.set_theme, 'light')
        window.open_project(write_project(self.root / 'surface'))
        # A failed run offers every view, the fault trace as well.
        self.run_scenario(window, 'wrong.csv')
        for name in ('light', 'dark'):
            window.set_theme(name)
            for view in (OVERVIEW, CONNECTIONS, SCOPE, EXECUTION, TRACE):
                with self.subTest(theme=name, view=view):
                    window.scope.show_view(view)
                    settle()
                    self.assertEqual(window.scope.shown_view, view)
                    picture = window.scope.grab().toImage()
                    points = [picture.pixelColor(x, y).name() for x in range(20, picture.width() - 20, 7)
                              for y in range(20, picture.height() - 20, 7)]
                    self.assertLess(points.count(theme.color('window')) / len(points), 0.05)

    def test_a_window_looks_the_same_before_and_after_its_style_is_applied_again(self):
        """Qt asks for the properties of a widget once. One that was set later had no effect until the theme changed."""
        from PySide6.QtWidgets import QApplication

        project = write_project(self.root / 'fresh')
        for show in ('start', 'ready', 'scope', 'connections'):
            # A new window each time: the style that is applied again here would repair the next screen as well.
            window = self.window()
            if show != 'start':
                window.open_project(project)
            if show in ('scope', 'connections'):
                self.run_scenario(window, 'wrong.csv')
                window.scope.show_view(show)
            settle()
            before = window.grab().toImage()
            QApplication.instance().setStyleSheet('')
            window.set_theme(window.theme_choice())
            settle()
            after = window.grab().toImage()
            self.assertEqual(before.size(), after.size())
            other = sum(before.pixel(x, y) != after.pixel(x, y) for x in range(0, before.width(), 3)
                        for y in range(0, before.height(), 3))
            with self.subTest(screen=show):
                self.assertLess(other / (before.width() * before.height() / 9), 0.002)

    def test_every_icon_of_a_command_can_be_seen_in_a_menu(self):
        from studio import theme

        window = self.window()
        self.addCleanup(window.set_theme, 'light')
        for name in ('light', 'dark'):
            window.set_theme(name)
            for action in window.commands():
                if not action.icon().isNull():
                    picture = action.icon().pixmap(24, 24).toImage()
                    drawn = [picture.pixelColor(x, y) for x in range(picture.width()) for y in range(picture.height())]
                    best = max(theme.contrast(color.name(), theme.color('button')) for color in drawn if color.alpha() > 200)
                    with self.subTest(theme=name, command=action.text()):
                        self.assertGreater(best, 3 if action.isEnabled() else 1.5)


if __name__ == '__main__':
    unittest.main()
