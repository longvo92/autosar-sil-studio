"""Every color of the window by what it means, for a light and a dark look. No other module names a color.

Widgets take a tone (see set_tone) instead of a style sheet of their own, and items of lists take the name of a color, so
that the look can change while the window is open.
"""
from PySide6.QtGui import QColor


LIGHT = {
    # Surfaces and text.
    'window': '#eceeef', 'base': '#ffffff', 'alternate': '#f5f6f7', 'button': '#f7f8f8', 'text': '#16191b',
    'soft': '#566065', 'disabled': '#92999d', 'line': '#c5cbce', 'title': '#e6e9eb', 'frame': '#737b80',
    'accent': '#00619f', 'accent_text': '#ffffff', 'selected': '#cde3f2', 'selected_text': '#16191b', 'white': '#ffffff',
    # States: the text, and the surface behind it.
    'bad': '#a3201a', 'bad_back': '#fbe0dc', 'warn': '#6e4a00', 'warn_back': '#fdefc3', 'change': '#8a5200',
    'change_back': '#fdeccb', 'ok': '#2a620f', 'ok_back': '#e2f0da', 'busy': '#00497a', 'busy_back': '#dcebf6',
    'old': '#484845', 'old_back': '#dadddf', 'idle': '#484845', 'idle_back': '#e6e9eb',
    # The table of a test case.
    'held': '#767d81', 'cell_problem': '#ffd9d4', 'cell_failed': '#f8bdb4', 'cell_set': '#f0f6fb',
    'cell_expect': '#fbf7e9', 'set': '#00518a', 'expect': '#7a4a00',
    # The drawing of the connections.
    'box': '#ffffff', 'box_near': '#f1f3f4', 'box_center': '#fff6dd', 'box_line': '#828a8f', 'box_mark': '#c4440f',
    # The scope. A lane with one signal has the color of a trace, so that red and orange stand for a difference alone;
    # a lane with several signals takes the numbered colors to tell them apart.
    'axis': '#3f474b', 'trace': '#1d3f58', 'shade_step': '#1a9c86', 'wanted': '#b9d3e2', 'cursor': '#111111', 'cursor_b': '#0a7a3d', 'baseline': '#222222',
    'shade_bad': '#c42418', 'shade_change': '#e88a00', 'shade_window': '#3c6ebe', 'shade_held': '#d69600',
    'shade_warmup': '#787873', 'shade_invalid': '#aa0096',
    'lane0': '#00619f', 'lane1': '#c4440f', 'lane2': '#7e2f8e', 'lane3': '#806000', 'lane4': '#17714f',
    'lane5': '#a8195b', 'lane6': '#3a46b0', 'lane7': '#5b5b57',
}
DARK = {
    'window': '#1b1e20', 'base': '#141718', 'alternate': '#1a1d1f', 'button': '#2a2e31', 'text': '#e8ebec',
    'soft': '#a3acb1', 'disabled': '#6d757a', 'line': '#3d4448', 'title': '#272b2e', 'frame': '#8f989d',
    'accent': '#6bb8e8', 'accent_text': '#08202f', 'selected': '#23465c', 'selected_text': '#ffffff', 'white': '#ffffff',
    'bad': '#ff958b', 'bad_back': '#48211e', 'warn': '#ecc16b', 'warn_back': '#403314', 'change': '#efb25f',
    'change_back': '#453011', 'ok': '#8fd38f', 'ok_back': '#1f3820', 'busy': '#9acdf0', 'busy_back': '#1b3648',
    'old': '#c5cbce', 'old_back': '#33393c', 'idle': '#c5cbce', 'idle_back': '#272b2e',
    'held': '#858e93', 'cell_problem': '#5e2824', 'cell_failed': '#743029', 'cell_set': '#18242d',
    'cell_expect': '#28241a', 'set': '#8cc6ee', 'expect': '#e6bc72',
    'box': '#1f2325', 'box_near': '#292e31', 'box_center': '#3d3318', 'box_line': '#7d868b', 'box_mark': '#f0824f',
    'axis': '#b4bcc0', 'trace': '#b7dcf4', 'shade_step': '#45c9b0', 'wanted': '#48667a', 'cursor': '#ffffff', 'cursor_b': '#6fdc9b', 'baseline': '#d5dadc',
    'shade_bad': '#ff5a4a', 'shade_change': '#f0a030', 'shade_window': '#6a9cf0', 'shade_held': '#e0a82e',
    'shade_warmup': '#a0a09a', 'shade_invalid': '#f06ae0',
    'lane0': '#6bb8e8', 'lane1': '#f59064', 'lane2': '#cf97dd', 'lane3': '#d3b14c', 'lane4': '#6cc9a2',
    'lane5': '#f08ab8', 'lane6': '#a3abf5', 'lane7': '#b9b9b3',
}
THEMES = {'light': LIGHT, 'dark': DARK}
LANES = 8
# What the user can choose; system follows Windows.
CHOICES = ('system', 'light', 'dark')
# Texts that tell something by their color, next to their words.
TONES = ('soft', 'bad', 'warn', 'ok', 'text')

_current = 'light'


def current():
    return _current


def use(name):
    global _current
    if name not in THEMES:
        raise ValueError(f'Unknown theme {name}')
    _current = name


class using:
    """The colors of another theme for a while, such as for a picture that is printed on paper."""

    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.previous = _current
        use(self.name)

    def __exit__(self, *_):
        use(self.previous)


def color(role):
    """The color of a role as #rrggbb."""
    return THEMES[_current][role]


def qcolor(role, alpha=255):
    result = QColor(color(role))
    result.setAlpha(alpha)
    return result


def lane_color(index):
    return f'lane{index % LANES}'


def set_tone(widget, tone, bold=False):
    """Give a label the color of a tone; '' takes it back."""
    if widget.property('tone') == tone and widget.property('strong') == bold:
        return
    widget.setProperty('tone', tone)
    widget.setProperty('strong', bold)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def style_sheet():
    """What the palette cannot say."""
    tones = '\n'.join(f'QLabel[tone="{tone}"] {{ color: {color(tone)}; }}' for tone in TONES)
    states = '\n'.join(
        f'QLabel[badge="{state}"] {{ color: {color(state)}; background: {color(state + "_back")}; font-weight: 600; '
        'border-radius: 3px; }' for state in ('bad', 'change'))
    return f'''{tones}
{states}
QLabel[strong="true"] {{ font-weight: 600; }}
QFrame[rule="true"] {{ color: {color('line')}; }}
QLabel[drop="true"] {{ border: 2px dashed {color('frame')}; border-radius: 6px; color: {color('soft')};
    background: {color('alternate')}; font-size: 11pt; }}
QLabel#toolbarScenario {{ color: {color('soft')}; }}
QToolBar {{ background: {color('base')}; border: 0; border-bottom: 1px solid {color('line')}; padding: 4px 8px;
    spacing: 4px; }}
QToolBar#details-bar {{ border-bottom: 0; border-top: 1px solid {color('line')}; padding: 1px 8px; }}
QToolButton[primary="true"], QPushButton[primary="true"] {{ background: {color('accent')}; color: {color('accent_text')};
    border: 1px solid {color('accent')}; border-radius: 4px; padding: 4px 12px; font-weight: 600; }}
QToolButton[primary="true"]:hover, QPushButton[primary="true"]:hover {{ border-color: {color('text')}; }}
QToolButton[primary="true"]:disabled, QPushButton[primary="true"]:disabled {{ background: {color('title')};
    color: {color('disabled')}; border-color: {color('line')}; }}
QPushButton[primary="true"]:focus {{ border: 2px solid {color('text')}; }}
QToolTip {{ color: {color('text')}; background: {color('base')}; border: 1px solid {color('line')}; }}
'''


def palette():
    from PySide6.QtGui import QPalette

    result, roles = QPalette(), QPalette.ColorRole
    for role, name in ((roles.Window, 'window'), (roles.WindowText, 'text'), (roles.Base, 'base'),
                       (roles.AlternateBase, 'alternate'), (roles.Text, 'text'), (roles.Button, 'button'),
                       (roles.ButtonText, 'text'), (roles.BrightText, 'white'), (roles.Highlight, 'selected'),
                       (roles.HighlightedText, 'selected_text'), (roles.ToolTipBase, 'base'),
                       (roles.ToolTipText, 'text'), (roles.PlaceholderText, 'soft'), (roles.Mid, 'line'),
                       (roles.Link, 'accent'), (roles.Accent, 'accent')):
        result.setColor(role, qcolor(name))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        result.setColor(QPalette.ColorGroup.Disabled, role, qcolor('disabled'))
    return result


def outlined():
    """The palette of fields and check boxes. Fusion draws their outline as a darker window color, which nobody sees on a
    dark window."""
    from PySide6.QtGui import QPalette

    result = palette()
    result.setColor(QPalette.ColorRole.Window, qcolor('disabled').lighter(140))
    return result


def contrast(first, second):
    """The contrast ratio of two colors after WCAG 2."""
    def luminance(value):
        parts = [int(value[position:position + 2], 16) / 255 for position in (1, 3, 5)]
        red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)
