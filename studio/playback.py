"""Walking through the loaded result in time: play and pause, one tick at a time and a slider. Nothing runs."""
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSlider, QToolButton, QWidget

from studio import theme
from studio.icons import set_icon

# The time between two steps while it plays, in milliseconds.
INTERVAL = 90
# A long run is played in about so many steps, so that it does not take hours.
STEPS = 600


class Playback(QWidget):
    """It only asks for a tick; whoever owns the cursor moves it and tells with show_tick where it is."""

    seek = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.run_data, self.tick = None, 0
        layout = QHBoxLayout(self)
        layout.setContentsMargins(theme.GAP, theme.TIGHT, theme.GAP, 0)
        layout.setSpacing(2)
        self.previous_button = self._button('left', 'Previous tick', 'One tick back', lambda: self.step(-1))
        self.play_button = self._button('run', 'Play', 'Play through the result, or pause', self.toggle)
        self.next_button = self._button('right', 'Next tick', 'One tick on', lambda: self.step(1))
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName('Time')
        self.slider.setToolTip('Time of cursor A')
        self.slider.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.slider.valueChanged.connect(self.seek.emit)
        self.slider.sliderPressed.connect(self.pause)
        self.label = QLabel()
        self.label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for widget in (self.previous_button, self.play_button, self.next_button):
            layout.addWidget(widget)
        layout.addSpacing(theme.GAP)
        layout.addWidget(self.slider, 1)
        layout.addSpacing(theme.GAP)
        layout.addWidget(self.label)
        self.timer = QTimer(self)
        self.timer.setInterval(INTERVAL)
        self.timer.timeout.connect(self._advance)

    def _button(self, icon_name, text, tip, action):
        button = set_icon(QToolButton(), icon_name, 'text')
        button.setText(text)
        button.setAccessibleName(text)
        button.setToolTip(tip)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        button.setIconSize(QSize(14, 14))
        button.setAutoRaise(True)
        button.clicked.connect(lambda: action())
        return button

    @property
    def playing(self):
        return self.timer.isActive()

    @property
    def last(self):
        return self.run_data.ticks - 1 if self.run_data is not None else 0

    def set_run(self, run):
        """Another result, or none: it does not go on playing."""
        self.pause()
        self.run_data = run
        self.slider.blockSignals(True)
        self.slider.setRange(0, self.last)
        self.slider.blockSignals(False)
        # As wide as its longest text, so that the slider does not move while it plays.
        longest = self._text(self.last)
        self.label.setMinimumWidth(self.label.fontMetrics().horizontalAdvance(longest) + 4)
        self.show_tick(0)

    def _text(self, tick):
        run = self.run_data
        return f'{run.time_ms(tick)} / {run.time_ms(self.last)} ms' if run is not None else ''

    def show_tick(self, tick):
        self.tick = tick
        self.slider.blockSignals(True)
        self.slider.setValue(tick)
        self.slider.blockSignals(False)
        self.label.setText(self._text(tick))

    def step(self, ticks):
        self.pause()
        self.seek.emit(min(max(self.tick + ticks, 0), self.last))

    def toggle(self):
        if self.playing:
            self.pause()
        elif self.last:
            # At the end it starts from the beginning.
            if self.tick >= self.last:
                self.seek.emit(0)
            self.timer.start()
            self._show_state()

    def pause(self):
        if self.playing:
            self.timer.stop()
            self._show_state()

    def _advance(self):
        self.seek.emit(min(self.tick + max(self.run_data.ticks // STEPS, 1), self.last))
        if self.tick >= self.last:
            self.pause()

    def _show_state(self):
        text = 'Pause' if self.playing else 'Play'
        self.play_button.setText(text)
        self.play_button.setAccessibleName(text)
        set_icon(self.play_button, 'pause' if self.playing else 'run', 'text')

    def hideEvent(self, event):
        # Nobody sees the cursor move.
        self.pause()
        super().hideEvent(event)
