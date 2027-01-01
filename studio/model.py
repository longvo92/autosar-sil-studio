"""The content of one result file for the views: values, texts, mismatches, schedule and connections. No Qt.

The application judges and compares nothing itself; mismatching and changed ticks come from the result file.
"""
from collections import Counter
from dataclasses import dataclass, field
import math

import numpy as np

from sil_result import read_result
from studio.recorded import digest


DTYPES = {'uint8': '<u1', 'boolean': '<u1', 'sint8': '<i1', 'uint16': '<u2', 'sint16': '<i2', 'uint32': '<u4',
          'sint32': '<i4', 'float32': '<f4', 'float64': '<f8'}
BOOLEAN_TEXTS = {0: 'FALSE', 1: 'TRUE'}
MISMATCH, CHANGE = 'mismatch', 'change'
# When a component read a value, seen from the one that wrote it in the same tick.
AFTER, BEFORE, MIXED, UNKNOWN = 'after', 'before', 'mixed', 'unknown'
# What has readers by its connection, but none whose code reads it.
UNREAD = 'Not read'
# The groups of the signal list: what the scenario sets, and below a component its variables and calls.
INPUTS_OF_SCENARIO, IRVS, CALLS, STUBS = 'Scenario inputs', 'IRVs', 'Calls', 'Stub responses'


@dataclass(eq=False)
class Column:
    """One recorded value of a tick, or one series of logged samples without a recorded value."""

    index: int
    key: str
    kind: str
    name: str
    role: str
    type: str
    scaling: object = None
    count: str | None = None
    status: str | None = None
    unit: str = ''
    enum: dict = field(default_factory=dict)
    # The connection, inter-runnable variable or endpoint that the value belongs to, and its components.
    signal: str = ''
    writer: str | None = None
    readers: tuple = ()
    # Components that are connected to the signal but have no code that reads it.
    unread: tuple = ()
    # The component, only where the name alone would not tell two columns apart.
    qualifier: str = ''

    @property
    def scaled(self):
        return isinstance(self.scaling, list)

    @property
    def is_float(self):
        return self.type == 'float32'

    @property
    def label(self):
        return f'{self.qualifier}.{self.short_label}' if self.qualifier else self.short_label

    @property
    def short_label(self):
        if self.kind == 'call':
            what, _, rest = self.name.partition('.')
            _, _, rest = rest.partition('.')
            port, _, rest = rest.partition('.')
            operation, _, argument = rest.partition('.')
            return f'{port}.{operation} {what} {argument}'.rstrip()
        if self.kind == 'irv':
            return self.name.partition('.')[2]
        if self.kind == 'stub':
            what, _, rest = self.name.partition('.')
            return f'{rest} response {what}'
        return self.name


@dataclass(frozen=True)
class Sample:
    """What one column shows at one tick; None where there is nothing."""

    raw: object = None
    physical: float | None = None
    text: str = ''
    expected: float | None = None
    baseline: float | None = None
    logged: float | None = None
    logged_ms: float | None = None


@dataclass(frozen=True)
class Call:
    endpoint: str
    instance: str
    service: str
    count: int
    status: int | None
    arguments: tuple


def same(first, second):
    # A NaN that stays a NaN has not changed.
    return first == second or (first != first and second != second)


def column_key(kind, name):
    return f'{kind}:{name}'


def physical_values(scaling, raw):
    """Turn raw values into physical ones; raw values without scaling are physical."""
    if not isinstance(scaling, list):
        return raw
    n0, n1, d0 = map(float, scaling)
    return (n0 + n1 * raw) / d0


def raw_values(scaling, physical):
    if not isinstance(scaling, list):
        return physical
    n0, n1, d0 = map(float, scaling)
    return (physical * d0 - n0) / n1


def number_text(value, digits=10):
    if value is None:
        return ''
    value = float(value)
    if not np.isfinite(value):
        return str(value)
    if value.is_integer() and abs(value) < 1e15:
        return str(int(value))
    return f'{value:.{digits}g}'


def decimate(values, start, stop, bins):
    """Return (tick positions, values) that draw the sample-and-hold line of values[start:stop] on bins pixels.

    A short range is drawn step by step. A long one keeps the first, smallest, largest and last value of every
    bin, so that no peak disappears. No bin is wider than a pixel, so there are up to twice as many as pixels
    and no column of the picture stays empty. NaN makes a gap only where it fills a bin; the scope marks the others.
    """
    values = values[start:stop]
    count = len(values)
    if count <= 0:
        return np.empty(0), np.empty(0)
    bins = max(1, int(bins))
    if count <= 2 * bins:
        ticks = np.repeat(np.arange(start, start + count + 1), 2)[1:-1]
        return ticks.astype(float), np.repeat(values, 2)
    # Whole ticks, rounded down: a bin that is one tick wider than its neighbors would skip a pixel column.
    edges = np.append(np.arange(0, count, count // bins, dtype=np.int64), count)
    bins = len(edges) - 1
    low = np.fmin.reduceat(values, edges[:-1])
    high = np.fmax.reduceat(values, edges[:-1])
    first, last = values[edges[:-1]], values[edges[1:] - 1]
    first = np.where(np.isnan(first), low, first)
    last = np.where(np.isnan(last), high, last)
    ticks = np.repeat((start + edges[:-1]).astype(float), 5)
    ticks[4::5] = start + edges[1:]
    result = np.empty(5 * bins)
    for offset, part in enumerate((first, low, high, last, last)):
        result[offset::5] = part
    return ticks, result


def read_order(order, served, writer, reader):
    """Whether reader ran AFTER writer in a tick and so used the value of that tick, BEFORE it, or MIXED; UNKNOWN if
    one of them also ran as a server. order names the component of every scheduled runnable that ran, in the order in
    which they ran; served the components whose server functions were called, at times that order does not show."""
    reads = [position for position, instance in enumerate(order) if instance == reader]
    writes = [position for position, instance in enumerate(order) if instance == writer]
    if (reads or reader in served) and (writes or writer in served) and served & {reader, writer}:
        return UNKNOWN
    if not reads or not writes or min(reads) > max(writes):
        return AFTER
    return BEFORE if max(reads) < min(writes) else MIXED


def spans(ticks):
    """Join consecutive ticks into (start, end) pairs, end excluded."""
    ticks = np.asarray(ticks, dtype=np.int64)
    if not len(ticks):
        return np.empty((0, 2), dtype=np.int64)
    breaks = np.flatnonzero(np.diff(ticks) > 1)
    starts = ticks[np.concatenate(([0], breaks + 1))]
    ends = ticks[np.concatenate((breaks, [len(ticks) - 1]))] + 1
    return np.column_stack((starts, ends))


def merge_spans(pairs, gap):
    """Join spans that are at most gap apart, for drawing."""
    if len(pairs) < 2:
        return pairs
    breaks = np.flatnonzero(pairs[1:, 0] - pairs[:-1, 1] > gap)
    starts = pairs[np.concatenate(([0], breaks + 1)), 0]
    ends = pairs[np.concatenate((breaks, [len(pairs) - 1])), 1]
    return np.column_stack((starts, ends))


class Run:
    """One result file."""

    def __init__(self, metadata, entries):
        self.metadata, self.entries = metadata, entries
        # The SHA-256 of the file that it was read from; see load.
        self.sha = None
        # A copy for display that holds nothing to compare with; see without_comparison.
        self.plot_only = False
        self.verdict = metadata['verdict']
        self.ticks, self.tick_ms = metadata['ticks'], metadata['tick_ms']
        self.warmup_ms = metadata['warmup_ms']
        self.assumptions, self.messages = metadata['assumptions'], metadata['messages']
        self.composition = metadata['composition']
        self.baseline_info = metadata['baseline']
        self.signals = {signal['name']: signal for signal in self.composition['signals']}
        self._cache = {}
        self.columns, self._offsets = [], []
        offset = 0
        for index, spec in enumerate(metadata['columns']):
            self.columns.append(Column(index, column_key(spec['kind'], spec['name']), spec['kind'], spec['name'],
                                       spec['role'], spec['type'], spec['scaling'], spec['count'], spec['status']))
            self._offsets.append(offset)
            offset += spec['width']
        self._row_size = offset
        self._rows = np.frombuffer(entries['rows'], dtype=np.uint8).reshape(self.ticks, offset)
        self.by_key = {column.key: column for column in self.columns}
        self._describe()
        # (direction, endpoint) to the (argument name, column) pairs of its calls.
        self._arguments = {}
        for column in self.columns:
            if column.kind == 'call':
                direction, _, rest = column.name.partition('.')
                if direction in ('in', 'out'):
                    instance, port, operation, argument = rest.split('.', 3)
                    self._arguments.setdefault((direction, f'{instance}.{port}.{operation}'), []).append(
                        (argument, column))
        self._expected = {item['column']: item for item in metadata['expected']}
        self._mismatches = {item['column']: item for item in metadata['mismatches']}
        self._baseline = {item['column']: item for item in (self.baseline_info or {}).get('columns', ())}
        self._held = {item['column']: item['spans'] for item in metadata['held']}
        self._add_logged()
        self._qualify_labels()

    @classmethod
    def load(cls, path):
        # Before the reading, so that a file that changes meanwhile no longer matches what is kept of it.
        try:
            sha = digest(path)
        except OSError:
            # The reader says what is wrong with the file.
            sha = None
        metadata, entries = read_result(path)
        try:
            run = cls(metadata, entries)
            run.sha = sha
            return run
        except (KeyError, TypeError, IndexError, ValueError) as exc:
            raise ValueError(f'Damaged result {path}: {exc!r}') from exc

    def without_comparison(self):
        """The same values with nothing that they were compared with, for plot-only display. The verdict stays that of
        the engine: whoever shows this copy must not present it."""
        run = Run({**self.metadata, 'expected': [], 'mismatches': [], 'baseline': None}, self.entries)
        run.sha, run.plot_only = self.sha, True
        return run

    def _describe(self):
        """Attach the connection, the components, the unit and the texts to every column."""
        def texts(entry, type_name):
            enum = {int(raw): text for raw, text in entry.get('enum') or ()}
            return entry.get('unit') or '', enum or (dict(BOOLEAN_TEXTS) if type_name == 'boolean' else {})

        def apply(column, entry, signal, writer, readers):
            column.signal, column.writer, column.readers = signal, writer, tuple(readers)
            column.unit, column.enum = texts(entry, column.type)

        for signal in self.composition['signals']:
            for name in signal['columns']:
                column = self.by_key[column_key('signal', name)]
                apply(column, signal, signal['name'], signal['writer'], self.readers(signal['name']))
                column.unread = tuple(signal.get('unread', ()))
        for irv in self.composition['irvs']:
            apply(self.by_key[column_key('irv', irv['column'])], irv, irv['column'], irv['instance'],
                  [irv['instance']])
        for service in self.composition['services']:
            for client in service['clients']:
                endpoint, instance = client['endpoint'], client['instance']
                arguments = {argument['name']: argument for argument in client['arguments']}
                for column in self.columns:
                    if column.kind != 'call':
                        continue
                    what, _, rest = column.name.partition('.')
                    if what in ('count', 'status'):
                        if rest == endpoint:
                            apply(column, {}, endpoint, instance, [instance])
                    elif rest.startswith(endpoint + '.'):
                        argument = rest[len(endpoint) + 1:].split('.')[0].split('[')[0]
                        apply(column, arguments.get(argument, {}), endpoint, instance, [instance])
            for column in self.columns:
                if column.kind == 'stub' and column.name.split('.')[1].split('[')[0] == service['name']:
                    argument = column.name.split('.')[2].split('[')[0] if column.name.startswith('out.') else ''
                    first = {a['name']: a for a in service['clients'][0]['arguments']}
                    apply(column, first.get(argument, {}), service['name'], None,
                          [client['instance'] for client in service['clients']])

    def _qualify_labels(self):
        """Two instances of a component have calls and variables of the same name."""
        labels = Counter(column.short_label for column in self.columns)
        for column in self.columns:
            if column.kind in ('call', 'irv') and labels[column.short_label] > 1:
                column.qualifier = column.name.split('.')[1 if column.kind == 'call' else 0]

    def _add_logged(self):
        """Logged outputs belong to the column of the signal with their name, or stand on their own."""
        self._logged = {}
        for item in self.metadata['logged']:
            times = np.frombuffer(self.entries[item['times']], dtype='<f8')
            values = np.frombuffer(self.entries[item['values']], dtype='<f8')
            column = self.by_key.get(column_key('signal', item['name']))
            if column is None:
                column = Column(len(self.columns), column_key('logged', item['name']), 'logged', item['name'],
                                'logged', 'float64', signal=item['name'])
                self.columns.append(column)
                self.by_key[column.key] = column
            self._logged[column.index] = times, values

    # -- time -------------------------------------------------------------------------

    def time_ms(self, tick):
        return tick * self.tick_ms

    def tick_at(self, ms):
        """The tick whose value holds at this time, limited to the run."""
        return int(min(max(ms // self.tick_ms, 0), self.ticks - 1))

    @property
    def duration_ms(self):
        return self.ticks * self.tick_ms

    # -- values -----------------------------------------------------------------------

    def values(self, column):
        """Raw values of every tick in the type of the column; None for a series that is only logged."""
        if column.kind == 'logged':
            return None
        key = 'values', column.index
        if key not in self._cache:
            width = self.metadata['columns'][column.index]['width']
            offset = self._offsets[column.index]
            data = self._rows[:, offset:offset + width].copy()
            self._cache[key] = data.reshape(-1).view(DTYPES[column.type])
        return self._cache[key]

    def available(self, column):
        """Per tick whether the value exists, or None if it always does; a call may give a value none."""
        result = None
        for name, exists in ((column.count, lambda values: values > 0), (column.status, lambda values: values == 0)):
            if name and name != column.name:
                flags = exists(self.values(self.by_key[column_key('call', name)]))
                result = flags if result is None else result & flags
        return result

    def _shown(self, column, raw, physical, available=None):
        data = raw.astype(np.float64)
        if physical:
            data = physical_values(column.scaling, data)
        if available is not None:
            data = np.where(available, data, np.nan)
        return data

    def series(self, column, physical=True):
        """Values as float64 in physical or raw units, NaN where there is none; None for logged only."""
        if column.kind == 'logged':
            return None
        key = 'series', column.index, physical
        if key not in self._cache:
            self._cache[key] = self._shown(column, self.values(column), physical, self.available(column))
        return self._cache[key]

    def invalid_ticks(self, column):
        """The ticks in which a column holds a NaN or an infinity, not those in which it has no value."""
        if column.kind == 'logged' or not column.is_float:
            return np.empty(0, dtype=np.int64)
        invalid = ~np.isfinite(self.values(column))
        available = self.available(column)
        return np.flatnonzero(invalid if available is None else invalid & np.asarray(available, dtype=bool))

    def change_ticks(self, column):
        """The ticks in which a value differs from that of the tick before; to have none is a value of its own."""
        data = self.series(column, False)
        if data is None:
            return np.empty(0, dtype=np.int64)
        key = 'changes', column.index
        if key not in self._cache:
            before, after = data[:-1], data[1:]
            self._cache[key] = np.flatnonzero((after != before) & ~(np.isnan(after) & np.isnan(before))) + 1
        return self._cache[key]

    def raw_at(self, column, tick):
        """The raw value of one tick, or None. It reads only this tick, so that looking at every column of a tick does
        not load every column of the run."""
        if column.kind == 'logged':
            return None
        for name, exists in ((column.count, lambda value: value > 0), (column.status, lambda value: value == 0)):
            if name and name != column.name and not exists(self._cell(self.by_key[column_key('call', name)], tick)):
                return None
        return self._cell(column, tick)

    def _cell(self, column, tick):
        offset = self._offsets[column.index]
        width = self.metadata['columns'][column.index]['width']
        return self._rows[tick, offset:offset + width].copy().view(DTYPES[column.type])[0].item()

    def changed(self, tick):
        """The recorded columns whose value differs from that of the tick before; to have none is a value of its own."""
        if tick < 1:
            return []
        return [column for column in self.columns
                if column.kind != 'logged' and not same(self.raw_at(column, tick - 1), self.raw_at(column, tick))]

    def extremes(self, column, low, high, physical=True):
        """(smallest, largest) finite value between two times in ms, both included, or None without any."""
        if column.kind == 'logged':
            times, data = self.logged(column, physical)
            data = np.asarray(data)[(np.asarray(times) >= low) & (np.asarray(times) <= high)]
        else:
            data = self.series(column, physical)[max(math.ceil(low / self.tick_ms), 0):
                                                 math.floor(high / self.tick_ms) + 1]
        data = data[np.isfinite(data)]
        return (float(data.min()), float(data.max())) if len(data) else None

    def expected(self, column, physical=True):
        item = self._expected.get(column.index)
        if item is None:
            return None
        key = 'expected', column.index, physical
        if key not in self._cache:
            raw = np.frombuffer(self.entries[item['data']], dtype=DTYPES[column.type])
            available = None
            if 'judged' in item:
                available = np.zeros(self.ticks, dtype=bool)
                available[np.frombuffer(self.entries[item['judged']], dtype='<u4')] = True
            self._cache[key] = self._shown(column, raw, physical, available)
        return self._cache[key]

    def limits(self, column, physical=True):
        """(smallest, largest) accepted value of every tick, NaN where there is no such limit; None without any."""
        item = self._expected.get(column.index)
        if item is None or 'low' not in item:
            return None
        key = 'limits', column.index, physical
        if key not in self._cache:
            low, high = (np.frombuffer(self.entries[item[side]], dtype='<f8') for side in ('low', 'high'))
            if not physical and isinstance(column.scaling, list):
                low, high = raw_values(column.scaling, low), raw_values(column.scaling, high)
                if float(column.scaling[1]) / float(column.scaling[2]) < 0:
                    low, high = high, low
            self._cache[key] = None if np.isnan(low).all() and np.isnan(high).all() else (low, high)
        return self._cache[key]

    def compared_until(self, column, kind, tick):
        """Whether a column was compared in every tick up to this one, a warm-up left out."""
        if kind == CHANGE:
            return column.index in self._baseline
        if 'judged' not in self._expected.get(column.index, {'judged': None}):
            # The expected values of a CSV file or a log fill every tick.
            return True
        expected = self.expected(column)
        if expected is None:
            return False
        first = min(-(-self.metadata['warmup_ms'] // self.tick_ms), tick)
        judged = ~np.isnan(expected[first:tick + 1])
        for side in self.limits(column) or ():
            judged = judged | ~np.isnan(side[first:tick + 1])
        return bool(judged.all())

    def limit_text(self, column, tick, physical=True):
        """The limits of one tick in words, or an empty text."""
        found = self.limits(column, physical)
        low, high = (None, None) if found is None else (float(side[tick]) for side in found)
        words = [f'at {word} {number_text(value)}' for word, value in (('least', low), ('most', high))
                 if value is not None and not np.isnan(value)]
        return ' and '.join(words)

    def _allowed(self, column, limits):
        """(time tolerance, time of a check that asks to be reached) in ms of every tick, of equalities or limits."""
        key = 'allowed', column.index, limits
        if key not in self._cache:
            result = np.zeros(self.ticks), np.zeros(self.ticks)
            for item in self._expected.get(column.index, {}).get('checks', ()):
                if (item.get('equals') is None) != limits:
                    continue
                first = item['last'] if item['reach'] else item['first']
                for series, amount in zip(result, (item['slack'] * self.tick_ms,
                                                   (item['last'] - item['first']) * self.tick_ms * item['reach'])):
                    part = series[first:item['last'] + 1]
                    np.maximum(part, amount, out=part)
            self._cache[key] = result
        return self._cache[key]

    def wanted_text(self, column, tick, equal, physical=True, unit='', tolerance=True):
        """Everything that is expected in a tick: the value, given as the text equal, and the limits. A step can have
        both, and either of them can be what the run missed."""
        parts = []
        for text, limits in ((equal, False), (self.limit_text(column, tick, physical), True)):
            if text:
                parts.append(self.with_tolerance(column, tick, text, physical, unit, limits) if tolerance
                             else text + unit)
        return ' and '.join(parts)

    def with_tolerance(self, column, tick, text, physical=True, unit='', limits=False):
        """Add to an expected value, or to limits, in words how far and how long the actual one may differ from it."""
        slack, reach = (float(series[tick]) for series in self._allowed(column, limits))
        value, bands = '', None if limits else self.bands(column, physical)
        if bands is not None and not np.isnan(bands[0][tick]):
            low, high = (float(side[tick]) for side in bands)
            wanted = float(self.expected(column, physical)[tick])
            if low > high:
                value = ' (no value meets all checks)'
            elif math.isclose(high - wanted, wanted - low, rel_tol=1e-6, abs_tol=1e-15 * abs(wanted)):
                # Half of the range has less rounding noise than a difference from the expected value.
                value = f' \u00b1 {number_text((high - low) / 2, 6)}' if high > low else ''
            else:
                # Several checks hold in this tick, and together they accept more on one side.
                value = f' ({number_text(low)} to {number_text(high)})'
        return (text + value + unit
                + (f', \u00b1 {number_text(slack)} ms' if slack else '')
                + (f', within {number_text(reach)} ms' if reach else ''))

    def bands(self, column, physical=True):
        """(smallest, largest) value that a tolerance accepts, NaN where there is none; None without any."""
        key = 'bands', column.index
        if key not in self._cache:
            self._cache[key] = self._bands(column)
        if self._cache[key] is None:
            return None
        low, high = self._cache[key]
        if not physical and isinstance(column.scaling, list):
            low, high = raw_values(column.scaling, low), raw_values(column.scaling, high)
            low, high = np.minimum(low, high), np.maximum(low, high)
        return low, high

    def _bands(self, column):
        """The physical range that all checks of a tick accept together, where one of them has a value tolerance."""
        checks = [item for item in self._expected.get(column.index, {}).get('checks', ())
                  if item.get('equals') is not None]
        if not any(item['tolerance'] for item in checks):
            return None
        low, high = np.full(self.ticks, -np.inf), np.full(self.ticks, np.inf)
        tolerant = np.zeros(self.ticks, dtype=bool)
        for item in checks:
            part = slice(item['last'] if item['reach'] else item['first'], item['last'] + 1)
            wanted = float(physical_values(column.scaling, item['equals']))
            np.maximum(low[part], wanted - item['tolerance'], out=low[part])
            np.minimum(high[part], wanted + item['tolerance'], out=high[part])
            tolerant[part] |= item['tolerance'] > 0
        limits = self.limits(column)
        if limits is not None:
            low, high = np.fmax(low, limits[0]), np.fmin(high, limits[1])
        return np.where(tolerant, low, np.nan), np.where(tolerant, high, np.nan)

    def time_windows(self, column):
        """The spans in ms in which an expected value may come true, in the order of time."""
        result = []
        for item in self._expected.get(column.index, {}).get('checks', ()):
            first, last = (item['first'], item['last']) if item['reach'] else \
                (max(item['first'] - item['slack'], 0), min(item['first'] + item['slack'], self.ticks - 1))
            if last > first:
                result.append((first * self.tick_ms, last * self.tick_ms))
        return sorted(result)

    def tolerance(self, column):
        item = self._expected.get(column.index)
        return None if item is None else item['tolerance']

    def judged_columns(self):
        """The columns that have expected values, in the order of the scenario."""
        return [self.columns[item['column']] for item in self.metadata['expected']]

    def baseline(self, column, physical=True):
        item = self._baseline.get(column.index)
        if item is None:
            return None
        key = 'baseline', column.index, physical
        if key not in self._cache:
            raw = np.frombuffer(self.entries[item['values']], dtype=DTYPES[item['type']]).astype(np.float64)
            if physical:
                raw = physical_values(item['scaling'], raw)
            available = None
            for name, exists in ((column.count, lambda values: values > 0),
                                 (column.status, lambda values: values == 0)):
                other = self.by_key.get(column_key('call', name)) if name and name != column.name else None
                if other is not None and other.index in self._baseline:
                    flags = exists(self.baseline(other, False))
                    available = flags if available is None else available & flags
            self._cache[key] = raw if available is None else np.where(available, raw, np.nan)
        return self._cache[key]

    def logged(self, column, physical=True):
        """(times in ms, values) of the logged samples of an output, or None."""
        found = self._logged.get(column.index)
        if found is None:
            return None
        times, values = found
        return times, values if physical else raw_values(column.scaling, values)

    def held(self, column):
        """Intervals in ms in which an external input is held for lack of samples."""
        return self._held.get(column.index, [])

    def text(self, column, raw):
        if raw is None or not column.enum or not np.isfinite(raw) or raw != int(raw):
            return ''
        return column.enum.get(int(raw), '')

    def sample(self, column, tick):
        def at(data):
            if data is None:
                return None
            value = float(data[tick])
            return None if np.isnan(value) else value

        raw = physical = None
        if column.kind != 'logged':
            available = self.available(column)
            if available is None or available[tick]:
                raw = self.values(column)[tick].item()
                physical = float(physical_values(column.scaling, float(raw)))
        logged = logged_ms = None
        found = self._logged.get(column.index)
        if found is not None:
            position = int(np.searchsorted(found[0], self.time_ms(tick), side='right')) - 1
            if position >= 0:
                logged_ms, logged = float(found[0][position]), float(found[1][position])
        return Sample(raw, physical, self.text(column, raw), at(self.expected(column)), at(self.baseline(column)),
                      logged, logged_ms)

    # -- mismatches and changes -------------------------------------------------------

    def marked_ticks(self, column, kind):
        key = kind, column.index
        if key not in self._cache:
            if kind == MISMATCH:
                item = self._mismatches.get(column.index)
                name = item and item['data']
            else:
                item = self._baseline.get(column.index)
                name = item and item['changes']
            self._cache[key] = (np.frombuffer(self.entries[name], dtype='<u4').astype(np.int64) if name
                                else np.empty(0, dtype=np.int64))
        return self._cache[key]

    def marked_columns(self, kind):
        """Columns with a mismatch or a change, the earliest first, at one tick in the order of the scenario."""
        source = self._mismatches if kind == MISMATCH else self._baseline
        found = [self.columns[index] for index in source if len(self.marked_ticks(self.columns[index], kind))]
        return sorted(found, key=lambda column: self.marked_ticks(column, kind)[0])

    def marks(self, column):
        return tuple(kind for kind in (MISMATCH, CHANGE) if len(self.marked_ticks(column, kind)))

    def first(self, kind):
        """(tick, column) of the first mismatch or change, or None."""
        columns = self.marked_columns(kind)
        return (int(self.marked_ticks(columns[0], kind)[0]), columns[0]) if columns else None

    def differences(self):
        """(tick, column, kind) once per column with a mismatch or a change, in the order of their first tick."""
        found = {}
        for kind in (MISMATCH, CHANGE):
            for column in self.marked_columns(kind):
                tick = int(self.marked_ticks(column, kind)[0])
                if column not in found or tick < found[column][0]:
                    found[column] = tick, column, kind
        return sorted(found.values(), key=lambda item: item[0])

    def next(self, kind, after, column=None):
        """(tick, column) of the first mismatch or change after a tick, of one column or of any."""
        best = None
        for candidate in [column] if column else self.marked_columns(kind):
            ticks = self.marked_ticks(candidate, kind)
            position = int(np.searchsorted(ticks, after, side='right'))
            if position < len(ticks) and (best is None or ticks[position] < best[0]):
                best = int(ticks[position]), candidate
        return best

    # -- schedule and calls ------------------------------------------------------------

    def runnables(self, tick):
        """The scheduled runnables of a tick as (instance, name, period) in the order in which they ran."""
        now = self.time_ms(tick)
        result = []
        for event in self.composition['schedule']:
            period, offset = event['period'], event['offset']
            due = now == 0 if period is None else now >= offset and (now - offset) % period == 0
            if due:
                result.append((event['instance'], event['name'], period))
        return result

    def served(self, tick):
        """The components whose server functions were called in a tick. These run when called, which the schedule
        does not show."""
        return {service['server'] for service in self.composition['services'] if service['server'] and any(
            self.values(self.by_key[column_key('call', f'count.{client["endpoint"]}')])[tick]
            for client in service['clients'])}

    def calls(self, tick):
        """The last call of every client operation that was called in a tick."""
        result = []
        for service in self.composition['services']:
            for client in service['clients']:
                endpoint = client['endpoint']
                count = int(self.values(self.by_key[column_key('call', f'count.{endpoint}')])[tick])
                if not count:
                    continue
                status = int(self.values(self.by_key[column_key('call', f'status.{endpoint}')])[tick])
                arguments = []
                for direction in ('in', 'out'):
                    for name, column in self._arguments.get((direction, endpoint), ()):
                        sample = self.sample(column, tick)
                        value = 'unavailable' if sample.raw is None else sample.text or number_text(sample.physical)
                        arguments.append((name, direction, value))
                result.append(Call(endpoint, client['instance'], service['name'], count, status, tuple(arguments)))
        return result

    # -- connections ------------------------------------------------------------------

    def writer(self, name):
        return self.signals[name]['writer']

    def readers(self, name):
        """The components whose code reads a signal; in a result of an earlier version, all that are connected."""
        signal = self.signals[name]
        # A component with two ports on a signal reads it if it uses one of them.
        ports, unread = list(signal['readers']), signal.get('unread', ())
        return [reader for reader in dict.fromkeys(ports) if ports.count(reader) > unread.count(reader)]

    def unread(self, instance):
        """The columns that are connected to a component but not read by it; for None, the external inputs that no
        component reads."""
        return [self.by_key[column_key('signal', name)] for signal in self.composition['signals']
                if (instance in signal['readers'] if instance else signal['writer'] is None)
                and (instance not in self.readers(signal['name']) if instance else not self.readers(signal['name']))
                for name in signal['columns']]

    def feeders(self, instance):
        """What a component reads as {source: [column, ...]}.

        A source is a component, None for an external input, IRVS for its own inter-runnable variables, or
        'service NAME' for the results of its calls.
        """
        result = {}
        for signal in self.composition['signals']:
            if instance in self.readers(signal['name']):
                result.setdefault(signal['writer'], []).extend(
                    self.by_key[column_key('signal', name)] for name in signal['columns'])
        irvs = [self.by_key[column_key('irv', irv['column'])] for irv in self.composition['irvs']
                if irv['instance'] == instance]
        if irvs:
            result[IRVS] = irvs
        for service in self.composition['services']:
            for client in service['clients']:
                if client['instance'] != instance:
                    continue
                prefix = f'out.{client["endpoint"]}.'
                outputs = [column for column in self.columns if column.kind == 'call' and column.name.startswith(prefix)]
                if outputs:
                    source = service['server'] or f'service {service["name"]}'
                    result.setdefault(source, []).extend(outputs)
        return result

    def consumers(self, instance, only=None):
        """Who reads what a component writes, as {reader: [column, ...]}; None is an external output.

        instance None stands for the external inputs. only limits the result to one signal. What is connected but read
        by nobody is listed under UNREAD, except in the list of all external inputs.
        """
        result = {}
        for signal in self.composition['signals']:
            if signal['writer'] != instance or (only and signal['name'] != only):
                continue
            columns = [self.by_key[column_key('signal', name)] for name in signal['columns']]
            readers = self.readers(signal['name'])
            if not readers and signal['readers']:
                if instance is None and not only:
                    continue
                readers = [UNREAD]
            for reader in readers or [None]:
                result.setdefault(reader, []).extend(columns)
        return result

    def upstream(self, name):
        """What the writer of a signal reads, including its inter-runnable variables; empty for an input."""
        writer = self.writer(name)
        return {} if writer is None else self.feeders(writer)

    def downstream(self, name):
        return self.consumers(self.writer(name), only=name)

    # -- the signal list --------------------------------------------------------------

    def tree(self):
        """[(group title, [(subgroup title, [column, ...]), ...]), ...] for the signal list: every column once. What
        the scenario sets comes first, then what each component writes; a subgroup without a title belongs to the
        group itself."""
        def present(*groups):
            return [(title, columns) for title, columns in groups if columns]

        def of(kind, instance):
            return [column for column in self.columns if column.kind == kind and column.writer == instance]

        signals = [self.by_key[column_key('signal', name)] for signal in self.composition['signals']
                   for name in signal['columns']]
        result = [(INPUTS_OF_SCENARIO, present(
            ('', [column for column in signals if column.writer is None]),
            (STUBS, [column for column in self.columns if column.kind == 'stub'])))]
        for instance in self.composition['components']:
            result.append((instance, present(('', [column for column in signals if column.writer == instance]),
                                             (IRVS, of('irv', instance)), (CALLS, of('call', instance)))))
        result.append(('Logged only', present(('', [column for column in self.columns if column.kind == 'logged']))))
        return [(title, groups) for title, groups in result if groups]
