"""Test cases written by a person or a program: steps that set inputs, and what the outputs must then be.

A test case is one continuous run. An input keeps its value until a later step sets it again, and so does the state of
the components. The native replay only applies the inputs and records every value; the expected values are judged here,
on the record, because a check may cover a span of time or ask for a value to be reached.
"""
from bisect import bisect_right
from dataclasses import dataclass, field
from fractions import Fraction
import json
import math
import re

from sil_contract import INTEGER_RANGES, check, float32_number, number


LAST_TICK_MS = 2147483647
CHECK_KEYS = ('equals', 'tolerance', 'time_tolerance_ms', 'min', 'max', 'until_ms', 'within_ms', 'raw')
# Failed checks that are printed; the number of the others is given.
LISTED = 20


@dataclass
class Tolerances:
    """The tolerances of the command line, for what a test case leaves open."""

    # {name of a signal: physical value}
    values: dict = field(default_factory=dict)
    time_ms: int | None = None

    def __bool__(self):
        return bool(self.values) or self.time_ms is not None


def parse_tolerances(texts, time_ms):
    """Read the SIGNAL=VALUE texts and the milliseconds of the command line."""
    values = {}
    for text in texts or []:
        name, separator, value = (part.strip() for part in text.partition('='))
        check(separator and name, f'--tolerance {text}: write SIGNAL=VALUE')
        check(name not in values, f'--tolerance gives {name} twice')
        try:
            values[name] = exact(float(value))
        except ValueError:
            raise ValueError(f'--tolerance {text}: {value or "nothing"} is not a number') from None
        check(values[name] >= 0, f'--tolerance {text}: a tolerance must not be negative')
    return Tolerances(values, None if time_ms is None else number(time_ms, LAST_TICK_MS))


DRAFT = 'this test case is a draft: nobody has approved what it expects'


def is_test_case(spec):
    return isinstance(spec, dict) and 'steps' in spec


@dataclass
class Check:
    """What one signal must be: at one tick, at every tick of a span, or at one tick of it at least."""

    # The replay field, the index of its column in the record and that column.
    field: str
    index: int
    column: dict
    step: int
    first: int
    last: int
    # Whether one tick of the span is enough.
    reach: bool
    # The accepted raw values, both included; None is open.
    low: object
    high: object
    # The words for a report, and what puts the value of the run into the same units.
    text: str
    quantity: object
    # For the display: the raw value of an equality, or the physical limits.
    equals: object = None
    limits: tuple = (None, None)
    # The physical tolerance of an equality and the ticks that the value may come early or late, each with its origin.
    tolerance: float = 0
    tolerance_from: str = ''
    slack: int = 0
    slack_from: str = ''
    # The last tick as it was written: slack makes a check longer, a check after it may make it shorter.
    nominal: int = 0

    @property
    def due(self):
        """The tick from which on the value must stay, unless the run ends before."""
        return min(self.first + self.slack, self.last)

    def accepts(self, value):
        return (math.isfinite(value) and (self.low is None or value >= self.low)
                and (self.high is None or value <= self.high))

    def failing(self, values, available):
        """The ticks that fail; the last one of the span if the value was never reached."""
        def good(tick):
            return (available is None or available[tick]) and self.accepts(values[tick])

        if self.reach:
            return [] if any(good(tick) for tick in range(self.first, self.last + 1)) else [self.last]
        if self.slack:
            # The value that holds at the end must have come in time and stayed since.
            tick = self.last
            while tick >= max(self.first - self.slack, 0) and good(tick):
                tick -= 1
            if tick < self.due:
                return []
        return [tick for tick in range(self.due, self.last + 1) if not good(tick)]


@dataclass
class TestCase:
    ticks: int = 0
    # {replay field: [(tick, raw value), ...]}
    inputs: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)


def only(spec, allowed, required=()):
    """Refuse an object with a key that means nothing here; it would be ignored without a word."""
    check(isinstance(spec, dict), f'{json.dumps(spec)} is not an object')
    unknown, missing = [name for name in spec if name not in allowed], [name for name in required if name not in spec]
    check(not unknown, f'unknown {", ".join(unknown)}; allowed are {", ".join(allowed)}')
    check(not missing, f'{", ".join(missing)} is missing')


def exact(value):
    """The number that was written; the shortest decimal text of a float is what was meant."""
    check(isinstance(value, (int, float)) and not isinstance(value, bool), f'{json.dumps(value)} is not a number')
    check(math.isfinite(value), f'{value} is not finite')
    return Fraction(repr(value)) if isinstance(value, float) else Fraction(value)


def decimal(value):
    return str(int(value)) if value == int(value) and abs(value) < 10**15 else f'{float(value):.9g}'


def negative_zero(value):
    return isinstance(value, float) and value == 0 and math.copysign(1, value) < 0


def case_text(spec):
    """The text of a test case: a few lines per step, so that a comparison in Git shows the steps that changed."""
    def text(value):
        return json.dumps(value, ensure_ascii=False)

    lines = [f'  {text(key)}: {text(value)},' for key, value in spec.items() if key not in ('duration_ms', 'steps')]
    if 'duration_ms' in spec:
        lines.append(f'  "duration_ms": {text(spec["duration_ms"])},')
    steps = []
    for step in spec['steps']:
        first = ', '.join(f'{text(key)}: {text(value)}' for key, value in step.items() if key not in ('set', 'expect'))
        steps.append(',\n     '.join([f'    {{{first}', *(f'"{part}": {text(step[part])}' for part in ('set', 'expect')
                                                         if step.get(part))]) + '}')
    return '\n'.join(['{', *lines, '  "steps": [', ',\n'.join(steps), '  ]', '}', ''])


class Quantity:
    """The unit of one column: turns written values into raw ones and raw ones into text."""

    def __init__(self, column, texts, unknown=False):
        self.type, self.texts = column['type'], texts
        self.scaling = column['scaling']
        # Whether the physical value may differ from the raw one in a way that is not recorded.
        self.unknown = unknown and self.scaling is None
        # A converted log repeats its values many thousand times, and exact arithmetic is slow.
        self._known, self._factors = {}, None
        if self.type == 'boolean' and not texts:
            self.texts = {0: 'FALSE', 1: 'TRUE'}

    def factors(self):
        if self._factors is None:
            self._factors = self._read_factors()
        return self._factors

    def _read_factors(self):
        reason = 'its CompuMethod is not supported' if self.scaling == 'unsupported' else \
            'its physical scaling is not recorded' if self.unknown else ''
        check(not reason, f'{reason}; write the raw value: {{"raw": 7}} in set, "raw": true in expect')
        return (Fraction(0), Fraction(1), Fraction(1)) if self.scaling is None else tuple(map(Fraction, self.scaling))

    def to_raw(self, value):
        """The exact raw value, not yet rounded or limited to the type."""
        if isinstance(value, bool):
            check(self.type == 'boolean', f'{json.dumps(value)} needs a boolean signal, this one is {self.type}')
            return Fraction(int(value))
        if isinstance(value, str):
            found = [raw for raw, text in self.texts.items() if text == value]
            known = ', '.join(list(self.texts.values())[:8])
            check(found, f'{json.dumps(value)} is not one of its texts' + (f' ({known})' if known else ', it has none'))
            check(len(found) == 1, f'{json.dumps(value)} stands for several values: {", ".join(map(str, found))}')
            return Fraction(found[0])
        n0, n1, d0 = self.factors()
        return (exact(value) * d0 - n0) / n1

    def physical(self, raw):
        if not isinstance(self.scaling, (list, tuple)):
            return raw
        n0, n1, d0 = self.factors()
        return float((n0 + n1 * Fraction(raw)) / d0)

    def show(self, raw):
        """A raw value as it is read in a report."""
        if not math.isfinite(raw):
            return str(raw)
        if raw in self.texts:
            return self.texts[raw]
        return decimal(self.physical(raw))

    def written(self, raw):
        """The value that a test case writes for a raw one and that is read back as exactly the same."""
        if negative_zero(raw) and self.type == 'float32':
            return raw if self.scaling is None and not self.unknown else {'raw': raw}
        text = self.texts.get(raw)
        if self.type == 'boolean' and text in (None, 'FALSE', 'TRUE'):
            return bool(raw)
        if text is not None and list(self.texts.values()).count(text) == 1:
            return text
        if self.scaling != 'unsupported' and not self.unknown:
            n0, n1, d0 = self.factors()
            value = (n0 + n1 * Fraction(raw)) / d0
            shown = [int(value)] if value.denominator == 1 else \
                [float(f'{float(value):.{digits}g}') for digits in (6, 9, 12, 17)]
            for candidate in shown:
                try:
                    if self.single(candidate) == raw:
                        return candidate
                except ValueError:
                    pass
        return {'raw': raw}

    def single(self, value):
        """The one raw value that a written value stands for; one that the type cannot hold is an error."""
        if negative_zero(value) and self.type == 'float32' and self.scaling is None and not self.unknown:
            # Exact arithmetic knows no sign of zero.
            return value
        # True equals 1, but they do not mean the same.
        key = type(value), value
        if isinstance(value, (bool, int, float, str)):
            if key not in self._known:
                self._known[key] = self._single(value)
            return self._known[key]
        return self._single(value)

    def _single(self, value):
        raw = self.to_raw(value)
        if self.type == 'float32':
            try:
                return float32_number(float(raw))
            except OverflowError as exc:
                raise ValueError(f'{json.dumps(value)} is outside the range of float32') from exc
        nearest = round(raw)
        low, high = INTEGER_RANGES[self.type]
        if not low <= nearest <= high:
            ends = sorted((self.physical(low), self.physical(high)))
            raise ValueError(f'{json.dumps(value)} is outside the range {decimal(ends[0])} to {decimal(ends[1])}')
        if abs(raw - nearest) > Fraction(1, 1000000):
            around = sorted(self.physical(item) for item in (math.floor(raw), math.ceil(raw)))
            raise ValueError(f'{json.dumps(value)} cannot be represented; the nearest values are '
                             f'{decimal(around[0])} and {decimal(around[1])}')
        return nearest


def find_problems(spec, names, tick):
    """Return [(text, place)] for a test case that is being written, by the rules of a run."""
    reader = Reader(names.fields, names.model, tick, names=names)
    try:
        reader.read(spec)
    except (ValueError, TypeError, KeyError) as exc:
        if not reader.problems:
            return [(str(exc), None)]
    return list(zip(reader.problems, reader.places))


class Names:
    """The signals of a composition as a test case names them."""

    def __init__(self, fields, model):
        self.fields, self.model = fields, model
        self.columns = [*model['columns'], *model['irv_columns']]
        self.inputs = {column['name'] if column['kind'] == 'stub' else f'set.{column["name"]}': column
                       for column in self.columns if column['role'] == 'input'}
        self.initial = {signal.get('column', f'set.{name}'): signal['initial']
                        for name, signal in [*model['signals'], *model.get('stubs', [])]}
        self.texts, self.unknown, self._quantities = {}, set(), {}
        description = model['description']
        for signal in description['signals']:
            self._texts(signal, [('signal', name) for name in signal['columns']])
        for irv in description['irvs']:
            self._texts(irv, [('irv', irv['column'])])
        for service in description['services']:
            for client in service['clients']:
                for argument in client['arguments']:
                    prefix = f'{client["endpoint"]}.{argument["name"]}'
                    self._texts(argument, [('call', f'in.{prefix}'), ('call', f'out.{prefix}'),
                                           ('stub', f'out.{service["name"]}.{argument["name"]}')])

    def _texts(self, entry, names):
        if entry.get('raw_only'):
            self.unknown.update(names)
        if entry.get('enum'):
            self.texts.update({name: {int(raw): text for raw, text in entry['enum']} for name in names})

    def quantity(self, column, raw=False):
        """The units of a column; raw takes the numbers as the code holds them."""
        kind = column['kind'], column['name']
        if (kind, raw) not in self._quantities:
            self._quantities[kind, raw] = self._quantity(column, kind, raw)
        return self._quantities[kind, raw]

    def _quantity(self, column, kind, raw):
        if raw:
            return Quantity({**column, 'scaling': None}, {})
        # The description names an argument or a signal as a whole, a column one member of it.
        ends = [found.start() for found in re.finditer(r'[.\[]', column['name'])]
        unknown = kind in self.unknown or any((kind[0], column['name'][:end]) in self.unknown for end in ends)
        return Quantity(column, self.texts.get(kind, {}), unknown)

    def find(self, name, prefix):
        from sil_scenarios import unknown_fields

        full = name if prefix == 'set.' and name in self.fields and name.startswith(('out.', 'status.')) \
            else prefix + name
        if prefix == 'set.' and full not in self.fields and f'expect.{name}' in self.fields:
            raise ValueError(f'{name} is written by a component, so it cannot be set')
        if full not in self.fields:
            raise ValueError(unknown_fields([full], self.fields).replace('Unknown field', 'unknown signal')
                             .replace(prefix, ''))
        return full


class Reader:
    """Read the steps and collect every problem, so that one message names all of them."""

    def __init__(self, fields, model, tick, tolerances=None, names=None):
        self.names, self.tick = names or Names(fields, model), tick
        self.model, self.problems, self.test = model, [], TestCase()
        # Per problem the place that an editor marks: (number of the step, its part, signal) or None.
        self.places, self.place = [], None
        # {replay field: (physical value, its origin)} and the same for ticks; '' stands for every signal.
        self.values, self.slacks = {}, {}
        self.outside = tolerances or Tolerances()

    def attempt(self, where, action, *arguments):
        try:
            return action(*arguments)
        except (ValueError, TypeError, OverflowError) as exc:
            self.problem(f'{where}: {exc}', self.place)
            return None

    def problem(self, text, place=None):
        self.problems.append(text)
        self.places.append(place)

    def time(self, value, what):
        check(isinstance(value, int) and not isinstance(value, bool), f'{what} must be whole milliseconds')
        time = number(value, LAST_TICK_MS)
        check(time % self.tick == 0, f'{what} {time} is not a multiple of the base tick of {self.tick} ms')
        return time // self.tick

    def read(self, spec):
        only(spec, ('description', 'requirement', 'steps', 'duration_ms', 'tolerances', 'time_tolerance_ms',
                    'draft'))
        check(isinstance(spec.get('draft', False), bool), 'draft must be true or false')
        for name in ('description', 'requirement'):
            check(isinstance(spec.get(name, ''), str), f'{name} must be a text')
        check(isinstance(spec['steps'], list) and spec['steps'], 'steps must be a list with one step at least')
        self.defaults(spec)
        previous, last = -1, 0
        for position, step in enumerate(spec['steps'], 1):
            self.place = position, 'time_ms', ''
            start = self.attempt(f'step {position}', self.start, step, previous)
            if start is None:
                continue
            previous = start
            last = max(last, start)
            where = f'step {position} ({start * self.tick} ms)'
            for name, value in step.get('set', {}).items():
                self.place = position, 'set', name
                self.attempt(f'{where}, set {name}', self.set, start, name, value)
            for name, value in step.get('expect', {}).items():
                self.place = position, 'expect', name
                found = self.attempt(f'{where}, expect {name}', self.expect, position, start, name, value)
                if found:
                    last = max(last, found.nominal if found.slack_from == 'command line' else found.last)
        self.place = None
        self.test.ticks = last + 1
        if 'duration_ms' in spec:
            ticks = self.attempt('duration_ms', self.time, spec['duration_ms'], 'the duration')
            if ticks is not None and ticks <= last:
                self.problem(f'duration_ms: the last step or check is at {last * self.tick} ms, so the test '
                                     f'must last {(last + 1) * self.tick} ms at least')
            self.test.ticks = ticks or self.test.ticks
        self.separate()
        for item in self.test.checks:
            # A tolerance of the command line must not change how long the run lasts.
            item.last = min(item.last, self.test.ticks - 1)
        self.complete()
        if self.problems:
            count = len(self.problems)
            raise ValueError('\n  '.join([f'{count} problem{"s" * (count > 1)} in the test case', *self.problems]))
        return self.test

    def defaults(self, spec):
        """Read the tolerances that hold where a check gives none: the test case goes before the command line."""
        for name, value in self.outside.values.items():
            self.attempt(f'--tolerance {name}', self.default_value, name, value, 'command line')
        if self.outside.time_ms is not None:
            ticks = self.attempt('--time-tolerance-ms', self.time, self.outside.time_ms, 'the time tolerance')
            self.slacks[''] = ticks or 0, 'command line'
        if 'time_tolerance_ms' in spec:
            ticks = self.attempt('time_tolerance_ms', self.time, spec['time_tolerance_ms'], 'the time tolerance')
            self.slacks[''] = ticks or 0, 'test case'
        given = spec.get('tolerances', {})
        check(isinstance(given, dict), 'tolerances must be an object of signals')
        for name, entry in given.items():
            self.attempt(f'tolerances, {name}', self.default, name, entry)

    def default(self, name, entry):
        only(entry, ('value', 'time_ms'))
        check(entry, 'give value, time_ms or both')
        full = self.names.find(name, 'expect.')
        if 'time_ms' in entry:
            self.slacks[full] = self.time(entry['time_ms'], 'time_ms'), 'test case'
        if 'value' in entry:
            self.default_value(name, exact(entry['value']), 'test case')

    def default_value(self, name, value, origin):
        full = self.names.find(name, 'expect.')
        self.not_exact(self.names.columns[self.model['expected'][full]])
        check(value >= 0, 'a tolerance must not be negative')
        self.values[full] = value, origin

    def not_exact(self, column):
        check(column['type'] != 'boolean', 'a boolean is compared exactly')
        check(not self.names.quantity(column).texts, 'an enumeration is compared exactly')

    def separate(self):
        """Let every check end before the time in which the next one of its signal may already come true.

        A check that reaches into a later one is meant to hold together with it, such as a limit for the whole run,
        and stays as it is.
        """
        by_field = {}
        for item in self.test.checks:
            by_field.setdefault(item.field, []).append(item)
        for items in by_field.values():
            # The check of every position or later that may come true first.
            earliest = list(items)
            for position in range(len(items) - 2, -1, -1):
                if earliest[position + 1].first - earliest[position + 1].slack < items[position].first - items[position].slack:
                    earliest[position] = earliest[position + 1]
            starts = [item.first for item in items]
            for item in items:
                position = bisect_right(starts, item.nominal)
                if item.reach or position == len(items):
                    continue
                other = earliest[position]
                end = other.first - other.slack - 1
                if item.first + item.slack > end:
                    self.problem(
                        f'expect {item.field.removeprefix("expect.")}: the time tolerances of step {item.step} '
                        f'({item.first * self.tick} ms, {item.slack * self.tick} ms) and step {other.step} '
                        f'({other.first * self.tick} ms, {other.slack * self.tick} ms) overlap; '
                        'make one of them smaller', (item.step, 'expect', item.field.removeprefix('expect.')))
                item.last = min(item.last, end)

    def start(self, step, previous):
        only(step, ('time_ms', 'set', 'expect', 'comment'), ('time_ms',))
        for name in ('set', 'expect'):
            check(isinstance(step.get(name, {}), dict), f'{name} must be an object of signals')
        start = self.time(step['time_ms'], 'time_ms')
        check(start > previous, f'time_ms {step["time_ms"]} is not after the step before')
        return start

    def set(self, start, name, value):
        full = self.names.find(name, 'set.')
        field = self.names.fields[full]
        if full.startswith('status.'):
            check(isinstance(value, int) and not isinstance(value, bool), 'a status must be a whole number')
            raw = number(value, field.limit)
        else:
            given = isinstance(value, dict)
            if given:
                only(value, ('raw',), ('raw',))
            raw = self.names.quantity(self.names.inputs[full], given).single(value['raw'] if given else value)
        self.test.inputs.setdefault(full, []).append((start, raw))

    def expect(self, position, start, name, value):
        full = self.names.find(name, 'expect.')
        index = self.model['expected'][full]
        column = self.names.columns[index]
        spec = value if isinstance(value, dict) else {'equals': value}
        only(spec, CHECK_KEYS)
        check(isinstance(spec.get('raw', True), bool), 'raw must be true or false')
        quantity = self.names.quantity(column, spec.get('raw', False))
        check(('equals' in spec) != bool({'min', 'max'} & spec.keys()), 'give either equals, or min and max')
        check('tolerance' not in spec or 'equals' in spec, 'tolerance belongs to equals')
        check(not {'until_ms', 'within_ms'} <= spec.keys(), 'give either until_ms or within_ms')
        last, reach = start, 'within_ms' in spec
        check(not reach or 'time_tolerance_ms' not in spec, 'within_ms already gives the time that the value may take')
        if reach:
            last = start + self.time(spec['within_ms'], 'within_ms')
        elif 'until_ms' in spec:
            last = self.time(spec['until_ms'], 'until_ms')
            check(last >= start, 'until_ms is before the step')
        slack, slack_from = 0, ''
        if 'time_tolerance_ms' in spec:
            slack, slack_from = self.time(spec['time_tolerance_ms'], 'time_tolerance_ms'), 'step'
        elif not reach:
            slack, slack_from = self.slacks.get(full) or self.slacks.get('', (0, ''))
        nominal, tolerance, tolerance_from = last, 0, ''
        equals, limits = None, (None, None)
        if 'equals' in spec:
            wanted = spec['equals']
            if 'tolerance' in spec:
                tolerance, tolerance_from = exact(spec['tolerance']), 'step'
            elif full in self.values and not isinstance(wanted, (bool, str)):
                tolerance, tolerance_from = self.values[full]
                check(not tolerance or not spec.get('raw'),
                      f'the tolerance of the {tolerance_from} is physical; give a raw one in this check')
            check(tolerance >= 0, 'tolerance must not be negative')
            if tolerance:
                check(not isinstance(wanted, (bool, str)), 'a tolerance needs a number')
                self.not_exact(column)
                middle = exact(wanted)
                low, high = (self.between(quantity, middle - tolerance, middle + tolerance))
                # Only drawn, so the nearest raw value will do.
                raw = quantity.to_raw(wanted)
                equals = float32_number(float(raw)) if quantity.type == 'float32' else \
                    min(max(round(raw), INTEGER_RANGES[quantity.type][0]), INTEGER_RANGES[quantity.type][1])
                text = f'{decimal(middle)} +/- {decimal(tolerance)}'
            else:
                low = high = equals = quantity.single(wanted)
                text = quantity.show(equals)
        else:
            limits = tuple(None if name not in spec else exact(spec[name]) for name in ('min', 'max'))
            check(None in limits or limits[0] <= limits[1], 'min is above max')
            low, high = self.between(quantity, *limits)
            text = ' and '.join(f'at {word} {decimal(value)}' for word, value in zip(('least', 'most'), limits)
                                if value is not None)
            if spec.get('raw'):
                # The display has physical limits; a falling scaling turns them around.
                shown = self.names.quantity(column)
                limits = [None if value is None else shown.physical(value) for value in limits]
                if isinstance(shown.scaling, (list, tuple)) and shown.factors()[1] * shown.factors()[2] < 0:
                    limits.reverse()
            limits = tuple(None if value is None else float(value) for value in limits)
        if spec.get('raw'):
            text += ' (raw)'
            shown = self.names.quantity(column)
            if isinstance(shown.scaling, (list, tuple)):
                tolerance *= abs(shown.factors()[1] / shown.factors()[2])
        if slack:
            text += f', time +/- {slack * self.tick} ms'
        result = Check(full, index, column, position, start, max(last, start + slack), reach, low, high, text, quantity,
                       equals, limits, float(tolerance), tolerance_from, slack, slack_from, nominal)
        self.test.checks.append(result)
        return result

    @staticmethod
    def between(quantity, low, high):
        """Physical limits, None being open, as the smallest and largest accepted raw value."""
        n0, n1, d0 = quantity.factors()
        ends = [None if value is None else (value * d0 - n0) / n1 for value in (low, high)]
        if n1 * d0 < 0:
            ends.reverse()
        if quantity.type == 'float32':
            # Rounded like every float32 value, so that a limit accepts the value that is written the same way.
            result = [None if end is None else float32_number(float(end)) for end in ends]
        else:
            result = [None if ends[0] is None else math.ceil(ends[0]),
                      None if ends[1] is None else math.floor(ends[1])]
        check(None in result or result[0] <= result[1], 'the signal has no value between these limits')
        return result

    def complete(self):
        """Every response without a default needs a value from the start, and so does an input without one value."""
        needed = {name for name, item in self.names.fields.items() if item.required} | {
            name for name in self.test.inputs if self.names.initial.get(name) is None}
        for name in sorted(needed):
            changes = self.test.inputs.get(name)
            if not changes or changes[0][0]:
                shown = name.removeprefix('set.')
                self.problem(f'{shown} needs a value at 0 ms', (1, 'set', shown))


def tolerance_notes(checks, tick_ms):
    """Name every tolerance that was used and where it came from: a wide one turns a FAIL into a PASS."""
    used = {}
    for item in checks:
        for kind, amount, origin in (('value', item.tolerance, item.tolerance_from),
                                     ('time', item.slack * tick_ms, item.slack_from)):
            if amount:
                text = f'{kind} +/- {decimal(amount)}' + (' ms' if kind == 'time' else '')
                used.setdefault(item.field, {}).setdefault((text, origin), []).append(str(item.step))
    notes = []
    for name, found in used.items():
        parts = []
        for (text, origin), steps in found.items():
            if origin == 'step':
                more = f' and {len(steps) - 5} more' if len(steps) > 5 else ''
                origin = f'step{"s" * (len(steps) > 1)} {", ".join(steps[:5])}{more}'
            parts.append(f'{text} ({origin})')
        notes.append(f'tolerance of {name.removeprefix("expect.")}: {"; ".join(parts)}')
    return notes


def write_test_dataset(spec, dataset, fields, model, tick, hashes, tolerances=None):
    """Write the inputs of one test case as a replay dataset and return what the run has to know about it."""
    from sil_logs import write_rows
    from sil_scenarios import ScenarioData

    check(model is not None, 'A test case needs a composition project')
    check(model.get('test_cases'), 'This work directory was generated by an older version that cannot run test cases; '
                                   'regenerate it')
    reader = Reader(fields, model, tick, tolerances)
    test = reader.read(spec)
    columns, changes, notes = {}, {}, []
    # Columns follow the order of the composition, so that equal inputs give equal datasets.
    for name in fields:
        if name not in test.inputs:
            continue
        first = test.inputs[name][0]
        columns[name] = first[1] if first[0] == 0 else reader.names.initial[name]
        if first[0]:
            quantity = reader.names.quantity(reader.names.inputs[name]) if name in reader.names.inputs else None
            held = quantity.show(columns[name]) if quantity else columns[name]
            notes.append(f'input {name.removeprefix("set.")} is held at {held} until it is first set at '
                         f'{first[0] * tick} ms')
        for start, raw in test.inputs[name]:
            changes.setdefault(start, {})[len(columns) - 1] = raw
    notes += tolerance_notes(test.checks, tick)
    if spec.get('draft'):
        notes.append(DRAFT)
    write_rows(dataset, fields, columns, changes, test.ticks)
    return ScenarioData(list(columns), test.ticks, expected=False, notes=notes, hashes=hashes, checks=test.checks)


def judge(checks, rows, ticks, columns, tick_ms):
    """Return ({position of a check: its failing ticks}, the lines of a report) for the record of a run."""
    from sil_result import available_ticks, column_bytes, column_offsets, unpack

    offsets, size = column_offsets(columns)
    loaded, failed, lines = {}, {}, []
    for position, item in enumerate(checks):
        if item.index not in loaded:
            column = item.column
            loaded[item.index] = (unpack(column_bytes(rows, size, offsets[item.index], column['width']), column['type']),
                                  available_ticks(columns, rows, offsets, size, column))
        values, available = loaded[item.index]
        bad = item.failing(values, available)
        if bad:
            failed[position] = bad
    order = sorted(failed, key=lambda position: failed[position][0])
    for position in order[:LISTED]:
        item, bad = checks[position], failed[position]
        values, available = loaded[item.index]
        tick = bad[0]
        name = item.field.removeprefix('expect.')
        if available is not None and not available[tick]:
            value = 'has no value'
        else:
            value = f'is {item.quantity.show(values[tick])}'
        line = f'FAIL {tick * tick_ms} ms {name} {value}, expected {item.text}'
        if item.reach:
            line += f' within {(item.last - item.first) * tick_ms} ms, never reached'
        elif item.slack and item.due < item.first + item.slack and item.due == item.last:
            line += f'; the run ends at {item.last * tick_ms} ms, before the time tolerance does'
        elif len(bad) > 1:
            line += f'; {len(bad)} ticks fail up to {bad[-1] * tick_ms} ms'
        lines.append(f'{line} (step {item.step})')
    if len(order) > LISTED:
        lines.append(f'... and {len(order) - LISTED} more failed checks')
    return failed, lines


class TestJudge:
    """Judge the test cases of one replay on their records."""

    def __init__(self, state, scenarios, datasets, record):
        # record(index) is the path of the record of a scenario.
        self.state, self.scenarios, self.datasets, self.record = state, scenarios, datasets, record

    def process(self, index, native):
        """Return (verdict on the expected values, lines); native is that of the program itself."""
        from sil_baseline import read_record

        data = self.datasets[index]
        if data.checks is None or native == 'FAIL':
            return native, []
        if not data.checks:
            return 'NOT CHECKED', ['NOT CHECKED: the test case expects nothing']
        model = self.state['model']
        columns = [*model['columns'], *model['irv_columns']]
        try:
            rows, ticks = read_record(self.record(index), columns)
            check(ticks == data.ticks, 'The record of the replay is incomplete')
        except (OSError, ValueError) as exc:
            return 'FAIL', [f'FAIL {exc}']
        data.failed, lines = judge(data.checks, rows, ticks, columns, self.state['tick'])
        if data.failed:
            return 'FAIL', lines
        count = len(data.checks)
        return 'PASS', [f'PASS {count} check{"s" * (count > 1)}']
