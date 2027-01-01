"""The verdict bar: always a word and an icon, never a color alone."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout

from sil_scenarios import group_assumptions, inputs_without_data
from studio import theme
from studio.icons import pixmap


# state: (tone, icon); the theme has a color and one with _back for the surface of every tone.
STYLES = {
    'PASS': ('ok', 'ok'),
    'UNCHANGED': ('ok', 'ok'),
    'FAIL': ('bad', 'bad'),
    'CHANGED': ('bad', 'bad'),
    'ERROR': ('bad', 'bad'),
    'NOT CHECKED': ('warn', 'unchecked'),
    'OUTDATED': ('old', 'outdated'),
    'STOPPED': ('old', 'stop'),
    'RUNNING': ('busy', 'running'),
    'NOT RUN': ('idle', 'idle'),
    'NO PROJECT': ('idle', 'idle'),
    'PLOT ONLY': ('idle', 'idle'),
}
# The verdicts that say how a comparison ended; plot only, a display mode, presents none of them.
COMPARED = ('PASS', 'UNCHANGED', 'FAIL', 'CHANGED')
PLOT_ONLY = 'PLOT ONLY'
PLOT_SENTENCE = 'Display mode: the comparison is hidden. The result of the engine is unchanged.'


class ElidedLabel(QLabel):
    """One line of text that is cut with an ellipsis instead of widening the window; the tooltip holds all of it."""

    def __init__(self, parent=None, mode=Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self.mode = mode
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.full = ''

    def set_text(self, text):
        self.full = text
        self.setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self):
        return QSize(40, super().minimumSizeHint().height())

    def paintEvent(self, _):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.full, self.mode, self.width())
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


def hold_width(label, widest):
    """Give a label the room of the widest text that it will show, so that nothing beside it moves with its text."""
    if label.property('widest') != widest:
        label.setProperty('widest', widest)
        shown = label.text()
        label.setMinimumWidth(0)
        label.setText(widest)
        # The digits differ by a pixel.
        label.setMinimumWidth(label.sizeHint().width() + 4)
        label.setText(shown)


# The width that a long name of a scenario or of a folder takes at most.
NAME_WIDTH = 420


class VerdictBar(QFrame):
    # The button that offers the next step was clicked.
    acted = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('verdictBar')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.icon = QLabel()
        self.word = QLabel()
        font = self.word.font()
        font.setPointSize(theme.TITLE)
        font.setWeight(theme.STRONG)
        self.word.setFont(font)
        self.scenario = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        # As wide as its name; with the policy of an elided label the layout would give it no room at all.
        self.scenario.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        bold = self.scenario.font()
        bold.setWeight(theme.STRONG)
        self.scenario.setFont(bold)
        self.sentence = ElidedLabel()
        self.action_button = QPushButton()
        self.action_button.clicked.connect(self.acted.emit)
        self.assumptions_button = QPushButton()
        self.log_button = QPushButton('Log')
        for button in (self.assumptions_button, self.log_button):
            button.setCheckable(True)
            button.setAutoDefault(False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(self.word)
        head.addWidget(self.scenario)
        head.addStretch(1)
        # The window adds the line of the signal that differs.
        texts = self.texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addLayout(head)
        texts.addWidget(self.sentence)
        layout.addWidget(self.icon)
        layout.addLayout(texts, 1)
        layout.addWidget(self.action_button)
        layout.addWidget(self.assumptions_button)
        layout.addWidget(self.log_button)
        self.state = 'NO PROJECT'
        self.show_state('NO PROJECT')

    def show_state(self, state, scenario='', sentence='', action=None, assumptions=None, tip=None):
        """action is (text, tooltip) of the button for the next step, assumptions their lines and tip what the
        tooltip of the sentence holds beyond the sentence."""
        self.state = state
        self.renew()
        self.word.setText(state)
        self.scenario.set_text(scenario)
        self.scenario.setFixedWidth(min(self.scenario.fontMetrics().horizontalAdvance(scenario) + 2, NAME_WIDTH))
        self.sentence.set_text(sentence)
        if tip:
            self.sentence.setToolTip(tip)
        self.set_action(action)
        self.assumptions_button.setVisible(assumptions is not None)
        if assumptions is not None:
            groups = group_assumptions(assumptions)
            text = f'{len(assumptions)} assumption{"" if len(assumptions) == 1 else "s"}'
            # The one that most often makes a verdict worthless.
            silent = inputs_without_data(assumptions)
            if silent:
                text += f', {silent} without data'
            self.assumptions_button.setText(text)
            self.assumptions_button.setToolTip('\n'.join([
                'What this verdict assumes and the scenario did not set',
                *(f'{len(lines)}  {title}' for _, title, lines in groups)]))

    def renew(self):
        """Take the colors of the state from the theme."""
        tone, name = STYLES[self.state]
        self.setStyleSheet(f'#verdictBar {{ background: {theme.color("base")}; border-radius: 10px; '
                           f'border-left: 5px solid {theme.color(tone)}; }}')
        theme.set_tone(self.word, tone)
        self.icon.setPixmap(pixmap(name, tone, 28))

    def set_action(self, action):
        self.action_button.setVisible(action is not None)
        text, tip = action or ('', '')
        self.action_button.setText(self.action_button.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle,
                                                                              2 * NAME_WIDTH))
        self.action_button.setToolTip(tip)
