"""The result file of one run (.silrun), written by the engine and read by ASW SIL Studio.

A ZIP file: metadata.json describes the run and every binary entry with its size and SHA-256. All numbers are
little-endian. The entry rows holds the values of every column after every tick, one row per tick. Standard library
only.
"""
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import tempfile
import zipfile
import zlib


FORMAT = 1
KIND = 'asw-sil-result'
SUFFIX = '.silrun'
VERDICTS = ('PASS', 'FAIL', 'NOT CHECKED', 'UNCHANGED', 'CHANGED', 'ERROR')
# struct code of every type that a column can have; a logged sample is stored as float64.
CODES = {'uint8': 'B', 'boolean': 'B', 'sint8': 'b', 'uint16': 'H', 'sint16': 'h', 'uint32': 'I', 'sint32': 'i',
         'float32': 'f', 'float64': 'd'}
COLUMN_KEYS = ('kind', 'name', 'group', 'role', 'type', 'width', 'scaling', 'count', 'status')


def pack(values, type_name):
    return struct.pack(f'<{len(values)}{CODES[type_name]}', *values)


def unpack(data, type_name):
    code = CODES[type_name]
    return struct.unpack(f'<{len(data) // struct.calcsize(code)}{code}', data)


def column_bytes(rows, row_size, offset, width):
    """The bytes of one column of fixed-size rows, in tick order."""
    result = bytearray(len(rows) // row_size * width) if row_size else bytearray()
    for index in range(width if row_size else 0):
        result[index::width] = rows[offset + index::row_size]
    return bytes(result)


def column_offsets(columns):
    offsets, size = [], 0
    for column in columns:
        offsets.append(size)
        size += column['width']
    return offsets, size


def write_result(path, metadata, entries):
    """Write a result file; an existing one is replaced only after the new one is complete."""
    described = {name: {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                 for name, data in entries.items()}
    metadata = {**metadata, 'format': FORMAT, 'kind': KIND, 'entries': described}
    text = json.dumps(metadata, indent=1, allow_nan=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(prefix=path.name + '-', suffix='.tmp', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, 'wb') as stream:
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
                archive.writestr('metadata.json', text)
                for entry, data in entries.items():
                    archive.writestr(entry, data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def check_metadata(metadata, entries):
    """Raise unless the description and the entries of a result fit together."""
    ticks, columns = metadata['ticks'], metadata['columns']
    for key in ('ticks', 'tick_ms', 'warmup_ms'):
        if not isinstance(metadata[key], int) or metadata[key] < (1 if key != 'warmup_ms' else 0):
            raise ValueError(f'invalid {key}')
    if metadata['verdict'] not in VERDICTS:
        raise ValueError(f'unknown verdict {metadata["verdict"]!r}')
    for column in columns:
        if set(column) != set(COLUMN_KEYS) or struct.calcsize(CODES[column['type']]) != column['width']:
            raise ValueError('invalid column')
    if len(entries['rows']) != ticks * column_offsets(columns)[1]:
        raise ValueError('the values do not match the columns and ticks')

    def series(name, column, type_name=None):
        if not 0 <= column < len(columns):
            raise ValueError('unknown column')
        width = struct.calcsize(CODES[type_name or columns[column]['type']])
        if len(entries[name]) != ticks * width:
            raise ValueError(f'entry {name} does not match the number of ticks')

    def tick_list(name):
        data = entries[name]
        if len(data) % 4 or any(tick >= ticks for tick in unpack(data, 'uint32')):
            raise ValueError(f'entry {name} is not a list of ticks')

    for item in metadata['expected']:
        series(item['data'], item['column'])
        for entry in item.get('checks', ()):
            if not 0 <= entry['first'] <= entry['last'] < ticks or min(entry['tolerance'], entry['slack']) < 0 \
                    or not isinstance(entry.get('equals', 0), (int, float, type(None))):
                raise ValueError('invalid check of a test case')
        # What only a test case has: the ticks with an expected value, and the physical limits of every tick.
        if 'judged' in item:
            tick_list(item['judged'])
            series(item['low'], item['column'], 'float64')
            series(item['high'], item['column'], 'float64')
    for item in metadata['mismatches']:
        series_column = item['column']
        if not 0 <= series_column < len(columns):
            raise ValueError('unknown column')
        tick_list(item['data'])
    baseline = metadata['baseline']
    for item in (baseline or {}).get('columns', ()):
        series(item['values'], item['column'], item['type'])
        tick_list(item['changes'])
    for item in metadata['logged']:
        if not len(entries[item['times']]) == len(entries[item['values']]) == 8 * item['samples']:
            raise ValueError(f'logged samples of {item["name"]} are incomplete')
    for key in ('assumptions', 'messages', 'inputs', 'held'):
        if not isinstance(metadata[key], list):
            raise ValueError(f'invalid {key}')


def read_result(path):
    """Return (metadata, {entry: bytes}); anything unexpected is an error, never an empty result."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f'Missing result file {path}')
    try:
        with zipfile.ZipFile(path) as archive:
            metadata = json.loads(archive.read('metadata.json'))
            if metadata['kind'] != KIND:
                raise ValueError('not a result of a run')
            version = metadata['format']
            entries = {}
            if version == FORMAT:
                for name, described in metadata['entries'].items():
                    data = archive.read(name)
                    if len(data) != described['size'] or hashlib.sha256(data).hexdigest() != described['sha256']:
                        raise ValueError(f'entry {name} is changed')
                    entries[name] = data
                check_metadata(metadata, entries)
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, zlib.error, NotImplementedError,
            EOFError, struct.error) as exc:
        raise ValueError(f'Damaged result {path}: {exc!r}') from exc
    if version != FORMAT:
        raise ValueError(f'Result {path} has format {version}; this version reads format {FORMAT}')
    return metadata, entries


def available_ticks(columns, rows, offsets, size, column):
    """Per tick whether a column of a call holds a value, or None for a column that always does."""
    result = None
    for link, exists in (('count', lambda value: value > 0), ('status', lambda value: value == 0)):
        name = column[link]
        if not name or name == column['name']:
            continue
        index = next(i for i, other in enumerate(columns) if other['kind'] == 'call' and other['name'] == name)
        other = columns[index]
        values = unpack(column_bytes(rows, size, offsets[index], other['width']), other['type'])
        flags = [exists(value) for value in values]
        result = flags if result is None else [a and b for a, b in zip(result, flags)]
    return result


def failing_ticks(actual, expected, type_name, tolerance, start, available=None):
    """The ticks from start on whose value fails its expected value, by the rule of the native replay."""
    width = struct.calcsize(CODES[type_name])
    if available is None and actual[start * width:] == expected[start * width:]:
        return []
    found = []
    pairs = zip(unpack(actual, type_name), unpack(expected, type_name))
    for tick, (value, wanted) in enumerate(pairs):
        if tick < start:
            continue
        if available is not None and not available[tick]:
            found.append(tick)
        elif value != wanted and (not math.isfinite(value) or abs(value - wanted) > tolerance):
            found.append(tick)
    return found


def dataset_columns(path, fields):
    """Return {field name: bytes per tick} of a replay dataset."""
    data = path.read_bytes()
    ticks, count = struct.unpack_from('<II', data)
    names = list(fields)
    chosen = [names[index] for index in struct.unpack_from(f'<{count}I', data, 8)]
    widths = [4 if fields[name].width == 4 else 2 for name in chosen]
    rows, size = data[8 + 4 * count:], sum(widths)
    if len(rows) != ticks * size:
        raise ValueError(f'The replay dataset {path.name} is incomplete')
    result, offset = {}, 0
    for name, width in zip(chosen, widths):
        result[name] = column_bytes(rows, size, offset, width), width
        offset += width
    return result


def relative(path, folder):
    try:
        return Path(os.path.relpath(path, folder)).as_posix()
    except ValueError:
        return Path(path).as_posix()


def input_digests(state, work):
    """The SHA-256 of the project and of every file that its program is made of."""
    from sil_build import hash_file, input_files

    project = Path(state['project'])
    return {file: hash_file(file) for file in {project, *input_files(project, work, state['settings'])}}


class ResultWriter:
    """The result file of one replay of one scenario."""

    def __init__(self, path, state, work, scenario, hashed=None):
        # hashed are the digests of input_digests, which a suite takes once for all of its tests.
        from sil_contract import check

        model = state.get('model') or {}
        check(model, 'Results need a composition project')
        check('description' in model and state.get('runtime', 1) >= 2,
              'This work directory was generated by an older version that cannot save a result; regenerate it')
        # An existing file is replaced, so the name must not be one of an input file.
        check(path.suffix.lower() == SUFFIX and not path.is_dir(), f'A result file is named NAME{SUFFIX}: {path}')
        self.path, self.state, self.work, self.scenario = path, state, work, scenario
        self.model = model
        self.columns = [*model['columns'], *model['irv_columns']]
        # Hashed before the build, so that a file that changes during the run makes the result outdated.
        from sil_build import hash_file

        self.hashed = dict(input_digests(state, work) if hashed is None else hashed)
        if scenario.is_file():
            self.hashed[scenario] = hash_file(scenario)
        self.sources, self.marks = None, []

    def process(self, record, outcome, data, assumptions, dataset, messages, baselines):
        """Write the result of the finished run; return the lines to report."""
        from sil_baseline import read_record

        rows, ticks = read_record(record, self.columns)
        if ticks != data.ticks:
            raise ValueError('The record of the replay is incomplete')
        tick_ms = self.state['tick']
        offsets, size = column_offsets(self.columns)
        entries = {'rows': rows}
        expected, mismatches = self.judge(rows, ticks, offsets, size, data, dataset, entries)
        metadata = {
            'tool': 'asw-sil', 'verdict': outcome.verdict, 'expected_verdict': outcome.expected,
            'compared_verdict': outcome.compared, 'messages': list(messages), 'assumptions': list(assumptions),
            'tick_ms': tick_ms, 'ticks': ticks, 'warmup_ms': data.warmup,
            'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
            'scenario': {'name': self.scenario.name,
                         'path': relative(self.scenario, Path(self.state['project']).parent)},
            'composition': self.model['description'],
            'columns': [{key: column[key] for key in COLUMN_KEYS} for column in self.columns],
            'expected': expected, 'mismatches': mismatches,
            'baseline': self.baseline_part(offsets, baselines, entries),
            'logged': self.logged_part(data, entries), 'held': self.held_part(data, ticks * tick_ms),
            **self.hashes(data, baselines)}
        write_result(self.path, metadata, entries)
        # What differs, for a list of tests that does not read every result.
        self.marks = [self.mark('mismatch', item['column'], item['count'], item['first_tick'] * tick_ms)
                      for item in mismatches]
        self.marks += [self.mark('change', item['column'], item['count'],
                                 unpack(entries[item['changes']][:4], 'uint32')[0] * tick_ms)
                       for item in (metadata['baseline'] or {}).get('columns', ()) if item['count']]
        return [f'Saved result {self.path}']

    def mark(self, what, index, count, first_ms):
        return {'what': what, 'kind': self.columns[index]['kind'], 'name': self.columns[index]['name'], 'ticks': count,
                'first_ms': first_ms}

    def judge(self, rows, ticks, offsets, size, data, dataset, entries):
        """Store the expected values of the scenario and the ticks that fail them."""
        from sil_build import replay_fields

        if data.checks is not None:
            return self.judge_test(data, ticks, entries)
        start = min((data.warmup + self.state['tick'] - 1) // self.state['tick'], ticks)
        expected, mismatches = [], []
        wanted = dataset_columns(dataset, replay_fields(self.state))
        for number, (name, (values, width)) in enumerate((n, v) for n, v in wanted.items()
                                                         if n.startswith('expect.')):
            index = self.model['expected'][name]
            column = self.columns[index]
            values = column_bytes(values, width, 0, column['width'])
            tolerance = self.state['tolerances'].get(name, 0)
            key = f'expected/{number}'
            entries[key] = values
            expected.append({'column': index, 'field': name, 'tolerance': tolerance, 'data': key})
            actual = column_bytes(rows, size, offsets[index], column['width'])
            failed = failing_ticks(actual, values, column['type'], tolerance, start,
                                   available_ticks(self.columns, rows, offsets, size, column))
            if failed:
                entries[f'mismatch/{number}'] = pack(failed, 'uint32')
                mismatches.append({'column': index, 'field': name, 'count': len(failed), 'first_tick': failed[0],
                                   'data': f'mismatch/{number}'})
        return expected, mismatches

    def judge_test(self, data, ticks, entries):
        """Store what the checks of a test case expect, one entry per signal, and the ticks that fail them."""
        expected, mismatches, by_field = [], [], {}
        for position, item in enumerate(data.checks):
            by_field.setdefault(item.field, []).append((item, data.failed.get(position, [])))
        for number, (name, checks) in enumerate(by_field.items()):
            column = checks[0][0].column
            values, judged = [0] * ticks, set()
            low, high = [math.nan] * ticks, [math.nan] * ticks
            for item, _ in checks:
                # A value that has to be reached is due at the end of its time.
                for tick in range(item.last if item.reach else item.first, item.last + 1):
                    if item.equals is not None:
                        values[tick] = item.equals
                        judged.add(tick)
                    for side, limit, stricter in ((low, item.limits[0], max), (high, item.limits[1], min)):
                        if limit is not None:
                            side[tick] = limit if math.isnan(side[tick]) else stricter(side[tick], limit)
            keys = {'data': f'expected/{number}', 'judged': f'judged/{number}', 'low': f'low/{number}',
                    'high': f'high/{number}'}
            entries.update({keys['data']: pack(values, column['type']), keys['judged']: pack(sorted(judged), 'uint32'),
                            keys['low']: pack(low, 'float64'), keys['high']: pack(high, 'float64')})
            expected.append({'column': checks[0][0].index, 'field': name, 'tolerance': 0, **keys,
                             # Ticks and slack in ticks, the tolerance is physical; reach marks a check of within_ms.
                             # equals is the raw value, None for a check of limits.
                             'checks': [{'first': item.first, 'last': item.last, 'reach': item.reach,
                                         'equals': item.equals, 'tolerance': item.tolerance, 'slack': item.slack,
                                         'step': item.step, 'failed': bad[0] if bad else None}
                                        for item, bad in checks]})
            failed = sorted({tick for _, found in checks for tick in found})
            if failed:
                entries[f'mismatch/{number}'] = pack(failed, 'uint32')
                mismatches.append({'column': checks[0][0].index, 'field': name, 'count': len(failed),
                                   'first_tick': failed[0], 'data': f'mismatch/{number}'})
        return expected, mismatches

    def baseline_part(self, offsets, baselines, entries):
        """The comparison with the baseline: its result, its values of the compared columns and the changes."""
        if baselines is None or baselines.loaded is None:
            return None
        result, details = baselines.results[-1], baselines.details
        part = {'name': result['baseline'], 'verdict': result['verdict'],
                'result': {key: value for key, value in result.items() if key not in ('scenario', 'baseline')},
                'columns': []}
        if not details:
            return part
        before = details['before']
        index_of = {(column['kind'], column['name']): index for index, column in enumerate(self.columns)}
        for number, key in enumerate(details['matched']):
            column, offset = before.columns[key]
            values, changes = f'baseline/{number}', f'change/{number}'
            entries[values] = column_bytes(before.rows, before.size, offset, column['width'])
            entries[changes] = pack(details['ticks'].get(key, []), 'uint32')
            part['columns'].append({'column': index_of[key], 'type': column['type'], 'scaling': column['scaling'],
                                    'values': values, 'changes': changes,
                                    'count': len(details['ticks'].get(key, []))})
        return part

    def logged_part(self, data, entries):
        result = []
        for number, series in enumerate(data.logged):
            times, values = f'logged/{number}/t', f'logged/{number}/v'
            entries[times] = pack(series['times'], 'float64')
            entries[values] = pack(series['values'], 'float64')
            result.append({'name': series['name'], 'signal': series['signal'], 'source': series['source'],
                           'samples': len(series['times']), 'times': times, 'values': values})
        return result

    def held_part(self, data, end_ms):
        """Per external input and stub response the intervals in which its value is held for lack of samples."""
        supplied, result = set(data.columns), []
        for index, column in enumerate(self.model['columns']):
            if column['role'] != 'input' or column['kind'] not in ('signal', 'stub'):
                continue
            # A stub response that the scenario does not set has its constant answer and lacks no samples.
            stub = column['kind'] == 'stub'
            field = column['name'] if stub else f'set.{column["name"]}'
            spans = [[0, end_ms]] if field not in supplied and not stub else data.held.get(field, [])
            if spans:
                result.append({'column': index, 'spans': spans})
        return result

    def hashes(self, data, baselines):
        """Hash everything that decides the result, so that a reader can tell that it is outdated."""
        from sil_baseline import source_hashes

        project = Path(self.state['project'])
        compared = baselines.hashes if baselines is not None and baselines.loaded is not None else {}
        hashed = dict(sorted({**self.hashed, **compared, **data.hashes}.items()))
        hashes = {'project': hashed[project], 'scenario': hashed[self.scenario],
                  'sources': source_hashes(self.state) if self.sources is None else self.sources}
        for kind, paths in data.files.items():
            hashes[kind] = [hashed[path] for path in paths]
        return {'hashes': hashes,
                'inputs': [{'path': relative(path, project.parent), 'sha256': value}
                           for path, value in hashed.items()]}
