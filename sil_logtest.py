"""Turn a log scenario into a test case: the inputs that the log gives become steps that a person can change.

Nothing is approximated. A step names an input only where its value differs from the one before, and the test case is
encoded again and compared with the log scenario before it is written.
"""
import math
from pathlib import Path
import struct
import tempfile

from sil_contract import check
from sil_testcase import Names, case_text, write_test_dataset


WARMUP = 'The warm-up of the log scenario ends here; expect nothing before'


def read_changes(path, fields):
    """Yield (tick, [(field name, raw value)]) of a replay dataset, only with what differs from the tick before."""
    data = path.read_bytes()
    count, width = struct.unpack_from('<II', data)
    listed = list(fields)
    names = [listed[index] for index in struct.unpack_from(f'<{width}I', data, 8)]
    codes = [fields[name].row_code for name in names]
    # Compared bit by bit: 0.0 equals -0.0, but the code may tell them apart.
    row = struct.Struct('<' + ''.join('I' if code == 'f' else code for code in codes))
    offset, before = 8 + 4 * width, [None] * width
    check(len(data) == offset + count * row.size, 'The dataset of the log scenario is incomplete')
    for tick, values in enumerate(row.iter_unpack(memoryview(data)[offset:])):
        found = [(name, struct.unpack('<f', struct.pack('<I', new))[0] if code == 'f' else new)
                 for name, code, old, new in zip(names, codes, before, values) if new != old]
        before = values
        if found:
            yield tick, found


def written_values(names):
    """Return a function that gives the value of a test case for (field name, raw value)."""
    quantities, known = {}, {}

    def written(name, raw):
        if name not in names.inputs:
            return raw  # a status, which has no unit
        key = name, raw, math.copysign(1, raw)
        if key not in known:
            if name not in quantities:
                quantities[name] = names.quantity(names.inputs[name])
            known[key] = quantities[name].written(raw)
        return known[key]

    return written


def log_to_test(scenario, fields, model, tick):
    """Return (test case, notes about the log, counts) of a log scenario."""
    from sil_logs import write_log_dataset
    from sil_scenarios import read_json

    spec = read_json(scenario)
    check(isinstance(spec, dict) and 'log' in spec, 'This is not a log scenario')
    with tempfile.TemporaryDirectory(prefix='asw-sil-') as folder:
        source, copy = Path(folder) / 'log.bin', Path(folder) / 'test.bin'
        data = write_log_dataset(scenario, spec, source, fields, model, tick, {})
        written, steps = written_values(Names(fields, model)), {}
        for index, changes in read_changes(source, fields):
            steps[index * tick] = {'time_ms': index * tick,
                                   'set': {name.removeprefix('set.'): written(name, raw) for name, raw in changes}}
        values = sum(len(step['set']) for step in steps.values())
        notes = list(data.notes)
        start = -(-data.warmup // tick) * tick
        if data.warmup and start < data.ticks * tick:
            step = steps.setdefault(start, {'time_ms': start})
            steps[start] = {'time_ms': start, 'comment': WARMUP, **step}
        if data.warmup:
            notes.append(f'warm-up: the log scenario does not judge the ticks before {data.warmup} ms; a test case has '
                         'no warm-up, so expect nothing before that time')
        case = {'description': f'Inputs of {scenario.name}, from {Path(spec["log"]).name}',
                'duration_ms': data.ticks * tick, 'steps': [steps[time] for time in sorted(steps)]}
        write_test_dataset(case, copy, fields, model, tick, {})
        check(source.read_bytes() == copy.read_bytes(),
              'The test case would not give the inputs of the log scenario, so it is not written; please report this')
    return case, notes, {'steps': len(steps), 'values': values, 'signals': len(data.columns), 'ticks': data.ticks}


def write_log_test(scenario, target, fields, model, tick):
    """Write the test case of a log scenario to a new file and return the lines to report."""
    case, notes, counts = log_to_test(scenario, fields, model, tick)
    data = case_text(case).encode('utf-8')
    with target.open('xb') as stream:
        stream.write(data)
    total = counts['ticks'] * counts['signals']
    return [f'Wrote {target}: {counts["steps"]} steps with {counts["values"]} values of {counts["signals"]} inputs; the '
            f'other {total - counts["values"]} of {total} values only repeat the one before',
            *(f'  {note}' for note in notes),
            'Its inputs equal those of the log scenario in every tick. It expects nothing yet, so a run is NOT CHECKED.']
