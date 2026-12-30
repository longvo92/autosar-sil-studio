"""A test case as a table for a reader: the notation of its values, its steps one by one and as a CSV file.

Nothing here needs the project, so what a value means to it is not checked; see sil_testcase for that.
"""
import csv
import io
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


def read_case(data):
    """The content of a test case file, given as bytes; ValueError if a table could not show it as it is."""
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
    return spec


def when_text(time, value):
    """In which ticks an expected value is judged, in words."""
    spec = value if isinstance(value, dict) else {}
    parts = []
    if 'within_ms' in spec:
        within = spec['within_ms']
        end = f', by {time + within} ms' if isinstance(within, int) else ''
        parts.append(f'once within {within} ms{end}')
    if 'until_ms' in spec:
        parts.append(f'in every tick until {spec["until_ms"]} ms')
    if 'time_tolerance_ms' in spec:
        parts.append(f'may come {spec["time_tolerance_ms"]} ms early or late')
    return ', '.join(parts) or 'in the tick of the step'


def case_lines(spec):
    """[(number of the step, time in ms, 'set', 'expect' or '', signal, value, what it was before or when it is judged,
    comment of the step)], a line per value; a step without any has one line."""
    lines, held = [], {}
    for number, step in enumerate(spec['steps'], 1):
        time, comment, count = step['time_ms'], str(step.get('comment', '')), len(lines)
        for name, value in step.get(SET, {}).items():
            text = format_cell(SET, value)
            lines.append((number, time, SET, name, text, f'was {held[name]}' if name in held else '', comment))
            held[name] = text
        for name, value in step.get(EXPECT, {}).items():
            timing = ('within_ms', 'until_ms', 'time_tolerance_ms')
            level = {key: item for key, item in value.items() if key not in timing} if isinstance(value, dict) else value
            level = level['equals'] if isinstance(level, dict) and set(level) == {'equals'} else level
            lines.append((number, time, EXPECT, name, format_cell(EXPECT, level), when_text(time, value), comment))
        if len(lines) == count:
            lines.append((number, time, '', '', '', '', comment))
    return lines


def head_lines(spec):
    """What stands beside the steps, in words."""
    lines = [f'{title}: {spec[key]}' for key, title in (('description', 'Description'), ('requirement', 'Requirement'))
             if spec.get(key)]
    if spec.get('draft'):
        lines.append('Draft: nobody has approved yet what it expects')
    if 'duration_ms' in spec:
        lines.append(f'Duration: {spec["duration_ms"]} ms')
    if 'time_tolerance_ms' in spec:
        lines.append(f'Time tolerance of every check that gives none: {spec["time_tolerance_ms"]} ms')
    given = spec.get('tolerances', {})
    for name, entry in given.items() if isinstance(given, dict) else ():
        entry = entry if isinstance(entry, dict) else {}
        parts = [f'\u00b1 {entry[key]}{unit}' for key, unit in (('value', ''), ('time_ms', ' ms')) if key in entry]
        lines.append(f'Tolerance of {name}: {", ".join(parts)}')
    return lines


def plain(text):
    """A text that a spreadsheet does not take for a formula."""
    return f"'{text}" if text.startswith(('=', '@', '+')) and number_of(text) is None else text


def case_csv(spec):
    """The bytes of a CSV file with a row per step and a column per signal, for a spreadsheet and not for a run.

    An empty Set cell means that the input keeps its value. The heading of the time is not that of a CSV scenario, so
    that a folder of tests does not take the file for one.
    """
    columns = [(part, name) for part in (SET, EXPECT)
               for name in dict.fromkeys(name for step in spec['steps'] for name in step.get(part, {}))]
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow(['Step', 'Time (ms)', 'Comment', *(f'{part} {name}' for part, name in columns)])
    for number, step in enumerate(spec['steps'], 1):
        writer.writerow([number, step['time_ms'], plain(str(step.get('comment', ''))),
                         *(plain(format_cell(part, step[part][name])) if name in step.get(part, {}) else ''
                           for part, name in columns)])
    # With its mark a spreadsheet reads the letters outside ASCII, such as that of a tolerance.
    return stream.getvalue().encode('utf-8-sig')


def write_case_csv(source, target):
    """Write a test case file as a new CSV file and return the lines to report."""
    try:
        spec = read_case(source.read_bytes())
    except ValueError as exc:
        raise ValueError(f'{source}: {exc}') from exc
    data = case_csv(spec)
    with target.open('xb') as stream:
        stream.write(data)
    return [f'Wrote {target}: {len(spec["steps"])} steps. It is for reading; a run takes the JSON file.',
            *(f'  Not in the table: {line}' for line in head_lines(spec))]
