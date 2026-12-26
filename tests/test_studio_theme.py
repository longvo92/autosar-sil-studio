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
                             'cell_set', 'cell_expect', 'box_center'),
                    'soft': ('window', 'base', 'box_center'), 'accent': ('window', 'base'),
                    'selected_text': ('selected',), 'accent_text': ('accent',), 'set': ('window', 'button'),
                    'expect': ('window', 'button'), 'busy': ('box_near',), 'bad': ('window', 'base'),
                    'warn': ('window', 'base'), 'change': ('window', 'base'), 'ok': ('window', 'base'),
                    **{f'lane{index}': ('base',) for index in range(theme.LANES)}}
        for name, colors in theme.THEMES.items():
            pairs = [(text, back) for text, backs in surfaces.items() for back in backs]
            pairs += [(state, f'{state}_back') for state in ('bad', 'warn', 'change', 'ok', 'busy', 'old', 'idle')]
            for text, back in pairs:
                with self.subTest(theme=name, text=text, back=back):
                    self.assertGreaterEqual(theme.contrast(colors[text], colors[back]), 4.5)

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
        self.assertIn(theme.DARK['bad_back'], window.verdict.styleSheet())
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


if __name__ == '__main__':
    unittest.main()
