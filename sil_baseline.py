"""Record the values of a run, keep them as a baseline and compare a later release with it."""
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import struct
import zipfile
import zlib

from sil_build import atomic_json, hash_file, source_groups
from sil_contract import check
from sil_headers import STANDARD_HEADERS
from sil_sources import explicit_paths, follow


FORMAT = 1
SUFFIX = '.silbase'
FORMATS = {'uint8': '<B', 'boolean': '<B', 'sint8': '<b', 'uint16': '<H', 'sint16': '<h', 'uint32': '<I',
           'sint32': '<i', 'float32': '<f'}
COLUMN_KEYS = ('kind', 'name', 'group', 'role', 'type', 'width', 'scaling', 'count', 'status')
# Signals that the console lists; changes.json holds all of them.
LISTED = 20


def read_record(path, columns):
    """Return the rows of a complete native record."""
    size = sum(column['width'] for column in columns)
    check(path.is_file(), 'The replay wrote no record')
    data = path.read_bytes()
    check(len(data) >= 24 and data[:8] == b'SILREC01' and data[-8:] == b'SILDONE1'
          and struct.unpack_from('<I', data, 8)[0] == size, 'The record of the replay is incomplete')
    ticks = struct.unpack_from('<I', data, len(data) - 12)[0]
    rows = data[12:-12]
    check(len(rows) == ticks * size, 'The record of the replay is incomplete')
    return rows, ticks


def source_hashes(state):
    """Hash the application sources and the headers they reach, named without machine-specific folders."""
    extra = list(explicit_paths(state['settings']['cflags']))
    files = {path for path in extra if path.is_file()}
    for group in source_groups(state):
        reached = follow(group.sources, [*group.includes, *(path for path in extra if path.is_dir())],
                         {*STANDARD_HEADERS, 'Rte_Type.h'})
        files.update(reached.files, reached.candidates)
    result = {}
    for path in sorted(files):
        name = label = f'{path.parent.name}/{path.name}'
        count = 1
        while label in result:
            count += 1
            label = f'{name}#{count}'
        result[label] = hash_file(path)
    return result


def digest(data):
    return hashlib.sha256(data).hexdigest()


def save_baseline(path, metadata, rows):
    """Write a new baseline file; an existing one is never replaced."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        archive.writestr('metadata.json', json.dumps(metadata, indent=2))
        archive.writestr('data.bin', rows)
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = path.open('xb')
    try:
        with stream:
            stream.write(buffer.getvalue())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def load_baseline(path):
    """Return the metadata and rows of a baseline; anything unexpected is an error, never an empty baseline."""
    check(path.is_file(), f'Missing baseline {path}; save one with --save-baseline')
    try:
        with zipfile.ZipFile(path) as archive:
            metadata = json.loads(archive.read('metadata.json'))
            rows = archive.read('data.bin')
        version = metadata['format']
        if version == FORMAT:
            columns = metadata['columns']
            names = {(column['kind'], column['name']) for column in columns}
            complete = (len(names) == len(columns)
                        and all(set(column) == set(COLUMN_KEYS) and struct.calcsize(FORMATS[column['type']])
                                == column['width'] for column in columns)
                        and isinstance(metadata['schedule'], list) and isinstance(metadata['hashes'], dict)
                        and all(isinstance(metadata[key], int) for key in ('tick_ms', 'ticks', 'warmup_ms'))
                        and metadata['data_sha256'] == digest(rows)
                        and len(rows) == metadata['ticks'] * sum(column['width'] for column in columns))
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, zlib.error, NotImplementedError,
            EOFError) as exc:
        raise ValueError(f'Damaged baseline {path}: {exc!r}') from exc
    check(version == FORMAT, f'Baseline {path} has format {version}; this version reads format {FORMAT}')
    check(complete, f'Damaged baseline {path}: its content does not match its description')
    return metadata, rows


class Side:
    """The rows of one run, addressed by column."""

    def __init__(self, columns, rows):
        self.columns, self.rows = {}, rows
        offset = 0
        for column in columns:
            self.columns[column['kind'], column['name']] = column, offset
            offset += column['width']
        self.size = offset

    def bytes(self, tick, key):
        column, offset = self.columns[key]
        start = tick * self.size + offset
        return self.rows[start:start + column['width']]

    def value(self, tick, key):
        """Return the value of a column, or None where a call gave it none."""
        column, offset = self.columns[key]
        for link, available in (('count', lambda count: count > 0), ('status', lambda status: status == 0)):
            name = column[link]
            if name and name != column['name'] and not available(self.read(tick, ('call', name))):
                return None
        return self.read(tick, key)

    def read(self, tick, key):
        column, offset = self.columns[key]
        return struct.unpack_from(FORMATS[column['type']], self.rows, tick * self.size + offset)[0]


def shown(value, column):
    """Spell a raw value and, for a scaled signal, its physical value."""
    if value is None:
        return 'unavailable'
    text = f'{value:.9g}' if isinstance(value, float) else str(value)
    scaling = column['scaling']
    if isinstance(scaling, list) and math.isfinite(value):
        n0, n1, d0 = map(float, scaling)
        text += f' (physical {(n0 + n1 * value) / d0:.10g})'
    return text


def title(key):
    return f'response {key[1]}' if key[0] == 'stub' else key[1]


def refusal(old, new, before, after):
    """Say why two runs cannot be compared, or return None."""
    for label, name in (('tick', 'tick_ms'), ('number of ticks', 'ticks')):
        if old[name] != new[name]:
            return f'the {label} differs: baseline {old[name]}, this run {new[name]}'
    if old['schedule'] != new['schedule']:
        return 'the schedule differs'
    inputs = [{key for key, (column, _) in side.columns.items() if column['role'] == 'input'}
              for side in (before, after)]
    if inputs[0] != inputs[1]:
        parts = [f'{label}: {", ".join(sorted(map(title, keys)))}'
                 for label, keys in (('only in the baseline', inputs[0] - inputs[1]),
                                     ('only in this run', inputs[1] - inputs[0])) if keys]
        return f'the set of external inputs differs ({"; ".join(parts)})'
    keys = [key for key in after.columns if key in inputs[1]]
    for key in keys:
        columns = before.columns[key][0], after.columns[key][0]
        if (columns[0]['type'], columns[0]['scaling']) != (columns[1]['type'], columns[1]['scaling']):
            return f'the type or scaling of input {title(key)} differs'
    same_layout = list(before.columns) == list(after.columns) and before.size == after.size
    for tick in range(new['ticks']):
        row = slice(tick * after.size, (tick + 1) * after.size)
        if same_layout and before.rows[row] == after.rows[row]:
            continue
        for key in keys:
            if before.bytes(tick, key) != after.bytes(tick, key):
                column = after.columns[key][0]
                return (f'input {title(key)} differs at {tick * new["tick_ms"]} ms: baseline '
                        f'{shown(before.read(tick, key), column)}, this run {shown(after.read(tick, key), column)}')
    return None


def differences(before, after, keys, ticks, tolerances, changed=None):
    """Return {key: [number of ticks, first tick, largest difference]} and whether a tolerance hid anything.

    changed collects the differing ticks of every key.
    """
    found, tolerated = {}, False
    same_layout = list(before.columns) == list(after.columns) and before.size == after.size
    checks = []
    for key in keys:
        column = after.columns[key][0]
        same_type = before.columns[key][0]['type'] == column['type']
        # Equal bytes of the value and of what says whether it exists need no further look.
        linked = [key, *(('call', column[link]) for link in ('count', 'status')
                         if column[link] and column[link] != column['name'])]
        places = [(before.columns[name], after.columns[name]) for name in linked]
        spans = [(old_offset, new_offset, spec['width']) for (_, old_offset), (spec, new_offset) in places]
        checks.append((key, same_type, spans))
    for tick in ticks:
        row = slice(tick * after.size, (tick + 1) * after.size)
        if same_layout and before.rows[row] == after.rows[row]:
            continue
        old_row, new_row = tick * before.size, tick * after.size
        for key, same_type, spans in checks:
            if same_type:
                for a, b, width in spans:
                    if before.rows[old_row + a:old_row + a + width] != after.rows[new_row + b:new_row + b + width]:
                        break
                else:
                    continue
            old, new = before.value(tick, key), after.value(tick, key)
            if old is None and new is None:
                continue
            delta = None
            if old is not None and new is not None:
                if same_type and before.bytes(tick, key) == after.bytes(tick, key):
                    continue
                if math.isfinite(old) and math.isfinite(new):
                    delta = abs(new - old)
                    if delta <= tolerances[key]:
                        tolerated = tolerated or delta > 0
                        continue
            entry = found.setdefault(key, [0, tick, 0])
            entry[0] += 1
            if changed is not None:
                changed.setdefault(key, []).append(tick)
            if delta is not None:
                entry[2] = max(entry[2], delta)
    return found, tolerated


def plain(value):
    """JSON has no NaN or infinity."""
    return str(value) if isinstance(value, float) and not math.isfinite(value) else value


def hash_notes(old, new):
    notes = []
    before, after = old.get('sources', {}), new.get('sources', {})
    changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
    if changed:
        notes.append(f'application sources differ: {", ".join(changed[:LISTED])}'
                     + (f' and {len(changed) - LISTED} more' if len(changed) > LISTED else ''))
    files = [label for key, label in (('scenario', 'scenario'), ('log', 'log'), ('dbc', 'DBC'),
                                      ('definitions', 'definitions')) if old.get(key) != new.get(key)]
    if files:
        notes.append(f'other input files than in the baseline run ({", ".join(files)}); the input values are equal')
    return notes


def compare(name, baseline, metadata, rows, tolerances, details=None):
    """Compare one run with its baseline; return (verdict, lines, full result for changes.json).

    details receives the compared columns, the baseline side and the differing ticks, for a result file.
    """
    old, old_rows = baseline
    before, after = Side(old['columns'], old_rows), Side(metadata['columns'], rows)
    reason = refusal(old, metadata, before, after)
    if reason:
        return ('ERROR', [f'ERROR: cannot compare with the baseline {name}: {reason}'],
                {'verdict': 'ERROR', 'reason': reason})
    tick_ms, warmup = metadata['tick_ms'], metadata['warmup_ms']
    ticks = range(min((warmup + tick_ms - 1) // tick_ms, metadata['ticks']), metadata['ticks'])
    outputs = [[key for key, (column, _) in side.columns.items() if column['role'] == 'output']
               for side in (before, after)]
    matched = [key for key in outputs[1] if key in set(outputs[0])]
    only = [list(dict.fromkeys(side.columns[key][0]['group'] for key in keys if key not in set(other)))
            for side, keys, other in ((before, outputs[0], outputs[1]), (after, outputs[1], outputs[0]))]
    retyped = [f'{title(key)}: {label} changed from {before.columns[key][0][field]} to {after.columns[key][0][field]}'
               for key in matched for field, label in (('type', 'type'), ('scaling', 'scaling'))
               if before.columns[key][0][field] != after.columns[key][0][field]]
    changed = {}
    found, tolerated = differences(before, after, matched, ticks, tolerances, changed)
    if details is not None:
        details.update(before=before, matched=matched, ticks=changed)

    notes = hash_notes(old['hashes'], metadata['hashes'])
    if old['warmup_ms'] != warmup:
        notes.append(f'the baseline was saved with a warm-up of {old["warmup_ms"]} ms, this run uses {warmup} ms')
    result = {'only_in_baseline': only[0], 'only_in_this_run': only[1], 'retyped': retyped, 'notes': notes,
              'warmup_ms': warmup, 'first': [], 'changed': []}
    skipped = f'; ticks before {warmup} ms are not compared' if warmup else ''
    if not (found or only[0] or only[1] or retyped):
        # Only the last call's arguments and status survive in each recorded tick.
        repeated = next(((key[1][6:], tick * tick_ms) for key in matched
                         if key[0] == 'call' and key[1].startswith('count.')
                         for tick in ticks if after.read(tick, key) > 1 or before.read(tick, key) > 1), None)
        if not matched or not ticks:
            verdict = 'NOT CHECKED'
            lines = [f'NOT CHECKED: nothing to compare with the baseline {name}'
                     + (', the warm-up covers the whole run' if not ticks else '')]
        elif repeated:
            verdict = 'NOT CHECKED'
            reason = (f'{repeated[0]} was called multiple times at {repeated[1]} ms, '
                      'only the last call was recorded')
            result['reason'] = reason
            lines = [f'NOT CHECKED: {reason}']
        else:
            verdict = 'UNCHANGED'
            same = ('no difference beyond the policy tolerances from' if tolerated else 'identical to')
            lines = [f'UNCHANGED: {same} the baseline {name}, which does not prove that the behavior is '
                     f'correct{skipped}']
    else:
        verdict = 'CHANGED'
        lines = [f'CHANGED: compared with the baseline {name}{skipped}']
        if found:
            first = min(entry[1] for entry in found.values())
            result['first_ms'] = first * tick_ms
            names = [key for key in matched if key in found]
            earliest = [key for key in names if found[key][1] == first]
            lines[0] = (f'CHANGED: first difference with the baseline {name} at {first * tick_ms} ms in '
                        f'{title(earliest[0])}{skipped}')
            lines.append(f'  values at {first * tick_ms} ms:')
            for key in earliest:
                column = after.columns[key][0]
                values = before.value(first, key), after.value(first, key)
                result['first'].append({'name': title(key), 'baseline': plain(values[0]), 'current': plain(values[1])})
                if len(result['first']) <= LISTED:
                    lines.append(f'    {title(key)}: baseline {shown(values[0], before.columns[key][0])}, '
                                 f'now {shown(values[1], column)}')
            if len(earliest) > LISTED:
                lines.append(f'    ... and {len(earliest) - LISTED} more')
            lines.append(f'  changed signals ({len(names)}):')
            for position, key in enumerate(names):
                count, start, largest = found[key]
                result['changed'].append({'name': title(key), 'ticks': count, 'first_ms': start * tick_ms,
                                          'largest_difference': largest})
                if position < LISTED:
                    lines.append(f'    {title(key)}: {count} ticks, first at {start * tick_ms} ms, '
                                 f'largest difference {largest:.9g}')
            if len(names) > LISTED:
                lines.append(f'    ... and {len(names) - LISTED} more')
        for label, names in (('only in the baseline', only[0]), ('only in this run', only[1]),
                             ('changed type', retyped)):
            if names:
                lines.append(f'  {label}: {", ".join(names[:LISTED])}'
                             + (f' and {len(names) - LISTED} more' if len(names) > LISTED else ''))
    lines.extend(f'  note: {note}' for note in notes)
    result['verdict'] = verdict
    return verdict, lines, result


class Baselines:
    """The baseline files of one replay: compare each scenario with its file, and save new ones."""

    def __init__(self, state, work, scenarios, compare_directory, save_directory, keep_changes, results=None):
        # results are those of earlier runs of the same call, which changes.json keeps.
        self.state, self.work, self.scenarios = state, work, scenarios
        self.columns = state['model']['columns']
        # The record also holds inter-runnable variables, which a baseline leaves out.
        self.record_columns = [*self.columns, *state['model'].get('irv_columns', [])]
        self.keep_changes, self.results = keep_changes, [] if results is None else results
        self.compare_directory, self.details = compare_directory, None
        names = [f'{scenario.stem}{SUFFIX}' for scenario in scenarios]
        lowered = [name.casefold() for name in names]
        self.loaded, self.save_paths, self.sources = None, None, None
        if save_directory:
            check(len(set(lowered)) == len(lowered), 'Two scenarios of this run have the same name; their baselines '
                                                     'would be one file')
            self.save_paths = [save_directory / name for name in names]
            for path in self.save_paths:
                check(not path.exists(), f'Baseline already exists: {path}')
        if compare_directory:
            files = dict.fromkeys(zip(lowered, scenarios))
            check(len(files) == len(set(lowered)), 'Different scenarios of this run have the same name; they would '
                                                   'share one baseline')
            paths = [compare_directory / name for name in names]
            self.hashes = {path: hash_file(path) for path in paths if path.is_file()}
            self.loaded = [load_baseline(path) for path in paths]
            self.names = names
            if results is None:
                (work / 'changes.json').unlink(missing_ok=True)

    def describe(self, index, rows, ticks, data, assumptions):
        if self.sources is None:
            self.sources = source_hashes(self.state)
        hashes = {'scenario': data.hashes[self.scenarios[index]], 'sources': self.sources}
        for kind, paths in data.files.items():
            hashes[kind] = [data.hashes[path] for path in paths]
        return {'format': FORMAT, 'tool': 'asw-sil', 'tick_ms': self.state['tick'], 'ticks': ticks,
                'warmup_ms': data.warmup, 'schedule': self.state['model']['schedule'],
                'columns': [{key: column[key] for key in COLUMN_KEYS} for column in self.columns],
                'assumptions': assumptions, 'created': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                'hashes': hashes, 'data_sha256': digest(rows)}

    def process(self, index, record, expected, data, assumptions):
        """Return (comparison verdict or None, lines) for one finished scenario."""
        verdict, lines = None, []
        try:
            rows, ticks = read_record(record, self.record_columns)
            check(ticks == data.ticks, 'The record of the replay is incomplete')
            kept, size = (sum(column['width'] for column in columns)
                          for columns in (self.columns, self.record_columns))
            if kept != size:
                rows = b''.join(rows[start:start + kept] for start in range(0, len(rows), size))
            metadata = self.describe(index, rows, ticks, data, assumptions)
            if self.loaded:
                tolerances = {(column['kind'], column['name']): column['tolerance'] for column in self.columns}
                details = {}
                verdict, lines, result = compare(self.names[index], self.loaded[index], metadata, rows, tolerances,
                                                 details)
                self.details = details or None
                self.results.append({'scenario': str(self.scenarios[index]), 'baseline': self.names[index], **result})
                atomic_json(self.work / 'changes.json', self.results)
                if verdict == 'CHANGED':
                    lines.append(f'  full list: {self.work / "changes.json"}' if self.keep_changes
                                 else '  use --work-dir to keep the full list in changes.json')
            if self.save_paths:
                path = self.save_paths[index]
                if expected == 'FAIL':
                    lines.append(f'Baseline not saved, because the run failed: {path.name}')
                else:
                    save_baseline(path, metadata, rows)
                    lines.append(f'Saved baseline {path}')
        except (OSError, ValueError) as exc:
            verdict = 'ERROR'
            lines = [f'ERROR: baseline of {self.scenarios[index].name}: {exc}', *lines]
        return verdict, lines
