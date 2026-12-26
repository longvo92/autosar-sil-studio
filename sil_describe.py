"""What somebody has to know to write a test case without the project: a person, or a program such as an AI.

The catalog names every signal that a test case can set or expect, with its unit, range and texts, and explains the
format. The check says what is wrong with a test case by the rules of a run, but needs no compiler.
"""
import json
from pathlib import Path
import tempfile

from sil_contract import INTEGER_RANGES, check
from sil_scenarios import read_json
from sil_testcase import Names, is_test_case, write_test_dataset


HOW_TO = (
    'A test case is a JSON file with "steps". It is one continuous run: an input keeps its value until a later step sets '
    'it again, and the components keep their state.',
    'time_ms of a step is a multiple of tick_ms and larger than that of the step before. The run ends with the last step '
    'or check, or lasts duration_ms.',
    'set takes the names of "inputs", expect those of "expectable". Name only what changes in a step.',
    'Values are physical, in the given unit. A signal with texts takes one of them, a boolean true or false. A signal '
    'with "raw_only" takes {"raw": 7} in set, and "raw": true beside the limits in expect.',
    'A value that lies between two steps of "resolution", or outside min and max, is an error. It is never rounded.',
    'An input with "required" needs a value at 0 ms. The others start with "initial".',
    'An expected value is what the signal holds at the end of the tick, after the components ran with the inputs of the '
    'same step.',
    'expect takes a value, or an object: {"equals": 80, "tolerance": 0.5}, {"min": 5, "max": 80}, with "until_ms": 490 '
    'if it holds in every tick up to that time, or "within_ms": 20 if one tick up to that long after the step is enough. '
    'Without them only the tick of the step is checked.',
    '"time_tolerance_ms": 20 in such an object lets the value come that much earlier or later and then stay.',
    'A name that starts with count. is the number of calls in the tick; one with status., in. or out. has a value only in '
    'a tick with such a call.',
    'Take expected values from the requirement, never from the outputs of a run: a fault of the code would become an '
    'expected value. Write "draft": true until a person has approved the test case.')
EXAMPLE = {'description': 'What this test case shows', 'requirement': 'REQ-1', 'draft': True, 'steps': []}


def signal_entry(names, name, column, unit):
    """The name of a signal with its type, unit and range in the values of a test case."""
    quantity, entry = names.quantity(column), {'name': name, 'type': column['type']}
    if unit:
        entry['unit'] = unit
    if column['type'] == 'boolean' and set(quantity.texts.values()) == {'FALSE', 'TRUE'}:
        return entry
    if quantity.texts:
        entry['texts'] = list(quantity.texts.values())
        return entry
    if quantity.unknown or quantity.scaling == 'unsupported':
        entry['raw_only'] = True
        quantity = names.quantity(column, raw=True)
    if column['type'] != 'float32':
        ends = sorted(quantity.physical(raw) for raw in INTEGER_RANGES[column['type']])
        entry['min'], entry['max'] = map(plain, ends)
        _, n1, d0 = quantity.factors()
        if abs(n1 / d0) != 1:
            entry['resolution'] = plain(abs(n1 / d0))
    return entry


def plain(value):
    return int(value) if value == int(value) else float(value)


def units_of(description):
    """{(kind, column): unit} of everything that has one."""
    units = {}
    for signal in description['signals']:
        units.update({('signal', name): signal.get('unit') for name in signal['columns']})
    for irv in description['irvs']:
        units['irv', irv['column']] = irv.get('unit')
    for service in description['services']:
        for client in service['clients']:
            for argument in client['arguments']:
                end = f'{client["endpoint"]}.{argument["name"]}'
                units.update(dict.fromkeys((('call', f'in.{end}'), ('call', f'out.{end}'),
                                            ('stub', f'out.{service["name"]}.{argument["name"]}')), argument.get('unit')))
    return units


def catalog(project, fields, model, tick):
    check(model is not None, 'A test case needs a composition project')
    names, description = Names(fields, model), model['description']
    units, signals = units_of(description), {}
    for signal in description['signals']:
        signals.update(dict.fromkeys(signal['columns'], signal))
    inputs, expectable = [], []
    for field, spec in fields.items():
        if field.startswith('expect.'):
            continue
        name, column = field.removeprefix('set.'), names.inputs.get(field)
        if column is None or name.startswith('status.'):
            # The status of an answer has no unit, and its range is not that of the column which records it.
            entry, column = {'name': name, 'type': 'uint8', 'min': 0, 'max': spec.limit}, None
        else:
            entry = signal_entry(names, name, column, units.get((column['kind'], column['name'])))
        if spec.required:
            entry['required'] = True
        elif names.initial.get(field) is not None:
            entry['initial'] = names.initial[field] if column is None else \
                names.quantity(column).written(names.initial[field])
        signal = signals.get(column['name']) if column and column['kind'] == 'signal' else None
        if signal:
            # An input that no code reads changes nothing, whatever a step sets it to.
            entry['read_by'] = [reader for reader in signal['readers'] if reader not in signal.get('unread', ())]
        inputs.append(entry)
    for field, index in model['expected'].items():
        column = names.columns[index]
        if column['role'] == 'input':
            continue
        entry = signal_entry(names, field.removeprefix('expect.'), column, units.get((column['kind'], column['name'])))
        signal = signals.get(column['name']) if column['kind'] == 'signal' else None
        if signal and signal['writer']:
            entry['written_by'] = signal['writer']
        expectable.append(entry)
    return {'project': project.name, 'tick_ms': tick, 'how_to': list(HOW_TO), 'example': example(inputs, expectable, tick),
            'schedule': description['schedule'], 'inputs': inputs, 'expectable': expectable}


def example(inputs, expectable, tick):
    """A test case that can be checked as it is, with the names of this project."""
    def value(entry):
        if entry['type'] == 'boolean' and 'texts' not in entry:
            return False
        if 'texts' in entry:
            return entry['texts'][0]
        found = entry.get('initial', entry.get('min', 0))
        return found if not entry.get('raw_only') or isinstance(found, dict) else {'raw': found}

    first = {entry['name']: value(entry) for entry in inputs if entry.get('required')}
    free = next((entry for entry in inputs if entry.get('read_by') or 'read_by' not in entry), None)
    if free:
        first.setdefault(free['name'], value(free))
    steps = [{'time_ms': 0, 'set': first}]
    judged = next((entry for entry in expectable if 'written_by' in entry), None)
    if judged:
        found = value(judged)
        spec = {'equals': found['raw'], 'raw': True} if isinstance(found, dict) else {'equals': found}
        steps.append({'time_ms': 10 * tick, 'expect': {judged['name']: {**spec, 'within_ms': 2 * tick}}})
    return {**EXAMPLE, 'steps': steps}


def catalog_text(data):
    """One line per signal, so that a long catalog can be searched and read in parts."""
    parts = []
    for key, value in data.items():
        if isinstance(value, list) and value:
            lines = ',\n'.join(f'    {json.dumps(item, ensure_ascii=False)}' for item in value)
            parts.append(f'  {json.dumps(key)}: [\n{lines}\n  ]')
        else:
            parts.append(f'  {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}')
    return '{\n' + ',\n'.join(parts) + '\n}\n'


def write_catalog(target, project, fields, model, tick):
    """Write the catalog to a new file and return the lines to report."""
    data = catalog(project, fields, model, tick)
    with target.open('x', encoding='utf-8', newline='\n') as stream:
        stream.write(catalog_text(data))
    return [f'Wrote {target}: {len(data["inputs"])} inputs and {len(data["expectable"])} names that can be expected']


def check_test(path, fields, model, tick):
    """Return (whether a run would accept a test case, the lines to report). Nothing is run or judged."""
    try:
        spec = read_json(path)
        check(is_test_case(spec), 'it has no "steps", so it is no test case')
        with tempfile.TemporaryDirectory(prefix='asw-sil-') as folder:
            data = write_test_dataset(spec, Path(folder) / 'test.bin', fields, model, tick, {})
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError) as exc:
        return False, [f'WRONG  {path}', *(f'  {line}' for line in str(exc).splitlines())]
    count = len(data.checks)
    return True, [f'VALID  {path}: {data.ticks * tick} ms, {count} check{"s" * (count != 1)}'
                  + ('' if count else '; it expects nothing, so a run is NOT CHECKED'),
                  *(f'  {note}' for note in data.notes)]
