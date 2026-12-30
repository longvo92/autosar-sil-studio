"""The line at the lower edge: what the window does, what the next run does, the totals of the tests, the panels that
can be opened and the time that the cursor is at."""
import re

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QStatusBar, QToolButton

from studio.verdict import ElidedLabel, hold_width


class StatusLine(QStatusBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeGripEnabled(False)
        self.state, self.run, self.cursor = QLabel(), QLabel(), QLabel()
        # Cut rather than widen the window.
        self.next = ElidedLabel(mode=Qt.TextElideMode.ElideRight)
        self.totals = QLabel()
        self.addWidget(self.state)
        self.addWidget(self.run)
        self.addWidget(self.next, 1)
        self.addPermanentWidget(self.totals)
        self.buttons = {}
        self.addPermanentWidget(self.cursor)

    def add_panel_button(self, name, action):
        """A button that opens a panel of the bottom area, before the cursor."""
        button = self.buttons[name] = QToolButton()
        button.setAutoRaise(True)
        button.setText(action.text())
        button.setToolTip(action.toolTip())
        button.clicked.connect(lambda: action.trigger())
        self.removeWidget(self.cursor)
        self.addPermanentWidget(button)
        self.addPermanentWidget(self.cursor)
        self.cursor.show()
        return button

    def show_next(self, text, tip=''):
        self.next.set_text(text)
        self.next.setToolTip(tip or text)

    def show_totals(self, counts, failed='failed'):
        """counts are (passed, failed, not checked, outdated) tests; nothing is said about what there is none of. failed
        is the word for the second count."""
        parts = [f'{mark}{count} {word}' for count, mark, word in zip(
            counts, ('\u2713 ', '\u2717 ', '', ''), ('passed', failed, 'not checked', 'outdated')) if count]
        self.totals.setText('  \u00b7  '.join(parts))
        self.totals.setVisible(bool(parts))

    def show_status(self, state, run=None, tick=0):
        """state is the verdict or what runs; run is the shown result, if there is one."""
        self.state.setText(state)
        if run is None:
            self.run.setText('')
            self.cursor.setText('')
            return
        self.run.setText(f'Step {run.tick_ms} ms  \u00b7  Duration {run.duration_ms} ms  \u00b7  {run.ticks} ticks')
        tick, last = min(tick, run.ticks - 1), run.ticks - 1
        text = 'Cursor {} ms  \u00b7  Tick {}'
        # As wide as the last tick needs, or every move of the cursor would push the whole line aside.
        widest = [re.sub(r'\d', '8', str(number)) for number in (run.time_ms(last), last)]
        hold_width(self.cursor, text.format(*widest))
        self.cursor.setText(text.format(run.time_ms(tick), tick))
