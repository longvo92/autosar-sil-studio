"""The verdict bar: always a word and an icon, never a color alone."""
from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy

from studio.icons import pixmap


# state: (background, foreground, icon)
STYLES = {
    'PASS': ('#e2f0da', '#2a620f', 'ok'),
    'UNCHANGED': ('#e2f0da', '#2a620f', 'ok'),
    'FAIL': ('#fbe0dc', '#a3201a', 'bad'),
    'CHANGED': ('#fbe0dc', '#a3201a', 'bad'),
    'ERROR': ('#fbe0dc', '#a3201a', 'bad'),
    'NOT CHECKED': ('#fdefc3', '#6e4a00', 'unchecked'),
    'OUTDATED': ('#dededb', '#484845', 'outdated'),
    'STOPPED': ('#dededb', '#484845', 'stop'),
    'RUNNING': ('#dcebf6', '#00497a', 'running'),
    'NOT RUN': ('#ececea', '#484845', 'idle'),
    'NO PROJECT': ('#ececea', '#484845', 'idle'),
}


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


class VerdictBar(QFrame):
    go_to_first = Signal()
    show_assumptions = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('verdictBar')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.icon = QLabel()
        self.word = QLabel()
        font = self.word.font()
        font.setPointSize(13)
        font.setBold(True)
        self.word.setFont(font)
        self.scenario = QLabel()
        bold = self.scenario.font()
        bold.setBold(True)
        self.scenario.setFont(bold)
        self.sentence = ElidedLabel()
        self.go_button = QPushButton()
        self.go_button.clicked.connect(self.go_to_first.emit)
        self.assumptions_button = QPushButton()
        self.assumptions_button.clicked.connect(self.show_assumptions.emit)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 8, 4)
        layout.setSpacing(10)
        layout.addWidget(self.icon)
        layout.addWidget(self.word)
        layout.addWidget(self.scenario)
        layout.addWidget(self.sentence, 1)
        layout.addWidget(self.go_button)
        layout.addWidget(self.assumptions_button)
        self.state = 'NO PROJECT'
        self.show_state('NO PROJECT')

    def show_state(self, state, scenario='', sentence='', go=None, assumptions=None):
        """go is the text of the jump button; assumptions is their number."""
        self.state = state
        background, foreground, name = STYLES[state]
        self.setStyleSheet(f'#verdictBar {{ background: {background}; border-bottom: 1px solid #c4c4c0; }} '
                           f'#verdictBar QLabel {{ color: {foreground}; }}')
        self.icon.setPixmap(pixmap(name, foreground, 24))
        self.word.setText(state)
        self.scenario.setText(scenario)
        self.sentence.set_text(sentence)
        self.go_button.setVisible(go is not None)
        self.go_button.setText(go or '')
        self.assumptions_button.setVisible(assumptions is not None)
        if assumptions is not None:
            self.assumptions_button.setText(f'{assumptions} assumption{"" if assumptions == 1 else "s"}')
            self.assumptions_button.setToolTip('What this verdict assumes and the scenario did not set')
