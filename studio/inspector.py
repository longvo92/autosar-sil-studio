"""The inspector: the selected signal at the cursor, who writes it, what that component reads, and Debug here.

What it shows is what Debug here stops at. It names the writing component only: the result does not say which
runnable wrote a value. The values of a tick are those at its end; where the schedule shows that a component read a
signal before it was written, a note says so.
"""
from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

from studio.icons import set_icon
from studio.model import CHANGE, IRVS, MISMATCH, number_text
from studio.values import (CHANGE_COLOR, AllValues, FitTable, TickTables, converted, enum_text, fill, keep_low,
                           line)
from studio.verdict import ElidedLabel


# The names of the sections, as they are stored.
VALUES, TICK = 'values', 'tick'
MARKS = {MISMATCH: ('Differs from expected', 'bad'),
         CHANGE: ('Differs from baseline', 'change')}
TITLE_COLOR = 'title'
NOTE_COLOR = 'change'
END_OF_TICK = ('The value at the end of this tick. A note below a row says when the component cannot have read this '
               'one.')
TICK_BEFORE = 'The value at the end of the tick before'
NOTE_BEFORE = 'read before it was written: used the tick before'
NOTE_FIRST = 'read before it was written: used the initial value'
NOTE_MIXED = 'mixed order: the value used depends on the runnable'
NOTE_SERVED = 'order not known: reader or writer also ran as a server'
# The most readers that are named in the line of readers.
NAMED_READERS = 6
# How the list of inputs and an open section share the height.
LIST_SHARE, OPEN_SHARE = 1000, 2000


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


class Section(QWidget):
    """A closed part of the inspector with a title that opens it."""

    toggled = Signal(bool)
    # The user opened or closed it, so the choice is worth keeping.
    chosen = Signal()

    def __init__(self, title, content, parent=None):
        super().__init__(parent)
        self.button = QToolButton()
        self.button.setText(title)
        self.button.setCheckable(True)
        self.button.setAutoRaise(True)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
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
        self.button.setArrowType(Qt.ArrowType.DownArrow if value else Qt.ArrowType.RightArrow)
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

    def __init__(self, scope, parent=None):
        super().__init__(parent)
        self.scope, self.run_data = scope, None
        # None, ('column', key) or ('component', instance, or None for the external inputs).
        self.target, self.history, self.position = None, [], -1
        # Why nothing can be debugged now, or None.
        self.blocked = None
        self._structure, self._rows, self._had_second = None, [], False
        self._build()
        self.set_run(None)

    # -- construction -----------------------------------------------------------------

    def _build(self):
        self.back, self.forward = (self._travel_button(text, arrow, delta, tip) for text, arrow, delta, tip in (
            ('Back', Qt.ArrowType.LeftArrow, -1, 'Back to what was shown before'),
            ('Forward', Qt.ArrowType.RightArrow, 1, 'Forward again')))
        self.time = QLabel()
        self.name = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self._font(self.name, 11)
        self.value = QLabel()
        self.value.setWordWrap(True)
        self.value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._font(self.value, 15)
        self.mark = QLabel()
        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.writer = ElidedLabel(mode=Qt.TextElideMode.ElideMiddle)
        self._font(self.writer, 10)
        self.debug_button = set_icon(QPushButton('Debug here'), 'debug')
        self.debug_button.setIconSize(QSize(20, 20))
        self.debug_button.setMinimumHeight(32)
        self.debug_button.setAutoDefault(False)
        self.debug_button.clicked.connect(self._debug)
        self.note = QLabel()
        self.note.setWordWrap(True)
        # Room for two lines, so that the lists below do not move with the cursor.
        self.note.setMinimumHeight(2 * self.note.fontMetrics().lineSpacing() + 2)
        rule = QFrame()
        rule.setFrameShape(QFrame.Shape.HLine)
        rule.setProperty('rule', True)

        self.list = FitTable(('Signal', 'end of tick', 'tick before', ''), flexible=(0,), least=130, preferred=6,
                             lowest=5)
        for position, tip in ((1, END_OF_TICK), (2, TICK_BEFORE)):
            self.list.horizontalHeaderItem(position).setToolTip(tip)
        self.list.setShowGrid(False)
        self.list.setTabKeyNavigation(False)
        self.list.cellClicked.connect(lambda row, _: self._follow(row))
        self.list.entered.connect(self._follow)
        self.read_by = line(QLabel())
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
        for section in (self.values_section, self.tick_section):
            section.toggled.connect(lambda _, part=section: self._opened(part))
            section.chosen.connect(lambda: self.sections_chosen.emit(self.open_sections()))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)
        top = QHBoxLayout()
        top.addWidget(self.back)
        top.addWidget(self.forward)
        top.addStretch(1)
        top.addWidget(self.time)
        layout.addLayout(top)
        layout.addWidget(self.name)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.value)
        row.addWidget(self.mark)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addWidget(self.details)
        layout.addWidget(self.writer)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(self.debug_button)
        row.addWidget(self.note, 1)
        layout.addLayout(row)
        layout.addWidget(rule)
        layout.addWidget(self.list, LIST_SHARE)
        layout.addWidget(self.read_by)
        layout.addWidget(self.values_section)
        layout.addWidget(self.tick_section)
        layout.addStretch(0)
        self.layout_parts = layout

    def _font(self, label, size):
        font = label.font()
        font.setPointSize(size)
        font.setBold(True)
        label.setFont(font)

    def _travel_button(self, text, arrow, delta, tip):
        button = QToolButton()
        button.setText(text)
        button.setArrowType(arrow)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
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
        self.run_data = run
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
        if section.open:
            # Two open sections leave each table only a few lines.
            (self.tick_section if section is self.values_section else self.values_section).set_open(False)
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
        self._refresh_section(self.values_section)
        self._refresh_section(self.tick_section)

    # -- the head ---------------------------------------------------------------------

    def _show_head(self):
        run, tick = self.run_data, self.scope.cursor
        self.time.setText(f'{run.time_ms(tick)} ms')
        self.time.setToolTip(f'Tick {tick}')
        column = self.column
        for widget in (self.value, self.details):
            widget.setVisible(column is not None)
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
        # A break may follow every underscore, so that a long literal of an enumeration is never cut.
        self.value.setText(text.replace('_', '_\u200b'))
        kinds = [kind for kind in (MISMATCH, CHANGE) if tick in run.marked_ticks(column, kind)]
        self.mark.setVisible(bool(kinds))
        if kinds:
            self.mark.setText('\n'.join(MARKS[kind][0] for kind in kinds))
            self.mark.setProperty('badge', MARKS[kinds[0]][1])
            self.mark.style().unpolish(self.mark)
            self.mark.style().polish(self.mark)
            # The room around the text came with the style.
            self.mark.updateGeometry()
        self.details.setText(self._details(column, sample).replace('_', '_\u200b'))
        self.details.setVisible(bool(self.details.text()))

    def _origin(self, column):
        """Where the value of a column comes from; only the component is known, not the runnable."""
        if column.kind == 'logged':
            return 'Logged output'
        if column.kind == 'stub':
            return 'Response of a stub'
        if column.writer is None:
            return 'External input'
        return f'{"Called" if column.kind == "call" else "Written"} by {column.writer}'

    def _details(self, column, sample):
        """The raw value where it differs, and expected, baseline and logged as far as there are any."""
        physical, parts = self.scope.physical, []
        if sample.raw is not None and sample.physical is not None and not same(sample.raw, sample.physical):
            unit = f' {column.unit}' if column.unit else ''
            parts.append(f'raw {number_text(sample.raw)}' if physical
                         else f'physical {number_text(sample.physical)}{unit}')
        limits = self.run_data.limit_text(column, self.scope.cursor, physical)
        if limits:
            parts.append(f'expected {self.run_data.with_tolerance(column, self.scope.cursor, limits, physical, limits=True)}')
        for label, value in (('expected', sample.expected), ('baseline', sample.baseline)):
            if value is not None:
                text = enum_text(column, converted(column, value, physical))
                if label == 'expected':
                    text = self.run_data.with_tolerance(column, self.scope.cursor, text, physical)
                parts.append(f'{label} {text}')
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
            note = f'Stops where this {"call is made" if call else "value is written"}.'
            if self._held(column):
                note += (' There is none in this tick, so it stops at an earlier one.' if call else
                         ' It has not changed since the tick before, so it may stop at an earlier tick.')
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
        """Rows are (title, None, None), (None, column, None) for a value and (None, column, reader) for the note
        below it, which is hidden while there is nothing to say."""
        rows = []
        for title, columns, reader in self._groups():
            rows.append((title if columns else f'{title}: none', None, None))
            for column in columns:
                rows.append((None, column, None))
                # Only a value that another component writes can have been read before it was written.
                if reader is not None and column.kind == 'signal' and column.writer not in (None, reader):
                    rows.append((None, column, reader))
        structure = self.target, [(title, column and column.key, reader) for title, column, reader in rows]
        rebuilt = structure != self._structure
        if rebuilt:
            self._build_list(rows)
            self._structure = structure
        self._rows = rows
        tick = self.scope.cursor
        order = [instance for instance, _, _ in self.run_data.runnables(tick)]
        served = self.run_data.served(tick)
        for row, (_, column, reader) in enumerate(rows):
            if column is None:
                continue
            if reader is not None:
                note = self._order_note(order, served, column.writer, reader)
                if note:
                    self.list.item(row, 0).setText(note)
                    self.list.item(row, 0).setToolTip(f'{column.name}: {note}')
                self.list.setRowHidden(row, not note)
                continue
            now, raw = self._cell(column, tick)
            before, earlier = self._cell(column, tick - 1) if tick else ('', None)
            changed = tick > 0 and not same(raw, earlier)
            source = (f'written by {column.writer}' if column.writer else
                      'external input' if column.kind == 'signal' else '')
            tooltip = '\n'.join(filter(None, (column.name, source, column.unit and f'unit {column.unit}')))
            color = CHANGE_COLOR if changed else None
            if rebuilt:
                fill(self.list, row, 0, column.label, tooltip=tooltip)
            fill(self.list, row, 1, now, align_right=True, color=color)
            fill(self.list, row, 2, before, align_right=True)
            fill(self.list, row, 3, 'changed' if changed else '', color=color)
        self.list.setVisible(bool(rows))
        if rebuilt:
            self.list.set_names({row: column.label for row, (_, column, reader) in enumerate(rows)
                                 if column is not None and reader is None})
        self.list.fit()
        self._show_readers()

    def _order_note(self, order, served, writer, reader):
        """What the order of the runnables of the tick says about the value that reader used, or ''. order names the
        component of every scheduled runnable that ran, in the order in which they ran; served the components whose
        server functions were called, at times that order does not show."""
        reads = [position for position, instance in enumerate(order) if instance == reader]
        writes = [position for position, instance in enumerate(order) if instance == writer]
        if (reads or reader in served) and (writes or writer in served) and served & {reader, writer}:
            return NOTE_SERVED
        if not reads or not writes or min(reads) > max(writes):
            return ''
        if max(reads) < min(writes):
            return NOTE_BEFORE if self.scope.cursor else NOTE_FIRST
        return NOTE_MIXED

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
        # The word appears with the cursor; the column has its width before that.
        self.list.reserve(3, 'changed')
        for row, (title, column, reader) in enumerate(rows):
            if column is not None and reader is None:
                continue
            self.list.setSpan(row, 0, 1, 4)
            if column is None:
                item = fill(self.list, row, 0, title, color=TITLE_COLOR, foreground='text')
                font = item.font()
                font.setBold(True)
                item.setFont(font)
            else:
                item = fill(self.list, row, 0, '', foreground=NOTE_COLOR)
                font = item.font()
                font.setItalic(True)
                item.setFont(font)
            # Neither a title nor a note is a line to walk to or to choose.
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        first = next((row for row, (_, column, reader) in enumerate(rows) if column is not None and not reader), None)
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
