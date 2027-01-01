"""The second line of the verdict: one signal that differs, its values at the cursor and a walk through its differing
ticks. It says where the difference is apart from where the cursor is.
"""
import numpy as np
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton

from studio import theme
from studio.icons import set_icon
from studio.model import CHANGE, MISMATCH, number_text, spans
from studio.values import converted, enum_text
from studio.verdict import ElidedLabel, hold_width


MISSING = '\u2014'


def marked(run, column):
    """Every tick in which a column differs from its expected value or from the baseline, sorted."""
    return np.union1d(run.marked_ticks(column, MISMATCH), run.marked_ticks(column, CHANGE)).astype(np.int64)


def next_tick(ticks, cursor, way):
    """The differing tick after (1) or before (-1) the cursor; at the end the walk starts over."""
    if way > 0:
        position = int(np.searchsorted(ticks, cursor, side='right'))
    else:
        position = int(np.searchsorted(ticks, cursor, side='left')) - 1
    return int(ticks[position % len(ticks)])


def interval_text(run, ticks):
    runs = spans(ticks)
    text = f'{run.time_ms(int(ticks[0]))} ms' if len(ticks) == 1 else \
        f'{run.time_ms(int(ticks[0]))}\u2013{run.time_ms(int(ticks[-1]))} ms'
    return f'{text}, {len(runs)} spans' if len(runs) > 1 else text


def kinds_at(run, column, tick):
    """The kinds of difference that the strip speaks of at a tick: those of the tick, the mismatch first, or, on a tick
    without one, every kind that the column has."""
    here = tuple(kind for kind in (MISMATCH, CHANGE) if tick in run.marked_ticks(column, kind))
    return here[:1] if here else tuple(kind for kind in (MISMATCH, CHANGE) if len(run.marked_ticks(column, kind)))


def difference_values(run, column, tick, physical):
    """(actual, name of what was wanted, wanted, delta) as texts at a tick; a dash for what there is not."""
    sample = run.sample(column, tick)
    value = sample.physical if physical else sample.raw
    unit = f' {column.unit}' if column.unit and physical else ''
    actual = MISSING if value is None else enum_text(column, value) + unit
    changed = kinds_at(run, column, tick) == (CHANGE,)
    limits = '' if changed else run.limit_text(column, tick, physical)
    if changed:
        name, other = 'Baseline', converted(column, sample.baseline, physical)
    else:
        name, other = 'Expected', converted(column, sample.expected, physical)
    wanted = enum_text(column, other)
    if not changed:
        wanted = run.wanted_text(column, tick, wanted, physical, unit)
    elif wanted:
        wanted += unit
    delta = MISSING
    differs = tick in run.marked_ticks(column, MISMATCH) or changed
    if differs and not limits and value is not None and other is not None and not column.enum:
        delta = f'{"+" if value > other else ""}{number_text(value - other, 6)}{unit}'
    return actual, name, wanted or MISSING, delta


class FailureStrip(QFrame):
    # A differing tick was asked for: the column key and the tick.
    visited = Signal(str, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName('failureStrip')
        self.setProperty('kind', 'bad')
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.run_data, self.column, self.tick = None, None, 0
        # Said by the verdict and by the names of the values, so it has no place of its own.
        self.word = QLabel(self)
        self.word.hide()
        self.signal = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.signal.setFont(theme.code_font(strong=True))
        self.values = ElidedLabel()
        # Digits of one width, and room for the longest value so far, so that the texts stand still while the cursor moves.
        self.values.setFont(theme.code_font())
        self._room, self._room_for = [0, 0, 0], None
        self.location = ElidedLabel()
        self.location.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.previous, self.later = (self._button(arrow, way, text) for arrow, way, text in (
            ('left', -1, 'Previous differing sample'), ('right', 1, 'Next differing sample')))
        self.count = QLabel()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACE)
        layout.addWidget(self.signal, 1)
        layout.addWidget(self.values, 3)
        layout.addWidget(self.location, 2)
        layout.addWidget(self.previous)
        layout.addWidget(self.count)
        layout.addWidget(self.later)
        self.hide()

    def _button(self, arrow, way, text):
        button = set_icon(QToolButton(), arrow, 'text')
        button.setToolTip(text)
        button.setAccessibleName(text)
        button.clicked.connect(lambda: self.walk(way))
        return button

    def show_column(self, run, column, tick=0, physical=True, origin=None):
        """Show a column that differs at a cursor tick; None hides the strip. origin says in which
        component the difference starts, if that is known."""
        self.run_data, self.column, self.tick = run, column, tick
        ticks = marked(run, column) if run is not None and column is not None else ()
        if not len(ticks):
            self.column = None
            self.hide()
            return
        tick = min(tick, run.ticks - 1)
        kinds = kinds_at(run, column, tick)
        kind = 'bad' if MISMATCH in kinds else 'change'
        if self.property('kind') != kind:
            self.setProperty('kind', kind)
            self.style().unpolish(self)
            self.style().polish(self)
        if self._room_for != (id(run), column.key, physical):
            self._room, self._room_for = [0, 0, 0], (id(run), column.key, physical)
        self.word.setText(' / '.join('MISMATCH' if found == MISMATCH else 'CHANGE' for found in kinds))
        theme.set_tone(self.word, kind, bold=True)
        self.signal.set_text(column.label)
        here = np.flatnonzero(ticks == tick)
        actual, name, wanted, delta = difference_values(run, column, tick, physical)
        self._room = [max(room, len(text)) for room, text in zip(self._room, (actual, name, wanted))]
        actual, name, wanted = (text.ljust(room) for room, text in zip(self._room, (actual, name, wanted)))
        self.values.set_text(f'Actual {actual}    {name} {wanted}    \u0394 {delta}')
        starts = f'{origin}, ' if origin else ''
        if len(here):
            self.location.set_text(f'{starts}{run.time_ms(tick)} ms')
        else:
            self.location.set_text(f'{starts}differs {interval_text(run, ticks)}; cursor at {run.time_ms(tick)} ms')
        hold_width(self.count, f'{len(ticks)} / {len(ticks)}' if len(ticks) > 9 else f'{MISSING} / {len(ticks)}')
        self.count.setText(f'{int(here[0]) + 1 if len(here) else MISSING} / {len(ticks)}')
        self.show()

    def walk(self, way):
        if self.column is not None:
            self.visited.emit(self.column.key, next_tick(marked(self.run_data, self.column), self.tick, way))
