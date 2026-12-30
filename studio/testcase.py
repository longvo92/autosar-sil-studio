"""A test case while it is edited: its steps, what a cell of the table reads and writes, and undo.

Nothing here needs Qt. The rules for values are those of the engine (sil_testcase), and so is the notation of a cell
(sil_casetable).
"""
from dataclasses import dataclass
from itertools import count
import json

from sil_casetable import SET, read_case
from sil_testcase import case_text


def with_value(old, new):
    """An expected value replaced by another one; how long and how exactly it must hold stays."""
    new = new if isinstance(new, dict) else {'equals': new}
    kept = {} if not isinstance(old, dict) else \
        {key: value for key, value in old.items() if key in ('until_ms', 'within_ms', 'time_tolerance_ms')
         or key == 'tolerance' and bool(old.get('raw')) == bool(new.get('raw'))
         and isinstance(new['equals'], (int, float)) and not isinstance(new['equals'], bool)}
    spec = {**new, **kept}
    return spec['equals'] if set(spec) == {'equals'} else spec


@dataclass(frozen=True)
class Step:
    """One step as it is in the file. It is never changed, so that undo can keep it; uid names its later versions."""

    uid: int
    data: dict

    @property
    def time(self):
        return self.data['time_ms']


class CaseDocument:
    """The steps of a test case, always in the order of time, with undo."""

    def __init__(self, spec=None):
        self._uids = count(1)
        spec = {'steps': [{'time_ms': 0}]} if spec is None else spec
        steps = [Step(next(self._uids), step) for step in spec['steps']]
        self._state = steps, {key: value for key, value in spec.items() if key != 'steps'}
        self._saved, self._undo, self._redo, self._places = self._state, [], [], {}

    @classmethod
    def read(cls, data):
        """Read the bytes of a file; ValueError if the table could not show it as it is."""
        return cls(read_case(data))

    @property
    def steps(self):
        return self._state[0]

    @property
    def head(self):
        return self._state[1]

    @property
    def dirty(self):
        return self._state is not self._saved

    def mark_saved(self):
        self._saved = self._state

    def spec(self):
        return {**self.head, 'steps': [step.data for step in self.steps]}

    def dumps(self):
        """The text of the JSON file."""
        return case_text(self.spec())

    # -- reading ------------------------------------------------------------------------

    def names(self, part):
        """The signals of one part, in the order in which the steps name them."""
        return list(dict.fromkeys(name for step in self.steps for name in step.data.get(part, ())))

    def value(self, row, part, name):
        """The JSON value of a cell, or None."""
        return self.steps[row].data.get(part, {}).get(name)

    def rows_of(self, part, name):
        """The rows in which a signal is set or checked."""
        key = part, name
        if key not in self._places:
            self._places[key] = [row for row, step in enumerate(self.steps) if name in step.data.get(part, ())]
        return self._places[key]

    def held_row(self, row, name):
        """The row that gave a signal the value that it still has in this one, or None."""
        from bisect import bisect_right

        rows = self.rows_of(SET, name)
        position = bisect_right(rows, row)
        return rows[position - 1] if position else None

    def row_of(self, uid):
        return next((row for row, step in enumerate(self.steps) if step.uid == uid), None)

    def inputs(self):
        """What decides the outputs of a run: the inputs by time and nothing of what is expected."""
        return [(step.time, step.data[SET]) for step in self.steps if step.data.get(SET)]

    # -- changing -----------------------------------------------------------------------

    def _become(self, steps=None, head=None):
        self._undo.append(self._state)
        self._redo.clear()
        self._state = (self.steps if steps is None else steps, self.head if head is None else head)
        self._places = {}

    def undo(self):
        self._swap(self._undo, self._redo)

    def redo(self):
        self._swap(self._redo, self._undo)

    def _swap(self, source, target):
        if source:
            target.append(self._state)
            self._state = source.pop()
            self._places = {}

    @property
    def can_undo(self):
        return bool(self._undo)

    @property
    def can_redo(self):
        return bool(self._redo)

    def set_cells(self, cells):
        """Change {(row, part, name): JSON value or None} as one step of undo; whether anything changed."""
        changed = {}
        for (row, part, name), value in cells.items():
            data = changed.get(row, self.steps[row].data)
            old = data.get(part, {})
            if name in old and value is not None and same_json(old[name], value) or name not in old and value is None:
                continue
            new = {key: item for key, item in old.items() if key != name or value is not None}
            if value is not None:
                new[name] = value
            data = {key: item for key, item in data.items() if key != part}
            if new:
                data[part] = new
            changed[row] = data
        if changed:
            steps = list(self.steps)
            for row, data in changed.items():
                steps[row] = Step(steps[row].uid, data)
            self._become(steps)
        return bool(changed)

    def set_comment(self, row, text):
        data = {key: value for key, value in self.steps[row].data.items() if key != 'comment'}
        if text:
            # Before the signals, where the file has it as well.
            data = {'time_ms': data.pop('time_ms'), 'comment': text, **data}
        if data != self.steps[row].data:
            steps = list(self.steps)
            steps[row] = Step(steps[row].uid, data)
            self._become(steps)

    def set_time(self, row, time):
        """Move a step to another time and return its new row."""
        step = self.steps[row]
        if time == step.time:
            return row
        self._free(time)
        moved = Step(step.uid, {**step.data, 'time_ms': time})
        steps = sorted([*self.steps[:row], *self.steps[row + 1:], moved], key=lambda item: item.time)
        self._become(steps)
        return steps.index(moved)

    def _free(self, time):
        if time < 0:
            raise ValueError('A step cannot be before 0 ms.')
        if any(step.time == time for step in self.steps):
            raise ValueError(f'There is a step at {time} ms already.')

    def add_step(self, row, tick, copy=False):
        """Add a step after a row, half way to the next one or 100 ms after the last, and return its row."""
        before = self.steps[row].time if self.steps else -tick
        if row + 1 < len(self.steps):
            time = before + (self.steps[row + 1].time - before) // (2 * tick) * tick
            if time == before:
                raise ValueError(f'There is no tick between {before} ms and the next step.')
        else:
            time = before + max(100 // tick, 1) * tick if self.steps else 0
        data = {**self.steps[row].data, 'time_ms': time} if copy else {'time_ms': time}
        steps = list(self.steps)
        steps.insert(row + 1, Step(next(self._uids), data))
        self._become(steps)
        return row + 1

    def merge(self, rows):
        """Take over [(time, {(part, name): value}, comment)] as one step of undo; a time without a step gets one."""
        before, undo, redo = self._state, list(self._undo), list(self._redo)
        try:
            for time, cells, comment in rows:
                row = next((index for index, step in enumerate(self.steps) if step.time == time), None)
                if row is None:
                    self._free(time)
                    added = Step(next(self._uids), {'time_ms': time})
                    self._state = sorted([*self.steps, added], key=lambda item: item.time), self.head
                    self._places = {}
                    row = self.steps.index(added)
                self.set_cells({(row, part, name): value for (part, name), value in cells.items()})
                if comment is not None:
                    self.set_comment(row, comment)
        except ValueError:
            self._state, self._undo, self._redo, self._places = before, undo, redo, {}
            raise
        if self._state is not before:
            self._undo, self._redo, self._places = [*undo, before], [], {}

    def delete_steps(self, rows):
        steps = [step for row, step in enumerate(self.steps) if row not in rows]
        if not steps:
            raise ValueError('A test case needs one step at least.')
        self._become(steps)

    def remove_signal(self, part, name):
        self.set_cells({(row, part, name): None for row in self.rows_of(part, name)})

    def set_head(self, key, value):
        """Change an entry beside the steps; None or an empty value removes it."""
        if self.head.get(key) == value or value in (None, '', {}) and key not in self.head:
            return
        head = {name: item for name, item in self.head.items() if name != key}
        if value not in (None, '', {}):
            head[key] = value
        order = ('description', 'requirement', 'draft', 'time_tolerance_ms', 'tolerances')
        self._become(head=dict(sorted(head.items(), key=lambda item: order.index(item[0]) if item[0] in order else 9)))


def same_json(first, second):
    """Whether two JSON values are written alike; 1, 1.0 and true are equal in Python."""
    return json.dumps(first) == json.dumps(second)
