"""Every color of the window by what it means, for a light and a dark look. No other module names a color.

Widgets take a tone (see set_tone) instead of a style sheet of their own, and items of lists take the name of a color, so
that the look can change while the window is open.
"""
from PySide6.QtGui import QColor, QFont, QFontInfo


LIGHT = {
    # Surfaces, from the back to the front: the window, a panel (base), what stands out on it (button), the pointed one
    # (hover). A field is a place to type or a plot.
    'window': '#e6eaf0', 'base': '#ffffff', 'field': '#f6f8fb', 'alternate': '#f6f8fb', 'button': '#edf0f5',
    'hover': '#dfe5ed', 'title': '#edf0f5', 'line': '#d3dae3', 'frame': '#74808f',
    'text': '#161b22', 'soft': '#525d6b', 'disabled': '#8b95a2',
    'accent': '#1a5fc4', 'accent_text': '#ffffff', 'accent_hover': '#144c9e', 'selected': '#d3e3fb',
    'selected_text': '#161b22', 'white': '#ffffff',
    # States: the text, and the surface behind it.
    'bad': '#b91c26', 'bad_back': '#fde4e4', 'warn': '#7a5200', 'warn_back': '#fdf0cc', 'change': '#a63c06',
    'change_back': '#fde8d8', 'ok': '#1a6b35', 'ok_back': '#dcf3e2', 'busy': '#154f9e', 'busy_back': '#dfeafb',
    'old': '#4b5563', 'old_back': '#e3e7ed', 'idle': '#4b5563', 'idle_back': '#e3e7ed',
    # The table of a test case.
    'held': '#717b88', 'cell_problem': '#ffdcd9', 'cell_failed': '#f9c0bb', 'cell_set': '#eff5fd',
    'cell_expect': '#fdf8e8', 'set': '#1a56ab', 'expect': '#7a5200',
    # The drawing of the connections.
    'box': '#edf0f5', 'box_center': '#e2ebfa', 'box_line': '#7d8998', 'box_mark': '#1a5fc4',
    # The header, dark in both looks, with what stands on it.
    'header': '#122139', 'header_text': '#f2f6fc', 'header_soft': '#b4c2d8', 'header_button': '#21334e',
    'header_hover': '#2c4060', 'header_line': '#66799a',
    # The scope. A lane with one signal says by its color whether the value is right: trace where nothing differs, wrong
    # and changed where it does, with the value that was wanted or that the baseline has beside it. A lane with several
    # signals takes the numbered colors to tell them apart.
    'axis': '#525d6b', 'trace': '#0f6cb0', 'wrong': '#d3202c', 'changed': '#b84a08', 'wanted': '#14181f',
    'baseline': '#7a3ad1', 'checked': '#2f9150', 'cursor': '#161b22', 'cursor_b': '#0a7a3d', 'shade_step': '#1a9c86',
    'shade_bad': '#d3202c', 'shade_change': '#c2500c', 'shade_window': '#3c6ebe', 'shade_held': '#b98400',
    'shade_warmup': '#787873', 'shade_invalid': '#aa0096',
    'lane0': '#0f6cb0', 'lane1': '#00727a', 'lane2': '#8a2d7c', 'lane3': '#4f6d00', 'lane4': '#17714f',
    'lane5': '#4d6480', 'lane6': '#3a46b0', 'lane7': '#5b5b57',
}
DARK = {
    'window': '#0e1116', 'base': '#171b22', 'field': '#0e1116', 'alternate': '#1b2028', 'button': '#232a35',
    'hover': '#303947', 'title': '#212731', 'line': '#2e3744', 'frame': '#718093',
    'text': '#e8ecf2', 'soft': '#a3afbf', 'disabled': '#697587',
    'accent': '#5b9dff', 'accent_text': '#07152b', 'accent_hover': '#82b4ff', 'selected': '#1f3a63',
    'selected_text': '#ffffff', 'white': '#ffffff',
    'bad': '#ff7b7b', 'bad_back': '#3a1a20', 'warn': '#f0c869', 'warn_back': '#372b10', 'change': '#ffa666',
    'change_back': '#3d2413', 'ok': '#5fd08a', 'ok_back': '#14301f', 'busy': '#8dbcff', 'busy_back': '#182c4a',
    'old': '#bcc6d3', 'old_back': '#2a313c', 'idle': '#bcc6d3', 'idle_back': '#2a313c',
    'held': '#8591a1', 'cell_problem': '#54252a', 'cell_failed': '#6b2c33', 'cell_set': '#152033',
    'cell_expect': '#26221a', 'set': '#8dbcff', 'expect': '#f0c869',
    'box': '#212731', 'box_center': '#1c2c47', 'box_line': '#6b788a', 'box_mark': '#5b9dff',
    'header': '#0a1426', 'header_text': '#e8ecf2', 'header_soft': '#a9b7cd', 'header_button': '#182741',
    'header_hover': '#233552', 'header_line': '#566a8c',
    'axis': '#a3afbf', 'trace': '#6fd3ff', 'wrong': '#ff6b6b', 'changed': '#ff9f5a', 'wanted': '#ffd34d',
    'baseline': '#c79bff', 'checked': '#3f9d63', 'cursor': '#ffffff', 'cursor_b': '#6fdc9b', 'shade_step': '#45c9b0',
    'shade_bad': '#ff6b6b', 'shade_change': '#ff9f5a', 'shade_window': '#6a9cf0', 'shade_held': '#e0a82e',
    'shade_warmup': '#a0a09a', 'shade_invalid': '#f06ae0',
    'lane0': '#6bb8e8', 'lane1': '#4fd0d6', 'lane2': '#d695d0', 'lane3': '#b5cf5a', 'lane4': '#6cc9a2',
    'lane5': '#a9bfdc', 'lane6': '#a3abf5', 'lane7': '#b9b9b3',
}
THEMES = {'light': LIGHT, 'dark': DARK}
LANES = 8
# The sizes of text in points, and the distances between and inside things in pixels. Nothing uses another one.
TEXT, HEADING, TITLE, CARD, HERO = 9, 10, 12, 14, 17
# What stands for itself, such as the name of a signal, its value and the log, is written as in a terminal, a bit smaller
# because its letters are wider. Only fonts that the system has; the last one is the name of any such font.
CODE, CODE_FONTS = 8.5, ('Cascadia Mono', 'Consolas', 'monospace')
CODE_FAMILIES = ', '.join(f"'{name}'" for name in CODE_FONTS)
STRONG = QFont.Weight.DemiBold
TIGHT, GAP, SPACE, WIDE = 4, 8, 12, 24
# What the user can choose; system follows Windows.
CHOICES = ('system', 'light', 'dark')
# Texts that tell something by their color, next to their words.
TONES = ('soft', 'bad', 'warn', 'ok', 'text', 'old', 'busy', 'idle', 'change', 'wanted', 'baseline')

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


def code_font(size=CODE, strong=False):
    font = QFont(CODE_FONTS)
    font.setStyleHint(QFont.StyleHint.Monospace)
    font.setPointSizeF(size)
    font.setWeight(STRONG if strong else QFont.Weight.Normal)
    return font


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


_images = None


def image(name, role):
    """A small picture for the style sheet, which takes files only; drawn once for every color."""
    from PySide6.QtCore import QTemporaryDir
    from studio.icons import pixmap

    global _images
    if _images is None:
        _images = QTemporaryDir()
    path = f'{_images.path()}/{name}-{color(role)[1:]}.png'
    pixmap(name, role, 48).save(path)
    return path.replace('\\', '/')


def style_sheet():
    """The look of every control. The palette gives the colors to what the sheet does not name."""
    tones = '\n'.join(f'QLabel[tone="{tone}"] {{ color: {color(tone)}; }}' for tone in TONES)
    states = '\n'.join(
        f'QLabel[badge="{state}"] {{ color: {color(state)}; background: {color(state + "_back")}; font-weight: 600; '
        'border-radius: 6px; }' for state in ('bad', 'change'))
    c = {name: color(name) for name in THEMES[_current]}
    # The one that the system takes: a style sheet does not know that 'monospace' stands for another font.
    code = QFontInfo(code_font()).family()
    return f'''{tones}
{states}
QLabel[strong="true"] {{ font-weight: 600; }}
QFrame[rule="true"] {{ color: {c['line']}; }}
QFrame[card="true"] {{ background: {c['field']}; border-radius: 8px; }}
QFrame[card="true"] QLabel[strong="true"] {{ font-size: {CARD}pt; font-family: '{code}'; }}
QLabel[drop="true"] {{ border: 2px dashed {c['frame']}; border-radius: 10px; color: {c['soft']};
    background: {c['base']}; font-size: {HEADING}pt; }}
QLabel#toolbarScenario {{ color: {c['soft']}; }}

QDialog, QMessageBox {{ background: {c['base']}; }}
QDialog[popup="true"] {{ border: 1px solid {c['frame']}; }}
QWidget[panel="true"] {{ background: {c['base']}; border-radius: 10px; }}
QMainWindow::separator {{ background: {c['window']}; width: {GAP}px; height: {GAP}px; }}
QMainWindow::separator:hover {{ background: {c['accent']}; }}
QSplitter::handle {{ background: {c['window']}; }}
QSplitter::handle:hover {{ background: {c['accent']}; }}
QDockWidget {{ font-weight: 600; color: {c['soft']}; }}
QDockWidget::title {{ background: {c['window']}; padding: 4px 8px; text-align: left; }}

QToolBar {{ background: {c['window']}; border: 0; padding: 0; spacing: 4px; }}
QToolBar#toolbar {{ background: {c['header']}; border-radius: 10px; padding: 0 {GAP}px; }}
QToolBar#toolbar QToolButton {{ background: transparent; color: {c['header_text']}; }}
QToolBar#toolbar QToolButton:hover {{ background: {c['header_hover']}; }}
QToolBar#toolbar QToolButton:focus {{ border-color: {c['header_soft']}; }}
QToolBar#toolbar QToolButton:disabled {{ color: {c['header_line']}; }}
QToolBar#toolbar QLabel {{ color: {c['header_soft']}; background: transparent; }}
QToolBar#toolbar QLabel#brand {{ color: {c['header_text']}; font-weight: 700; font-size: {TITLE}pt; }}
QStatusBar {{ background: {c['window']}; color: {c['soft']}; }}
QStatusBar::item {{ border: 0; }}
QStatusBar QLabel {{ color: {c['soft']}; padding: 0 {GAP}px; }}

QPushButton, QToolButton {{ background: {c['button']}; color: {c['text']}; border: 1px solid transparent;
    border-radius: 6px; padding: 5px 12px; }}
QToolButton {{ padding: 5px 9px; }}
QPushButton[compact="true"] {{ padding: 5px 9px; }}
QToolButton[compact="true"] {{ padding: 5px 6px; }}
QToolButton[autoRaise="true"] {{ background: transparent; }}
QPushButton:hover, QToolButton:hover {{ background: {c['hover']}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {c['line']}; }}
QPushButton:checked, QToolButton:checked {{ background: {c['selected']}; color: {c['selected_text']}; }}
QPushButton:focus, QToolButton:focus {{ border-color: {c['accent']}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {c['disabled']}; }}
QToolButton::menu-button {{ border: 0; border-left: 1px solid {c['line']}; width: 18px; }}
QToolButton::menu-arrow {{ image: url("{image('down', 'soft')}"); width: 12px; height: 12px; }}
QToolButton[popupMode="1"] {{ padding-right: 24px; }}
QToolButton::menu-indicator {{ image: none; }}
QPushButton[commandbox="true"] {{ background: {c['header_button']}; color: {c['header_soft']};
    border-color: {c['header_line']}; }}
QPushButton[commandbox="true"]:hover {{ background: {c['header_hover']}; color: {c['header_text']}; }}
QPushButton[primary="true"], QToolButton[primary="true"], QPushButton:default {{ background: {c['accent']};
    color: {c['accent_text']}; font-weight: 600; }}
QPushButton[primary="true"]:hover, QToolButton[primary="true"]:hover, QPushButton:default:hover {{
    background: {c['accent_hover']}; }}
QToolBar#toolbar QToolButton[primary="true"] {{ background: {c['accent']}; color: {c['accent_text']}; }}
QToolBar#toolbar QToolButton[primary="true"]:hover {{ background: {c['accent_hover']}; }}
QToolBar#toolbar QToolButton[primary="true"]:disabled {{ background: {c['header_button']}; color: {c['header_soft']}; }}
QToolBar#toolbar QToolButton[primary="true"][popupMode="1"] {{ padding-right: 24px; }}
QPushButton[primary="true"]:focus, QPushButton:default:focus {{ border: 2px solid {c['text']}; }}
QPushButton[primary="true"]:disabled, QToolButton[primary="true"]:disabled, QPushButton:default:disabled {{
    background: {c['button']}; color: {c['disabled']}; }}
QToolButton[segment="true"] {{ background: transparent; color: {c['soft']}; border: 0; border-radius: 0;
    border-bottom: 2px solid transparent; padding: 5px 14px; }}
QToolButton[segment="true"]:hover {{ color: {c['text']}; background: {c['button']}; }}
QToolButton[segment="true"]:checked {{ background: transparent; color: {c['accent']}; font-weight: 600;
    border-bottom-color: {c['accent']}; }}
QToolButton[segment="true"]:disabled {{ color: {c['disabled']}; }}
QToolButton[segment="true"]:focus {{ background: {c['button']}; }}

QLineEdit, QComboBox, QAbstractSpinBox {{ background: {c['field']}; color: {c['text']}; border: 1px solid {c['frame']};
    border-radius: 6px; padding: 4px 8px; selection-background-color: {c['selected']};
    selection-color: {c['selected_text']}; }}
QPlainTextEdit, QTextEdit, QTextBrowser {{ background: {c['field']}; color: {c['text']}; border: 1px solid {c['line']};
    border-radius: 6px; padding: 4px; selection-background-color: {c['selected']};
    selection-color: {c['selected_text']}; }}
QTextBrowser[plain="true"] {{ background: {c['base']}; border: 0; }}
QPlainTextEdit[entry="true"], QTextEdit[entry="true"] {{ border-color: {c['frame']}; }}
QLineEdit:hover, QComboBox:hover {{ border-color: {c['soft']}; }}
QLineEdit:focus, QComboBox:focus, QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {c['accent']}; }}
QLineEdit:disabled, QComboBox:disabled, QPlainTextEdit:disabled {{ color: {c['disabled']}; border-color: {c['line']}; }}
QLineEdit > QToolButton {{ background: transparent; padding: 0; border: 0; }}
QAbstractItemView QLineEdit {{ border-radius: 0; padding: 0 3px; }}
QComboBox::drop-down {{ border: 0; width: 22px; }}
QComboBox::down-arrow {{ image: url("{image('down', 'soft')}"); width: 12px; height: 12px; }}
QComboBox QAbstractItemView {{ background: {c['button']}; border: 1px solid {c['line']}; outline: 0; }}

QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox:disabled {{ color: {c['disabled']}; }}
QCheckBox::indicator, QAbstractItemView::indicator, QMenu::indicator {{ width: 14px; height: 14px;
    border: 1px solid {c['frame']}; border-radius: 4px; background: {c['field']}; }}
QCheckBox::indicator:hover, QAbstractItemView::indicator:hover {{ border-color: {c['accent']}; }}
QCheckBox::indicator:checked, QAbstractItemView::indicator:checked, QMenu::indicator:checked {{
    background: {c['accent']}; border-color: {c['accent']}; image: url("{image('check', 'accent_text')}"); }}
QAbstractItemView::indicator:indeterminate {{ border-color: {c['accent']}; image: url("{image('dash', 'accent')}"); }}
QCheckBox::indicator:disabled {{ border-color: {c['line']}; }}
QCheckBox:focus {{ color: {c['accent']}; }}

QMenu {{ background: {c['button']}; border: 1px solid {c['line']}; padding: 5px; }}
QMenu::item {{ padding: 6px 28px 6px 10px; border-radius: 5px; }}
QMenu::item:selected {{ background: {c['selected']}; color: {c['selected_text']}; }}
QMenu::item:disabled {{ color: {c['disabled']}; background: transparent; }}
QMenu::icon {{ padding-left: 8px; }}
QMenu::indicator {{ margin-left: 8px; }}
QMenu::separator {{ height: 1px; background: {c['line']}; margin: 5px 8px; }}
QMenu::right-arrow {{ image: url("{image('right', 'soft')}"); width: 12px; height: 12px; margin-right: 6px; }}
QToolTip {{ color: {c['text']}; background: {c['button']}; border: 1px solid {c['frame']}; padding: 4px 6px; }}

QAbstractItemView {{ background: {c['base']}; border: 0; outline: 0; gridline-color: {c['line']};
    alternate-background-color: {c['alternate']}; selection-background-color: {c['selected']};
    selection-color: {c['selected_text']}; }}
QTableView {{ border: 1px solid {c['line']}; border-radius: 6px; }}
QTreeView::item, QListView::item {{ min-height: 22px; border: 0; }}
QTreeView::item:hover:!selected, QListView::item:hover:!selected {{ background: {c['button']}; }}
QTreeView::item:selected, QListView::item:selected {{ background: {c['selected']}; color: {c['selected_text']}; }}
QTreeView::branch {{ background: {c['base']}; }}
QTreeView::branch:selected {{ background: {c['selected']}; }}
QTreeView::branch:has-children:closed {{ image: url("{image('right', 'soft')}"); }}
QTreeView::branch:has-children:open {{ image: url("{image('down', 'soft')}"); }}
QHeaderView {{ background: {c['base']}; border: 0; }}
QHeaderView::section {{ background: {c['base']}; color: {c['soft']}; border: 0; border-bottom: 1px solid {c['line']};
    padding: 5px 6px; font-weight: 600; }}
QTableCornerButton::section {{ background: {c['base']}; border: 0; border-bottom: 1px solid {c['line']}; }}

QTabBar {{ background: transparent; qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; color: {c['soft']}; border: 0; border-radius: 6px; padding: 6px 16px;
    margin: 0 2px 4px 0; }}
QTabBar::tab:hover {{ color: {c['text']}; background: {c['button']}; }}
QTabBar::tab:selected {{ background: {c['hover']}; color: {c['text']}; font-weight: 600; }}
QTabWidget::pane {{ border: 0; }}

QScrollArea {{ border: 0; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 12px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 12px; margin: 0; }}
QScrollBar::handle {{ background: {c['disabled']}; border-radius: 4px; margin: 2px; }}
QScrollBar::handle:vertical {{ min-height: 28px; }}
QScrollBar::handle:horizontal {{ min-width: 28px; }}
QScrollBar::handle:hover {{ background: {c['frame']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QAbstractScrollArea::corner {{ background: transparent; }}

QProgressBar {{ background: {c['field']}; border: 0; border-radius: 4px; text-align: center; color: {c['text']}; }}
QProgressBar::chunk {{ background: {c['accent']}; border-radius: 4px; }}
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


def contrast(first, second):
    """The contrast ratio of two colors after WCAG 2."""
    def luminance(value):
        parts = [int(value[position:position + 2], 16) / 255 for position in (1, 3, 5)]
        red, green, blue = (part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts)
        return 0.2126 * red + 0.7152 * green + 0.0722 * blue

    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)
