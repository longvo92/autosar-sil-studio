"""Scenario adapters, comparison policies and validated replay dataset encoding."""
from contextlib import closing
import csv
from dataclasses import dataclass, field
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import zlib

from sil_casetable import is_case_csv, load_case
from sil_contract import check, float32_number, integer, keys, mapping, number, real_number, unique_object


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)


def policies(path, fields):
    if path is None:
        return {}
    result = {}
    for name, spec in mapping(read_json(path)).items():
        check(name.startswith('expect.') and name in fields, f'Unknown comparison field {name}')
        keys(spec, ('mode',), ('tolerance',))
        if spec['mode'] == 'exact':
            check('tolerance' not in spec, f'Exact comparison cannot have a tolerance: {name}')
            result[name] = 0
        elif spec['mode'] == 'absolute':
            check('tolerance' in spec, f'Missing tolerance for {name}')
            field = fields[name]
            check(not name.startswith(('expect.count.', 'expect.status.')) and (field.is_float or field.limit > 1),
                  f'Comparison requires exact matching for {name}')
            if field.is_float:
                tolerance = real_number(spec['tolerance'])
                check(tolerance >= 0, f'Negative comparison tolerance for {name}')
                result[name] = tolerance
            else:
                result[name] = number(spec['tolerance'], field.limit - field.minimum)
        else:
            raise ValueError(f'Unsupported comparison mode for {name}: {spec["mode"]}')
    return result


def scenario_paths(explicit, batches, default):
    paths = list(explicit or [])
    for batch in batches or []:
        entries = read_json(batch)
        check(isinstance(entries, list) and entries and all(isinstance(name, str) for name in entries),
              f'Invalid scenario batch {batch}')
        paths.extend(batch.parent / name for name in entries)
    if not paths:
        check(default is not None, 'Missing scenario')
        paths = [Path(default)]
    return [path.resolve() for path in paths]


def csv_rows(scenario):
    with scenario.open(encoding='utf-8-sig', newline='') as stream:
        yield from csv.reader(stream, strict=True)


def hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def blf_rows(scenario, tick):
    """Map raw unsigned CAN payload fields to complete, fixed-time replay rows."""
    try:
        import can
        from can.io.blf import BLFParseError
    except ImportError as exc:
        raise ValueError('BLF replay requires the optional python-can package') from exc
    spec = read_json(scenario)
    keys(spec, ('blf', 'rows', 'columns'))
    log = (scenario.parent / spec['blf']).resolve()
    check(log.suffix.lower() == '.blf' and log.is_file(), f'Invalid BLF log {log}')
    count = number(spec['rows'], 2147483647 // tick + 1)
    check(count and isinstance(spec['columns'], dict) and spec['columns'], 'Missing BLF rows or columns')
    columns = []
    for name, column in spec['columns'].items():
        keys(column, ('id', 'start_bit', 'length'), ('extended', 'channel'))
        extended = column.get('extended', False)
        check(isinstance(extended, bool), f'Invalid extended flag for {name}')
        can_id = number(column['id'], 0x1FFFFFFF if extended else 0x7FF)
        channel = number(column['channel']) if 'channel' in column else None
        start, length = number(column['start_bit'], 511), number(column['length'], 16)
        check(length and start + length <= 512, f'Invalid BLF bit range for {name}')
        columns.append((name, can_id, extended, channel, start, length))
    names = [entry[0] for entry in columns]
    yield ['time_ms', *names]

    def complete(index, values):
        missing = set(names) - values.keys()
        check(not missing, f'Missing BLF samples at {index*tick} ms: {", ".join(sorted(missing))}')
        return [index * tick, *(values[name] for name in names)]

    def messages():
        try:
            with can.BLFReader(str(log)) as reader:
                yield from reader
        except (BLFParseError, can.CanError, struct.error, zlib.error) as exc:
            raise ValueError(f'Invalid BLF log {log}: {exc}') from exc

    origin, previous, bucket, values = None, None, 0, {}
    with closing(messages()) as reader:
        for message in reader:
            check(math.isfinite(message.timestamp), 'Invalid BLF timestamp')
            if origin is None:
                origin = message.timestamp
            elapsed_us = round((message.timestamp - origin) * 1_000_000)
            check(elapsed_us >= 0 and (previous is None or elapsed_us >= previous), 'Out-of-order BLF timestamp')
            previous = elapsed_us
            target = elapsed_us // (tick * 1000)
            while bucket < min(target, count):
                yield complete(bucket, values)
                bucket += 1
                values = {}
            if target >= count:
                continue
            for name, can_id, extended, channel, start, length in columns:
                if (message.arbitration_id != can_id or message.is_extended_id != extended
                        or (channel is not None and channel != message.channel)):
                    continue
                check(not message.is_remote_frame and not message.is_error_frame and start + length <= len(message.data) * 8,
                      f'Invalid BLF frame payload for {name}')
                check(name not in values, f'Duplicate BLF sample for {name} at {bucket*tick} ms')
                values[name] = (int.from_bytes(message.data, 'little') >> start) & ((1 << length) - 1)
    while bucket < count:
        yield complete(bucket, values)
        bucket += 1
        values = {}


@dataclass
class ScenarioData:
    """What one encoded scenario supplies, and what a verdict on it has to know."""

    columns: list
    ticks: int
    # Ticks before this time are replayed, but neither compared with expected values nor with a baseline.
    warmup: int = 0
    expected: bool = True
    # What a log scenario holds, limits, skips or does not judge.
    notes: list = field(default_factory=list)
    # The files besides the scenario itself that decide the input values, by kind.
    files: dict = field(default_factory=dict)
    # The SHA-256 of the scenario and of these files, taken before they were read: a file that changes during a long
    # build must not lend its new hash to the old values.
    hashes: dict = field(default_factory=dict)
    # A log scenario takes its warm-up from its own descriptor.
    log: bool = False
    # The logged outputs of a log, for display only, and the spans in ms in which a set. column lacks samples.
    logged: list = field(default_factory=list)
    held: dict = field(default_factory=dict)
    # The checks of a test case, which are judged on its record, or None; and what failed: {position: ticks}.
    checks: list | None = None
    failed: dict = field(default_factory=dict)

    def judged(self, tick):
        """Whether any expected value lies outside the warm-up."""
        return self.expected and (self.ticks - 1) * tick >= self.warmup


def unknown_fields(names, fields):
    """Name every unknown column, with the fields of the same kind that resemble it most."""
    def words(name):
        return set(re.split(r'[._\[\]]+', name.lower())) - {'', 'set', 'out', 'status', 'expect', 'in', 'count'}

    lines = []
    for name in names:
        # A response is easily taken for an input, so set., out. and status. count as one kind.
        observed, wanted = name.startswith('expect.'), words(name)
        ranked = sorted((-len(wanted & words(field)) / len(wanted | words(field)), field) for field in fields
                        if field.startswith('expect.') == observed and wanted & words(field))
        close = [field for score, field in ranked if score <= -0.4][:3]
        lines.append(name + (f' (similar: {", ".join(close)})' if close else ''))
    if len(lines) == 1:
        return f'Unknown field {lines[0]}'
    return '\n'.join([f'{len(lines)} unknown fields', *(f'  {line}' for line in lines)])


def write_dataset(scenario, dataset, fields, tick, *, model=None, outdated=False, require_expected=True,
                  tolerances=None):
    """Validate rows and stream field IDs and typed scalar values to a binary file.

    model describes the composition for log scenarios; outdated marks a work directory that has no such description.
    tolerances are those of the command line for test cases.
    """
    field_ids = {name: index for index, name in enumerate(fields)}
    check(scenario.suffix.lower() != '.blf', 'Supply a JSON BLF mapping instead of a raw BLF path')
    files, hashes = {}, {scenario: hash_file(scenario)}
    table = scenario.suffix.lower() == '.csv' and is_case_csv(scenario)
    if table or scenario.suffix.lower() == '.json':
        spec = load_case(scenario) if table else read_json(scenario)
        if isinstance(spec, dict) and 'log' in spec:
            check(not outdated,
                  'This work directory was generated by an older version that cannot replay logs; regenerate it')
            check(not require_expected, 'Missing expected output')
            from sil_logs import write_log_dataset
            return write_log_dataset(scenario, spec, dataset, fields, model, tick, hashes)
        from sil_testcase import is_test_case, write_test_dataset
        if is_test_case(spec):
            check(not outdated, 'This work directory was generated by an older version that cannot run test cases; '
                                'regenerate it')
            return write_test_dataset(spec, dataset, fields, model, tick, hashes, tolerances)
        rows = blf_rows(scenario, tick)
        if isinstance(spec, dict) and isinstance(spec.get('blf'), str):
            log = (scenario.parent / spec['blf']).resolve()
            files['log'] = [log]
            if log.is_file():
                hashes[log] = hash_file(log)
    else:
        rows = csv_rows(scenario)
    with closing(rows) as reader:
        cols = next(reader, [])
        check(cols and cols[0] == 'time_ms' and len(cols) == len(set(cols)), 'Invalid CSV header')
        unknown = [c for c in cols[1:] if c not in fields]
        check(not unknown, unknown_fields(unknown, fields) if unknown else '')
        expected = any(c.startswith('expect.') for c in cols)
        check(expected or not require_expected, 'Missing expected output')
        required = {k for k, field in fields.items() if field.required}
        missing = sorted(required.difference(cols))
        check(not missing, f'Missing service response: {", ".join(missing)}')
        columns = cols[1:]
        if scenario.suffix.lower() == '.json':
            for c in columns:
                check(not fields[c].signed and fields[c].width <= 2,
                      f'BLF mapping supports unsigned integer fields up to 16 bits only: {c}')
        row_format = struct.Struct('<' + ''.join(fields[c].row_code for c in columns))
        with dataset.open('wb') as output:
            output.write(struct.pack('<II', 0, len(columns)))
            output.write(struct.pack(f'<{len(columns)}I', *(field_ids[c] for c in columns)))
            count = 0
            for row in reader:
                check(len(row) == len(cols) and number(row[0], 2147483647) == count * tick,
                      f'Expected full tick at {count*tick} ms')
                values = [float32_number(x) if fields[c].is_float else integer(x, fields[c].minimum, fields[c].limit)
                          for c, x in zip(columns, row[1:])]
                output.write(row_format.pack(*values))
                count += 1
            check(count, 'Empty scenario')
            output.seek(0)
            output.write(struct.pack('<I', count))
    return ScenarioData(columns, count, expected=expected, files=files, hashes=hashes)


def assumption_lines(assumptions, columns):
    """List what one scenario leaves open or leaves to constant values."""
    supplied = set(columns)
    lines = []
    for entry in assumptions:
        kind, name, fields = entry['kind'], entry['name'], entry['fields']
        if kind == 'irv':
            lines.append(f'inter-runnable variable {name} is never written, held at {entry["value"]}')
            continue
        missing = [(label, value) for column, label, value in fields if column not in supplied]
        # Metadata of an earlier version has neither offered_by nor automatic.
        if entry.get('offered_by'):
            lines.append(f'operation {name} is not connected although {", ".join(entry["offered_by"])} provides its '
                         'interface; a connector may be missing')
        if entry.get('automatic') and missing:
            if len(missing) == len(fields):
                outputs = dict.fromkeys(re.split(r'[.\[]', label)[1] for _, label, _ in fields[1:])
                answer = 'and no given response, answered with status=0' + (f' and zero in {", ".join(outputs)}' if outputs else '')
            else:
                answer = 'and no given ' + ' '.join(f'{label}, taken as {value};' for label, value in missing).rstrip(';')
            lines.append(f'{"unconnected " if entry["unconnected"] else ""}operation {name} has no provider {answer}')
            continue
        if entry['unconnected']:
            lines.append(f'unconnected {kind} {name}')
        if not missing:
            continue
        if kind == 'operation':
            lines.append(f'operation {name} answers ' + ' '.join(f'{label}={value}' for label, value in missing))
        elif len(missing) == len(fields):
            lines.append(f'input {name} held at {entry["value"]}')
        else:
            lines.extend(f'input {label} held at {value}' for label, value in missing)
    return lines


# What a line of the assumptions is about, the riskiest first: (group, title, pattern of its lines).
ASSUMPTION_GROUPS = (
    ('connector', 'Connectors that may be missing', r'operation .*a connector may be missing$'),
    ('no data', 'Inputs without data', r'input \S+ (held at|has no sample)|inter-runnable variable '),
    ('altered', 'Samples that were limited, skipped or mixed', r'input .*limited to the range|message '),
    ('other', 'Other', None),
    ('late', 'Inputs held until their first sample', r'input \S+ is held at '),
    # Said of every such input, also of one that the scenario sets.
    ('unconnected', 'Unconnected inputs', r'unconnected input '),
    ('stub', 'Operations answered by a stub', r'(unconnected )?operation '),
    ('constant', 'Constants', r'input \S+ is the constant '),
    ('not judged', 'Not judged', r'logged output |warm-up: '))


def group_assumptions(lines):
    """Sort the lines into their groups; return [(group, title, lines)] of those that are not empty."""
    found = {group: [] for group, _, _ in ASSUMPTION_GROUPS}
    for line in lines:
        found[next((group for group, _, pattern in ASSUMPTION_GROUPS if pattern and re.match(pattern, line)),
                   'other')].append(line)
    return [(group, title, found[group]) for group, title, _ in ASSUMPTION_GROUPS if found[group]]


def inputs_without_data(lines):
    """How many inputs and inter-runnable variables the lines say are held for the whole run."""
    held = [found for group, _, found in group_assumptions(lines) if group == 'no data']
    # The fields of a record or an array are one input.
    return len({re.split(r'[.\[]', line.split()[1])[0] if line.startswith('input ') else line
                for line in (held[0] if held else [])})


def dataset_name(index):
    return f'scenario-{index + 1}.bin'


def prepare_replay(scenarios, directory, fields, tick, **options):
    """Encode every scenario and return its ScenarioData; options are those of write_dataset."""
    directory.mkdir(parents=True, exist_ok=True)
    result = []
    for index, scenario in enumerate(scenarios):
        try:
            result.append(write_dataset(scenario, directory / dataset_name(index), fields, tick, **options))
        except (ValueError, csv.Error, OSError) as exc:
            raise ValueError(f'{scenario}: {exc}') from exc
    return result


def prepare_datasets(scenarios, directory, fields, tick):
    """Encode scenarios that have expected values and return the columns each one supplies."""
    return [data.columns for data in prepare_replay(scenarios, directory, fields, tick)]
