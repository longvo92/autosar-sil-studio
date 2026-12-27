"""The line at the lower edge: what the window does, and the time that the cursor is at."""
from PySide6.QtWidgets import QLabel, QStatusBar


class StatusLine(QStatusBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeGripEnabled(False)
        self.state, self.run, self.cursor = QLabel(), QLabel(), QLabel()
        self.addWidget(self.state)
        self.addWidget(self.run, 1)
        self.addPermanentWidget(self.cursor)

    def show_status(self, state, run=None, tick=0):
        """state is the verdict or what runs; run is the shown result, if there is one."""
        self.state.setText(state)
        if run is None:
            self.run.setText('')
            self.cursor.setText('')
            return
        self.run.setText(f'Step {run.tick_ms} ms  \u00b7  Duration {run.duration_ms} ms  \u00b7  {run.ticks} ticks')
        tick = min(tick, run.ticks - 1)
        self.cursor.setText(f'Cursor {run.time_ms(tick)} ms  \u00b7  Tick {tick}')
