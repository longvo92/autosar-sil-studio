"""A test case while it is edited: its steps, what a cell of the table reads and writes, and undo.

Nothing here needs Qt. The rules for values are those of the engine (sil_testcase); a cell only has its own notation.
"""
from dataclasses import dataclass
from itertools import count
import json
import re

from sil_contract import unique_object


SET, EXPECT = 'set', 'expect'
NUMBER = re.compile(r'[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?')
# What may follow an expected value, each at the end of the text.
ENDINGS = (('within_ms', re.compile(r'[,;]?\s*\bwithin\s+(\d+)(\s*ms)?$', re.I)),
           ('until_ms', re.compile(r'[,;]?\s*\buntil\s+(\d+)(\s*ms)?$', re.I)),
           ('time_tolerance_ms', re.compile(r'[,;]?\s*(?:\u00b1|\+/-|\+-)\s*(\d+)\s*ms$', re.I)))
BETWEEN = re.compile(r'(?:\u00b1|\+/-|\+-)')
SYNTAX = ('80  equals\n80 \u00b1 0.5  with a tolerance (+/- works as well)\n<= 80  >= 5  5 .. 80  limits\n'
          '0, within 20 ms  reached once in that time\n80, until 490 ms  holds up to that time\n'
          '80, \u00b1 20 ms  may come that early or late, then stays\nraw 7  the value as the code holds it')


def number_of(text):
    """The number that a text stands for, or None."""
    text = text.strip()
    if not NUMBER.fullmatch(text):
        return None
    return int(text) if re.fullmatch(r'[+-]?\d+', text) else float(text)


def scalar(text, texts=()):
    """The JSON value of a text: a number, a boolean, or the text of an enumeration, quoted if it could be more."""
    text = text.strip()
    if text in texts:
        return text
    if text.startswith('"'):
        try:
            found = json.loads(text)
        except ValueError:
            return text
        return found if isinstance(found, str) else text
    if text.lower() in ('true', 'false'):
        return text.lower() == 'true'
    found = number_of(text)
    return text if found is None else found


def scalar_text(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, str):
        plain = value and value == value.strip() and scalar(value) == value and parse_expect(value) == value \
            and parse_set(value) == value
        return value if plain else json.dumps(value, ensure_ascii=False)
    return json.dumps(value)


def parse_set(text, texts=()):
    """The JSON value of a Set cell."""
    if text.strip() not in texts and re.match(r'raw\b', text.strip(), re.I):
        found = number_of(text.strip()[3:])
        if found is not None:
            return {'raw': found}
    return scalar(text, texts)


def parse_expect(text, texts=()):
    """The JSON value of an Expect cell. What cannot be read stays a text, which the engine then refuses by name."""
    whole = text = text.strip()
    if text in texts or text.startswith('"') and isinstance(scalar(text), str) and scalar(text) != text:
        return scalar(text, texts)
    spec = {}
    for _ in ENDINGS:
        for key, pattern in ENDINGS:
            found = pattern.search(text)
            if found and key not in spec and text[:found.start()].strip():
                spec[key] = int(found.group(1))
                text = text[:found.start()].strip()
                break
    if re.match(r'raw\b', text, re.I) and text not in texts:
        spec['raw'] = True
        text = text[3:].strip()
    limit = re.fullmatch(r'(<=|>=|\u2264|\u2265)\s*(.+)', text)
    limits = [number_of(part) for part in text.split('..')] if '..' in text else []
    parts = BETWEEN.split(text)
    if limit and number_of(limit.group(2)) is not None:
        spec['max' if limit.group(1) in ('<=', '\u2264') else 'min'] = number_of(limit.group(2))
    elif len(limits) == 2 and None not in limits:
        spec['min'], spec['max'] = limits
    elif len(parts) == 2 and number_of(parts[0]) is not None and number_of(parts[1]) is not None:
        spec['equals'], spec['tolerance'] = map(number_of, parts)
    else:
        value = scalar(text, texts)
        if spec.get('raw') and (isinstance(value, bool) or not isinstance(value, (int, float))):
            return whole
        spec['equals'] = value
    return spec['equals'] if set(spec) == {'equals'} else spec


def format_set(value):
    if isinstance(value, dict):
        return f'raw {json.dumps(value["raw"])}' if set(value) == {'raw'} else json.dumps(value, ensure_ascii=False)
    return scalar_text(value)


def format_expect(value):
    if not isinstance(value, dict):
        return scalar_text(value)
    text, spec = '', dict(value)
    if spec.get('raw') is True:
        del spec['raw']
        text = 'raw '
    if 'equals' in spec:
        text += scalar_text(spec.pop('equals'))
        if 'tolerance' in spec:
            text += f' \u00b1 {json.dumps(spec.pop("tolerance"))}'
    elif {'min', 'max'} <= spec.keys():
        text += f'{json.dumps(spec.pop("min"))} .. {json.dumps(spec.pop("max"))}'
    elif 'min' in spec:
        text += f'>= {json.dumps(spec.pop("min"))}'
    elif 'max' in spec:
        text += f'<= {json.dumps(spec.pop("max"))}'
    for key, form in (('time_tolerance_ms', ', \u00b1 {} ms'), ('until_ms', ', until {} ms'),
                      ('within_ms', ', within {} ms')):
        if key in spec:
            text += form.format(json.dumps(spec.pop(key)))
    # What has no notation is shown as it is in the file.
    return text if text and not spec else json.dumps(value, ensure_ascii=False)


def parse_cell(part, text, texts=()):
    text = text.strip()
    if text.startswith('{'):
        try:
            return json.loads(text, object_pairs_hook=unique_object)
        except ValueError:
            return text
    return (parse_set if part == SET else parse_expect)(text, texts)


def format_cell(part, value):
    return (format_set if part == SET else format_expect)(value)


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
        spec = json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique_object)
        if not isinstance(spec, dict) or not isinstance(spec.get('steps'), list) or not spec['steps']:
            raise ValueError('it is not a test case with steps')
        before = -1
        for number, step in enumerate(spec['steps'], 1):
            time = step.get('time_ms') if isinstance(step, dict) else None
            if not isinstance(time, int) or isinstance(time, bool):
                raise ValueError(f'step {number} has no time_ms in whole milliseconds')
            if time <= before:
                raise ValueError(f'step {number} at {time} ms is not after the step before')
            if any(not isinstance(step.get(part, {}), dict) for part in (SET, EXPECT)):
                raise ValueError(f'set and expect of step {number} must be objects of signals')
            before = time
        return cls(spec)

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
        """The text of the file: a few lines per step, so that a comparison in Git shows the steps that changed."""
        def text(value):
            return json.dumps(value, ensure_ascii=False)

        lines = [f'  {text(key)}: {text(value)},' for key, value in self.head.items() if key != 'duration_ms']
        if 'duration_ms' in self.head:
            lines.append(f'  "duration_ms": {text(self.head["duration_ms"])},')
        steps = []
        for step in self.steps:
            data = step.data
            first = ', '.join(f'{text(key)}: {text(value)}' for key, value in data.items() if key not in (SET, EXPECT))
            steps.append(',\n     '.join([f'    {{{first}', *(f'"{part}": {text(data[part])}' for part in (SET, EXPECT)
                                                             if data.get(part))]) + '}')
        return '\n'.join(['{', *lines, '  "steps": [', ',\n'.join(steps), '  ]', '}', ''])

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
        order = ('description', 'requirement', 'time_tolerance_ms', 'tolerances')
        self._become(head=dict(sorted(head.items(), key=lambda item: order.index(item[0]) if item[0] in order else 9)))


def same_json(first, second):
    """Whether two JSON values are written alike; 1, 1.0 and true are equal in Python."""
    return json.dumps(first) == json.dumps(second)
