"""The inspector: the selected signal at the cursor, who writes it, what that component reads, and Debug here.

What it shows is what Debug here stops at. It names the writing component only: the result does not say which
runnable wrote a value. The values of a tick are those at its end; where the schedule shows that a component read a
signal before it was written, a note says so.
"""
import numpy as np
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

from studio import theme
from studio.icons import set_icon
from studio.model import AFTER, BEFORE, CHANGE, IRVS, MISMATCH, MIXED, UNKNOWN, number_text, read_order
from studio.values import AllValues, FitTable, TickTables, converted, enum_text, fill, keep_low, line
from studio.verdict import ElidedLabel


# The names of the sections, as they are stored.
VALUES, TICK = 'values', 'tick'
MISSING = '\u2014'
MARKS = {MISMATCH: ('Differs from expected', 'bad'),
         CHANGE: ('Differs from baseline', 'change')}
TITLE_COLOR = 'title'
CHANGED = '\u2022'
END_OF_TICK = ('The value at the end of this tick. A note below the list says when the component cannot have read this '
               'one.')
CHANGED_TIP = 'A dot marks a value that changed in this tick'
TICK_BEFORE = 'The value at the end of the tick before'
# What follows the name of the component whose values it is about.
NOTE_BEFORE = 'read before it was written: used the tick before'
NOTE_FIRST = 'read before it was written: used the initial value'
NOTE_MIXED = 'mixed order: the value used depends on the runnable'
NOTE_SERVED = 'order not known: reader or writer also ran as a server'
# The most readers that are named in the line of readers.
NAMED_READERS = 6
# How the list of inputs and an open section share the height.
LIST_SHARE, OPEN_SHARE = 1000, 2000
LEAST_HEIGHT = 600


def once(groups):
    """The columns of {reader: [column, ...]}, each of them once."""
    return list(dict.fromkeys(column for columns in groups.values() for column in columns))


def left_out(run, instance):
    """The end of the title of a list of inputs: how many are connected to the component but not read by its code."""
    count = len(run.unread(instance))
    return f' ({count} more connected, not read)' if count else ''


def same(first, second):
    # A NaN that stays a NaN has not changed.
    return first == second or (first != first and second != second)


class Card(QFrame):
    """One value with what it is above it."""

    def __init__(self, caption, tone):
        super().__init__()
        self.setProperty('card', True)
        self.empty = True
        self.caption, self.value = QLabel(caption), QLabel()
        theme.set_tone(self.caption, 'soft')
        self.set_tone(tone)
        self.value.setWordWrap(True)
        self.value.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.value.setFont(theme.code_font(theme.TITLE, strong=True))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.setSpacing(0)
        layout.addWidget(self.caption)
        layout.addWidget(self.value)
        # Room that is kept for a longer value stays below, so that neither text moves.
        layout.addStretch(1)

    def set_tone(self, tone):
        theme.set_tone(self.value, tone, bold=True)

    def show_text(self, text, keep=False):
        """A break may follow every underscore, so that a long literal of an enumeration is never cut. A card that is
        kept has a dash where there is no value."""
        self.empty = not text
        self.setVisible(bool(text) or keep)
        self.value.setText((text or MISSING).replace('_', '_\u200b'))


class Section(QWidget):
    """A closed part of the inspector with a title that opens it."""

    toggled = Signal(bool)
    # It is about to open, while its content is not there yet.
    opening = Signal()
    # The user opened or closed it, so the choice is worth keeping.
    chosen = Signal()

    def __init__(self, title, content, parent=None):
        super().__init__(parent)
        self.button = QToolButton()
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setAutoRaise(True)
        set_icon(self.button, 'right', 'soft')
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.button.toggled.connect(self._apply)
        self.button.clicked.connect(lambda _: self.chosen.emit())
        self.content = content
        content.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addWidget(self.button)
        layout.addWidget(content)
        keep_low(layout)

    @property
    def open(self):
        return self.button.isChecked()

    def set_open(self, value):
        self.button.setChecked(value)

    def _apply(self, value):
        set_icon(self.button, 'down' if value else 'right', 'soft')
        if value:
            self.opening.emit()
        self.content.setVisible(value)
        self.toggled.emit(value)


class Inspector(QWidget):
    # Another thing is shown.
    changed = Signal()
    # Back or Forward showed something again.
    travelled = Signal()
    # A signal of a list was chosen: its column key.
    followed = Signal(str)
    # Debug here: the name for --debug.
    debug = Signal(str)
    # The user opened or closed a section.
    sections_chosen = Signal(list)
    # Trace source and + Watch: the column key.
    trace_wanted = Signal(str)
    watch_wanted = Signal(str)

    def __init__(self, scope, parent=None):
        super().__init__(parent)
        self.scope, self.run_data = scope, None
        # None, ('column', key) or ('component', instance, or None for the external inputs).
        self.target, self.history, self.position = None, [], -1
        # Why nothing can be debugged now, or None.
        self.blocked = None
        self._structure, self._rows, self._had_second = None, [], False
        # What the heights above the lists were taken for, and the largest of each so far.
        self._steady_for, self._heights = None, {}
        self._build()
        self.set_run(None)

    # -- construction -----------------------------------------------------------------

    def _build(self):
        self.back, self.forward = (self._travel_button(text, arrow, delta, tip) for text, arrow, delta, tip in (
            ('Back', 'left', -1, 'Back to what was shown before'),
            ('Forward', 'right', 1, 'Forward again')))
        self.name = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self.name.setFont(theme.code_font(theme.HEADING + 1, strong=True))
        self.actual, self.wanted, self.before = self.cards = (
            Card('Actual', 'text'), Card('Expected', 'wanted'), Card('Baseline', 'baseline'))
        self.value = self.actual.value
        self.mark = QLabel()
        self.mark.setContentsMargins(8, 3, 8, 3)
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.writer = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        theme.set_tone(self.writer, 'soft')
        self.debug_button = set_icon(QPushButton('Debug here'), 'debug', 'accent_text')
        self.debug_button.setProperty('primary', True)
        self.debug_button.setIconSize(QSize(18, 18))
        self.debug_button.setMinimumHeight(34)
        self.debug_button.setAutoDefault(False)
        self.debug_button.clicked.connect(self._debug)
        self.note = QLabel()
        self.note.setWordWrap(True)
        # Room for two lines, so that the lists below do not move with the cursor.
        self._note_room = 2 * self.note.fontMetrics().lineSpacing() + 2
        self.note.setMinimumHeight(self._note_room)
        theme.set_tone(self.note, 'soft')

        self.list = FitTable(('Signal', 'End of tick', 'Tick before', ''), flexible=(0,), least=130, preferred=6,
                             lowest=3)
        for position, tip in ((1, END_OF_TICK), (2, TICK_BEFORE), (3, CHANGED_TIP)):
            self.list.horizontalHeaderItem(position).setToolTip(tip)
        self.list.horizontalHeaderItem(0).setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.list.setShowGrid(False)
        self.list.setTabKeyNavigation(False)
        self.list.cellClicked.connect(lambda row, _: self._follow(row))
        self.list.entered.connect(self._follow)
        self.order_note = line(QLabel())
        self.order_note.setWordWrap(True)
        theme.set_tone(self.order_note, 'warn')
        self.read_by = line(QLabel())
        theme.set_tone(self.read_by, 'soft')
        self.read_by.setWordWrap(True)

        self.values = AllValues()
        self.values.picked.connect(self.followed.emit)
        # Panning and zooming change the range many times a second; the table follows when that pauses.
        self._range_timer = QTimer(self)
        self._range_timer.setSingleShot(True)
        self._range_timer.setInterval(60)
        self._range_timer.timeout.connect(self._refresh_extremes)
        self.scope.range_changed.connect(self._range_timer.start)
        self.ticks = TickTables()
        self.ticks.debug.connect(self.debug.emit)
        self.values_section = Section('Values of all shown signals', self.values)
        self.tick_section = Section('Runnables and calls of this tick', self.ticks)
        for section, other in ((self.values_section, self.tick_section), (self.tick_section, self.values_section)):
            # Two open sections leave each table only a few lines, and both at once would make the window higher.
            section.opening.connect(lambda other=other: other.set_open(False))
            section.toggled.connect(lambda _, part=section: self._opened(part))
            section.chosen.connect(lambda: self.sections_chosen.emit(self.open_sections()))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(theme.SPACE, theme.GAP, theme.SPACE, theme.GAP)
        layout.setSpacing(6)
        row = QHBoxLayout()
        row.addWidget(self.name, 1)
        row.addWidget(self.mark)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(self.writer, 1)
        row.addWidget(self.back)
        row.addWidget(self.forward)
        layout.addLayout(row)
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        for card in self.cards:
            row.addWidget(card, 1)
        layout.addLayout(row)
        # How far the value is from what was wanted, or that nothing was compared here.
        self.delta = QLabel()
        self.delta.setWordWrap(True)
        layout.addWidget(self.delta)
        layout.addWidget(self.details)
        self.source_button, self.watch_button = QPushButton('Trace source'), QPushButton('+ Watch')
        self.source_button.setToolTip('The way of the difference to this signal, or the execution trace of the ticks')
        self.watch_button.setToolTip('Add this signal to the signal watch')
        row = QHBoxLayout()
        row.setSpacing(theme.GAP)
        for button, signal in ((self.source_button, self.trace_wanted), (self.watch_button, self.watch_wanted)):
            button.setAutoDefault(False)
            button.clicked.connect(lambda _=False, signal=signal: self.column and signal.emit(self.column.key))
            row.addWidget(button)
        row.addStretch(1)
        layout.addLayout(row)
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse
                                          | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.info_section = Section('Signal details', self.info)
        layout.addWidget(self.info_section)
        # Where the value differs over the whole run, apart from the values at the cursor.
        self.differs = QWidget()
        row = QHBoxLayout(self.differs)
        row.setContentsMargins(0, 0, 0, 0)
        self.difference = QLabel()
        self.difference.setWordWrap(True)
        self.earlier, self.later = (self._step_button(arrow, way, tip) for arrow, way, tip in (
            ('left', -1, 'Go to the difference of this signal before the cursor'),
            ('right', 1, 'Go to the difference of this signal after the cursor')))
        row.addWidget(self.difference, 1)
        row.addWidget(self.earlier)
        row.addWidget(self.later)
        layout.addWidget(self.differs)
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE)
        row.addWidget(self.debug_button)
        row.addWidget(self.note, 1)
        layout.addLayout(row)
        layout.addWidget(self.list, LIST_SHARE)
        layout.addWidget(self.order_note)
        layout.addWidget(self.read_by)
        layout.addWidget(self.values_section)
        layout.addWidget(self.tick_section)
        layout.addStretch(0)
        self.layout_parts = layout
        # Room for an open section. Without a fixed number a table that is just being filled makes the window higher.
        self.setMinimumHeight(LEAST_HEIGHT)

    def _step_button(self, arrow, way, tip):
        button = set_icon(QToolButton(), arrow, 'text')
        button.setAutoRaise(True)
        button.setToolTip(tip)
        button.setAccessibleName(tip)
        button.clicked.connect(lambda: self.go_to_difference(way))
        return button

    def _difference_ticks(self, column):
        """Every differing tick of a column, sorted; kept, because each move of the cursor asks."""
        found = self._differing.get(column.index)
        if found is None:
            run = self.run_data
            found = self._differing[column.index] = np.union1d(run.marked_ticks(column, MISMATCH),
                                                               run.marked_ticks(column, CHANGE))
        return found

    def go_to_difference(self, way):
        """Move the cursor to the differing tick of the shown signal before (-1) or after (1) it."""
        column = self.column
        if column is None:
            return
        cursor = self.scope.cursor
        ticks = self._difference_ticks(column)
        position = int(np.searchsorted(ticks, cursor, side='right' if way > 0 else 'left')) - (way < 0)
        if 0 <= position < len(ticks):
            self.scope.set_cursor(int(ticks[position]), follow=True)

    def _show_differences(self, column):
        ticks = self._difference_ticks(column) if column is not None else []
        self.differs.setVisible(len(ticks) > 0)
        if not len(ticks):
            return
        count = f'{len(ticks)} tick{"" if len(ticks) == 1 else "s"}'
        self.difference.setText(f'Differs from {self.run_data.time_ms(int(ticks[0]))} ms  \u00b7  {count}')
        theme.set_tone(self.difference, 'bad' if self.run_data.marks(column)[0] == MISMATCH else 'change')
        self.earlier.setEnabled(bool(ticks[0] < self.scope.cursor))
        self.later.setEnabled(bool(ticks[-1] > self.scope.cursor))

    def _travel_button(self, text, arrow, delta, tip):
        button = QToolButton()
        button.setText(text)
        set_icon(button, arrow, 'text')
        button.setAutoRaise(True)
        button.setToolTip(tip)
        button.clicked.connect(lambda: self.travel(delta))
        return button

    # -- what is shown ----------------------------------------------------------------

    def renew(self):
        """Fill the lists again in the colors of the theme."""
        self._structure = None
        self.values.clear()
        self.ticks.clear()
        self.refresh()

    def set_run(self, run):
        self.run_data, self._differing = run, {}
        self.target, self.history, self.position = None, [], -1
        self._structure, self._rows, self._had_second = None, [], False
        self.values.clear()
        self.ticks.clear()
        self.list.clearSpans()
        self.list.setRowCount(0)
        self.refresh()

    @property
    def column(self):
        """The shown column, or None if a component or nothing is shown."""
        if self.run_data is None or self.target is None or self.target[0] != 'column':
            return None
        return self.run_data.by_key[self.target[1]]

    def show_column(self, key):
        if self.run_data is not None and key in self.run_data.by_key:
            self._go(('column', key))

    def show_component(self, instance):
        """instance None shows the external inputs."""
        if self.run_data is not None:
            self._go(('component', instance))

    def _go(self, target):
        if target == self.target:
            return
        self.history[self.position + 1:] = [target]
        self.position = len(self.history) - 1
        self._show(target)

    def can_travel(self, delta):
        return 0 <= self.position + delta < len(self.history)

    def travel(self, delta):
        if self.can_travel(delta):
            self.position += delta
            self._show(self.history[self.position])
            self.travelled.emit()

    def _show(self, target):
        self.target = target
        self.refresh()
        self.changed.emit()

    def debug_target(self):
        """(name for --debug, description) of the shown thing, or (None, why it cannot be debugged)."""
        column = self.column
        if column is None:
            return None, ('select a signal of the component first' if self.target else 'select a signal first')
        if column.kind == 'logged':
            return None, f'{column.signal} is only logged; no component computes it'
        if column.writer is None:
            return None, f'{column.signal or column.name} is an input that the scenario sets'
        verb = 'calls' if column.kind == 'call' else 'writes'
        return f'{column.kind}:{column.signal}', f'{column.writer} {verb} {column.signal}'

    def set_blocked(self, reason):
        """reason says why nothing can be debugged now, or is None."""
        self.blocked = reason
        self._show_debug()
        self.ticks.set_blocked(reason)

    def open_sections(self):
        return [name for name, section in ((VALUES, self.values_section), (TICK, self.tick_section)) if section.open]

    def set_open_sections(self, names):
        """Open the first of the named sections; an earlier version stored both."""
        first = next((name for name in (VALUES, TICK) if name in names), None)
        self.values_section.set_open(first == VALUES)
        self.tick_section.set_open(first == TICK)

    def _opened(self, section):
        self.layout_parts.setStretchFactor(section, OPEN_SHARE if section.open else 0)
        self._refresh_section(section)

    def _refresh_section(self, section):
        """A closed section is not kept up to date; that would slow the cursor down."""
        if self.run_data is None or not section.open:
            return
        if section is self.values_section:
            self.values.update_values(self.scope)
        else:
            self.ticks.update_tick(self.run_data, self.scope.cursor)

    def _refresh_extremes(self):
        if self.run_data is not None and self.scope.run_data is self.run_data and self.values_section.open:
            self.values.update_extremes(self.scope)

    def refresh(self):
        """Show the values at the cursor; the lists are changed in place."""
        self.back.setEnabled(self.can_travel(-1))
        self.forward.setEnabled(self.can_travel(1))
        if self.run_data is None or self.scope.run_data is not self.run_data:
            return
        second = self.scope.second is not None
        # The second cursor is for differences, and those are in the table of all values.
        if second and not self._had_second:
            self.values_section.set_open(True)
        self._had_second = second
        self._show_head()
        self._show_debug()
        self._show_list()
        self._hold_heights()
        self._refresh_section(self.values_section)
        self._refresh_section(self.tick_section)

    def _shown_as(self):
        """What decides the room of the texts above the lists."""
        return id(self.run_data), self.target, self.scope.physical, self.width()

    def _hold_heights(self):
        """Texts above the lists that need another line at one tick keep its room as long as this signal is shown, so
        that nothing below them moves with the cursor."""
        if not self.isVisible():
            return
        parts = (*(card.value for card in self.cards), *self.cards, self.delta, self.details, self.note, self.order_note)
        steady_for = self._shown_as()
        if steady_for != self._steady_for:
            self._steady_for, self._heights = steady_for, {}
            for part in parts:
                part.setMinimumHeight(self._note_room if part is self.note else 0)
            # The widths that the texts are broken for.
            self.layout_parts.activate()
        for part in parts:
            if part.isHidden():
                continue
            height = part.heightForWidth(part.width()) if part.hasHeightForWidth() else part.sizeHint().height()
            if height > self._heights.get(part, 0):
                self._heights[part] = height
                part.setMinimumHeight(max(height, self._note_room if part is self.note else 0))

    # -- the head ---------------------------------------------------------------------

    def _show_head(self):
        run, tick = self.run_data, self.scope.cursor
        column = self.column
        for widget in (self.delta, self.source_button, self.watch_button, self.info_section):
            widget.setVisible(column is not None)
        if column is None:
            # With a signal each of them is shown or hidden once, below: a card that is shown first and hidden after it
            # makes the others narrow and wide again at every move of the cursor.
            for widget in (*self.cards, self.details):
                widget.hide()
        self._show_differences(column)
        if column is None:
            self.mark.hide()
            if self.target is None:
                self.name.set_text('No signal is selected')
                self.writer.set_text('Select one in the list on the left.')
            else:
                instance = self.target[1]
                self.name.set_text(instance or 'External inputs')
                self.writer.set_text('Component' if instance else 'Signals that the scenario sets')
            return
        self.name.set_text(column.name)
        self.writer.set_text(self._origin(column))
        sample, physical = run.sample(column, tick), self.scope.physical
        if column.kind == 'logged':
            value = converted(column, sample.logged, physical)
        else:
            value = sample.physical if physical else sample.raw
        unit = f' {column.unit}' if column.unit and physical else ''
        if value is None:
            text = 'no value'
        elif sample.text:
            text = sample.text if column.type == 'boolean' else f'{sample.text} ({number_text(value)}){unit}'
        else:
            text = number_text(value, 9 if column.is_float else 10) + unit
        self.actual.show_text(text)
        self._show_wanted(column, sample)
        kinds = [kind for kind in (MISMATCH, CHANGE) if tick in run.marked_ticks(column, kind)]
        self.actual.set_tone(MARKS[kinds[0]][1] if kinds else 'text')
        # One card beside the value says the same; two leave open from which of them it differs.
        beside = [kind for kind, card in ((MISMATCH, self.wanted), (CHANGE, self.before)) if not card.empty]
        self.mark.setVisible(bool(kinds) and kinds != beside)
        if kinds:
            # The text comes after the style, because the label measures its room when the text changes.
            self.mark.clear()
            self.mark.setProperty('badge', MARKS[kinds[0]][1])
            self.mark.style().unpolish(self.mark)
            self.mark.style().polish(self.mark)
            self.mark.setText('\n'.join(MARKS[kind][0] for kind in kinds))
        self.details.setText(self._details(column, sample).replace('_', '_\u200b'))
        self.details.setVisible(bool(self.details.text())
                                or self.details in self._heights and self._steady_for == self._shown_as())
        self._show_delta(column, sample, value)
        self.info.setText(self._info(column).replace('_', '_\u200b'))

    def _show_delta(self, column, sample, value):
        """The difference to what was wanted. Without a comparison at this tick nothing is called a match."""
        run, tick, physical = self.run_data, self.scope.cursor, self.scope.physical
        if run.plot_only:
            theme.set_tone(self.delta, 'soft', bold=False)
            self.delta.setText(f'\u0394 {MISSING}   Comparison hidden (plot only)')
            return
        unit = f' {column.unit}' if column.unit and physical else ''
        mismatch = tick in run.marked_ticks(column, MISMATCH)
        change = tick in run.marked_ticks(column, CHANGE)
        limits = run.limit_text(column, tick, physical)
        tone = 'soft'
        if mismatch or change:
            tone = 'bad' if mismatch else 'change'
            # With limits the result does not say which check failed, the equality or a limit, so neither is named.
            both = mismatch and bool(limits)
            other = None if both else converted(column, sample.expected if mismatch else sample.baseline, physical)
            text = f'\u0394 {MISSING}'
            if value is not None and other is not None and not column.enum:
                text = f'\u0394 {"+" if value > other else ""}{number_text(value - other, 6)}{unit}'
            if both:
                text += '   Does not meet what was expected'
            elif value is None or other is None or value == other:
                text += '   Differs'
            else:
                text += f'   {"Above" if value > other else "Below"} {"expected" if mismatch else "baseline"}'
        elif sample.expected is None and sample.baseline is None and not limits:
            text = f'\u0394 {MISSING}   Not compared at this tick'
        elif run.time_ms(tick) < run.warmup_ms:
            text = f'\u0394 {MISSING}   Not compared: warm-up'
        else:
            tone = 'ok'
            text = 'No difference reported at this tick'
        theme.set_tone(self.delta, tone, bold=tone != 'soft')
        self.delta.setText(text)

    def _info(self, column):
        run = self.run_data
        lines = [f'Type: {column.type}', f'Kind: {column.kind}', f'Unit: {column.unit or MISSING}',
                 f'Producer: {column.writer or MISSING}',
                 f'Consumers: {", ".join(dict.fromkeys(column.readers)) or MISSING}',
                 f'Sample time: {run.tick_ms} ms']
        return '\n'.join(lines)

    def _origin(self, column):
        """Where the value of a column comes from; only the component is known, not the runnable."""
        if column.kind == 'logged':
            return 'Logged output'
        if column.kind == 'stub':
            return 'Response of a stub'
        if column.writer is None:
            return 'External input'
        return f'{"Called" if column.kind == "call" else "Written"} by {column.writer}'

    def _show_wanted(self, column, sample):
        """What the scenario expects and what the baseline has, as far as there are any."""
        run, tick, physical = self.run_data, self.scope.cursor, self.scope.physical
        self.wanted.show_text(run.wanted_text(
            column, tick, enum_text(column, converted(column, sample.expected, physical)), physical),
            # A card that came and went with the ticks that are checked would move everything below it.
            keep=run.expected(column) is not None or run.limits(column) is not None)
        self.before.show_text('' if sample.baseline is None
                              else enum_text(column, converted(column, sample.baseline, physical)),
                              keep=run.baseline(column) is not None)

    def _details(self, column, sample):
        """The raw value where it differs, and the logged one if there is any."""
        physical, parts = self.scope.physical, []
        if sample.raw is not None and sample.physical is not None and not same(sample.raw, sample.physical):
            unit = f' {column.unit}' if column.unit else ''
            parts.append(f'raw {number_text(sample.raw)}' if physical
                         else f'physical {number_text(sample.physical)}{unit}')
        if sample.logged is not None and column.kind != 'logged':
            parts.append(f'logged {enum_text(column, converted(column, sample.logged, physical))} '
                         f'(at {number_text(sample.logged_ms)} ms)')
        return '     '.join(parts)

    def _show_debug(self):
        """The button where the shown thing can be debugged, and next to it what it does or why there is none."""
        column = self.column
        name, text = self.debug_target()
        self.debug_button.setVisible(name is not None)
        self.debug_button.setEnabled(name is not None and self.blocked is None)
        self.debug_button.setToolTip('' if name is None else
                                     f'Stop in VS Code where {text}, at the cursor or the last time before it (F9)')
        if self.target is None:
            note = ''
        elif name is not None and self.blocked is not None:
            note = f'Not available: {self.blocked}.'
        elif name is not None:
            call = column.kind == 'call'
            # What it does otherwise is in the tooltip of the button.
            note = '' if not self._held(column) else \
                'There is no call in this tick, so it stops at an earlier one.' if call else \
                'The value has not changed since the tick before, so it may stop at an earlier tick.'
        elif column is not None and column.kind == 'logged':
            note = 'No component computes it, so there is nothing to stop at.'
        elif (column.writer if column is not None else self.target[1]) is None:
            note = 'Set by the scenario'
        else:
            note = 'To debug, select one of its signals, or use the Debug button of a runnable below.'
        self.note.setText(note)

    def _held(self, column):
        """Whether the value at the cursor may have been written in an earlier tick."""
        run, tick = self.run_data, self.scope.cursor
        if column.kind == 'call':
            count = run.by_key.get(f'call:count.{column.signal}')
            return count is not None and not run.values(count)[tick]
        values = run.values(column)
        return tick > 0 and same(values[tick].item(), values[tick - 1].item())

    def _debug(self):
        name, _ = self.debug_target()
        if name is not None:
            self.debug.emit(name)

    # -- the lists --------------------------------------------------------------------

    def _groups(self):
        """[(title, [column, ...], the component that reads them or None), ...] of what belongs to the shown thing."""
        run, column = self.run_data, self.column
        if self.target is None:
            return []
        groups = []
        if column is None:
            instance = self.target[1]
            if instance is None:
                return [('External inputs' + left_out(run, None), once(run.consumers(None)), None)]
        else:
            instance = column.writer if column.kind != 'logged' else None
            if column.kind == 'call':
                groups.append(('This call', [other for other in run.columns
                                             if other.kind == 'call' and other.signal == column.signal], None))
        if instance is None:
            return groups
        listed = {other for _, columns, _ in groups for other in columns}
        feeders = run.feeders(instance)
        inputs = [other for source, columns in feeders.items() if source != IRVS
                  for other in columns if other not in listed]
        groups.append((f'Inputs of {instance}{left_out(run, instance)}', inputs, instance))
        if IRVS in feeders:
            groups.append(('Own variables, at the end of the tick', feeders[IRVS], None))
        if column is None:
            groups.append((f'Written by {instance}', once(run.consumers(instance)), None))
        return groups

    def _show_list(self):
        """Rows are (title, None) and (None, column) for a value. What the order of the runnables says about the values
        stands below the list, once for all of a component."""
        rows, orders = [], []
        for title, columns, reader in self._groups():
            rows.append((title if columns else f'{title}: none', None))
            for column in columns:
                rows.append((None, column))
                # Only a value that another component writes can have been read before it was written.
                if reader is not None and column.kind == 'signal' and column.writer not in (None, reader):
                    orders.append((column.writer, reader))
        structure = self.target, [(title, column and column.key) for title, column in rows]
        rebuilt = structure != self._structure
        if rebuilt:
            self._build_list(rows)
            self._structure = structure
        self._rows = rows
        tick = self.scope.cursor
        order = [instance for instance, _, _ in self.run_data.runnables(tick)]
        served = self.run_data.served(tick)
        notes = [(writer, self._order_note(order, served, writer, reader)) for writer, reader in dict.fromkeys(orders)]
        self.order_note.setText('\n'.join(f'Values of {writer}: {note}' for writer, note in notes if note))
        # Its place is kept while there may be a note, so that what is below does not move with the cursor.
        self.order_note.setVisible(bool(orders))
        for row, (_, column) in enumerate(rows):
            if column is None:
                continue
            now, raw = self._cell(column, tick)
            before, earlier = self._cell(column, tick - 1) if tick else ('', None)
            changed = tick > 0 and not same(raw, earlier)
            source = (f'written by {column.writer}' if column.writer else
                      'external input' if column.kind == 'signal' else '')
            tooltip = '\n'.join(filter(None, (column.name, source, column.unit and f'unit {column.unit}')))
            if rebuilt:
                fill(self.list, row, 0, column.label, tooltip=tooltip)
            fill(self.list, row, 3, CHANGED if changed else '', foreground='accent',
                 tooltip='Changed in this tick' if changed else '')
            fill(self.list, row, 1, now, align_right=True)
            fill(self.list, row, 2, before, align_right=True, foreground='soft')
        self.list.setVisible(bool(rows))
        if rebuilt:
            # A name with its instance is never cut: cutting it could take away what tells it from its namesake.
            qualified = any(column is not None and column.qualifier for _, column in rows)
            self.list.wrapped = (0,) if qualified else ()
            self.list.set_names({} if qualified else
                                {row: column.label for row, (_, column) in enumerate(rows) if column is not None})
        self.list.fit()
        self._show_readers()

    def _order_note(self, order, served, writer, reader):
        """What the order of the runnables of the tick says about the value that reader used, or ''; see
        read_order."""
        return {AFTER: '', BEFORE: NOTE_BEFORE if self.scope.cursor else NOTE_FIRST, MIXED: NOTE_MIXED,
                UNKNOWN: NOTE_SERVED}[read_order(order, served, writer, reader)]

    def _cell(self, column, tick):
        """(text, value to compare) of a column at a tick."""
        sample = self.run_data.sample(column, tick)
        if column.kind == 'logged':
            raw = sample.logged
            value = converted(column, raw, self.scope.physical)
        else:
            raw = sample.raw
            value = sample.physical if self.scope.physical else raw
        if value is None:
            return 'no value', None
        return sample.text or number_text(value, 9 if column.is_float else 10), raw

    def _build_list(self, rows):
        focused = self.list.hasFocus()
        self.list.clearSpans()
        self.list.setRowCount(0)
        self.list.set_names({})
        self.list.setRowCount(len(rows))
        self.list.reset_widths()
        # The dot appears with the cursor; the column has its width before that.
        self.list.reserve(3, CHANGED)
        for row, (title, column) in enumerate(rows):
            if column is not None:
                continue
            self.list.setSpan(row, 0, 1, 4)
            item = fill(self.list, row, 0, title, color=TITLE_COLOR, foreground='text')
            font = item.font()
            font.setWeight(theme.STRONG)
            item.setFont(font)
            # A title is no line to walk to or to choose.
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        first = next((row for row, (_, column) in enumerate(rows) if column is not None), None)
        if focused and first is not None:
            self.list.setCurrentCell(first, 0)

    def _follow(self, row):
        column = self._rows[row][1] if 0 <= row < len(self._rows) else None
        if column is not None:
            self.followed.emit(column.key)

    def _show_readers(self):
        column = self.column
        shown = column is not None and column.kind in ('signal', 'stub')
        self.read_by.setVisible(shown)
        if shown:
            readers = list(dict.fromkeys(column.readers))
            text = ', '.join(readers[:NAMED_READERS]) or 'nobody in this composition'
            if len(readers) > NAMED_READERS:
                text += f' and {len(readers) - NAMED_READERS} more'
            unread = [instance for instance in dict.fromkeys(column.unread) if instance not in readers]
            if unread:
                text += f'; connected but not read by {", ".join(unread[:NAMED_READERS])}'
                if len(unread) > NAMED_READERS:
                    text += f' and {len(unread) - NAMED_READERS} more'
            self.read_by.setText(f'Read by: {text}'.replace('_', '_\u200b'))
            self.read_by.setToolTip('\n'.join([*readers, *(f'{instance} (not read)' for instance in unread)]))
