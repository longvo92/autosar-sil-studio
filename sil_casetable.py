"""A test case as a table: the notation of its values, its steps in words, and the CSV form of its file.

A test case is a JSON or a CSV file; both hold the same and are read into the same object. Nothing here needs the project,
so what a value means to it is not checked; see sil_testcase for that.
"""
import codecs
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
    if data.removeprefix(codecs.BOM_UTF8).lstrip()[:1] in (b'{', b'['):
        spec = json.loads(data.decode('utf-8-sig'), object_pairs_hook=unique_object)
    else:
        spec = parse_csv(data)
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


# The entries beside the steps as the first lines of a CSV file name them, and those of the tolerances of one signal.
HEADINGS = {'description': 'Description', 'requirement': 'Requirement', 'draft': 'Draft', 'duration_ms': 'Duration (ms)',
            'time_tolerance_ms': 'Time tolerance (ms)'}
TEXTS = ('description', 'requirement')
OF_SIGNAL = (('time_ms', 'Time tolerance of {} (ms)', re.compile(r'time tolerance of (.+) \(ms\)', re.I)),
             ('value', 'Tolerance of {}', re.compile(r'tolerance of (.+)', re.I)))
STEP_HEADING = ('step', 'time (ms)')


def plain(text):
    """A text that a spreadsheet takes for a text and not for a formula; see unplain."""
    return f"'{text}" if text.startswith(("'", '=', '@', '+', '-')) and number_of(text) is None else text


def unplain(text):
    return text.removeprefix("'")


def heading_of(text):
    """(key, None) or (key of a tolerance, signal) of the first cell of a line above the steps, or None."""
    text = text.strip()
    for key, title in HEADINGS.items():
        if text.casefold() == title.casefold():
            return key, None
    for key, _, pattern in OF_SIGNAL:
        found = pattern.fullmatch(text)
        if found:
            return key, found[1]
    return None


def case_rows(stream):
    """The reader of a CSV file that is a test case, at the line after its heading, with (heading, lines above it); None
    for any other CSV file. ValueError for one that begins like a test case and has no steps.

    A spreadsheet separates by commas, semicolons or tabs, as the system tells it.
    """
    begun = False
    for separator in ',;\t':
        stream.seek(0)
        reader, head = csv.reader(stream, delimiter=separator, strict=True), []
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            if tuple(cell.strip().casefold() for cell in row[:2]) == STEP_HEADING:
                return reader, row, head
            if heading_of(row[0]) is None:
                break
            head.append(row)
        begun = begun or len(head) > 0
    if begun:
        raise ValueError('it begins like a test case, but no line begins with "Step" and "Time (ms)"')
    return None


def is_case_csv(path):
    """Whether a CSV file is a test case and neither a CSV scenario nor another table; only its first lines are read."""
    with path.open(encoding='utf-8-sig', errors='replace', newline='') as stream:
        return case_rows(stream) is not None


def parse_csv(data):
    """The content of a CSV test case as its JSON file would have it. What a cell holds is checked by a run, so that all
    problems are named at once; only what has no place in a test case is an error here."""
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError as exc:
        raise ValueError('it is not in UTF-8; save it as "CSV UTF-8" in the spreadsheet') from exc
    try:
        found = case_rows(io.StringIO(text, newline=''))
        if found is None:
            raise ValueError('it is not a test case: no line begins with "Step" and "Time (ms)"')
        reader, heading, head = found
        spec = parse_head(head)
        columns = [parse_heading(number, cell) for number, cell in enumerate(heading[2:], 3)]
        named = [column for column in columns if column is not None]
        twice = next((column for column in named if named.count(column) > 1), None)
        if twice:
            raise ValueError(f'the column "{" ".join(twice).strip()}" is there twice')
        spec['steps'] = [parse_step(row, columns, reader.line_num) for row in reader if any(cell.strip() for cell in row)]
    except csv.Error as exc:
        raise ValueError(f'it cannot be read as CSV: {exc}') from exc
    return spec


def parse_head(rows):
    spec, tolerances = {}, {}
    for row in rows:
        (key, signal), value = heading_of(row[0]), row[1] if len(row) > 1 else ''
        if any(cell.strip() for cell in row[2:]):
            raise ValueError(f'"{row[0]}" has more than one value')
        if not value.strip():
            continue
        place = spec if signal is None else tolerances.setdefault(signal, {})
        if key in place:
            raise ValueError(f'"{row[0]}" is there twice')
        place[key] = unplain(value) if signal is None and key in TEXTS else scalar(value)
    return {**spec, **({'tolerances': tolerances} if tolerances else {})}


def parse_heading(number, cell):
    """(part, signal) of the heading of a column, ('comment', '') or None for one without a heading."""
    text = cell.strip()
    part, _, name = text.partition(' ')
    if not text or text.casefold() == 'comment':
        return ('comment', '') if text else None
    if part.casefold() not in (SET, EXPECT) or not name.strip():
        raise ValueError(f'the heading "{text}" of column {number} is none of Comment, set SIGNAL and expect SIGNAL')
    return part.casefold(), name.strip()


def parse_step(row, columns, line):
    if any(cell.strip() for cell in row[len(columns) + 2:]) or \
            any(cell.strip() for column, cell in zip(columns, row[2:]) if column is None):
        raise ValueError(f'line {line} has a value in a column without a heading')
    # The number of the step is for the reader: a line that was put in between needs no new numbers after it.
    step = {'time_ms': scalar(row[1]) if len(row) > 1 else ''}
    for column, cell in zip(columns, row[2:]):
        if column == ('comment', ''):
            if cell:
                step['comment'] = unplain(cell)
        elif column is not None and cell.strip():
            step.setdefault(column[0], {})[column[1]] = parse_cell(column[0], unplain(cell.strip()))
    return step


def written(spec):
    """What a test case says, as a text to compare; what is empty says nothing."""
    steps = [{key: value for key, value in step.items() if key not in (SET, EXPECT, 'comment') or value not in ({}, '')}
             for step in spec['steps']]
    head = {key: value for key, value in spec.items() if key not in (*TEXTS, 'tolerances') or value not in ('', {})}
    return json.dumps({**head, 'steps': steps}, sort_keys=True)


def case_csv(spec):
    """The bytes of a CSV file with the same content: the entries beside the steps, then a row per step and a column per
    signal. An empty Set cell means that the input keeps its value. ValueError if the file could not hold everything."""
    columns = [(part, name) for part in (SET, EXPECT)
               for name in dict.fromkeys(name for step in spec['steps'] for name in step.get(part, {}))]
    stream = io.StringIO(newline='')
    writer = csv.writer(stream)
    head = [[title, plain(str(spec[key])) if key in TEXTS else scalar_text(spec[key])]
            for key, title in HEADINGS.items() if spec.get(key, '') != '']
    tolerances = spec.get('tolerances', {})
    for name, entry in tolerances.items() if isinstance(tolerances, dict) else ():
        head += [[title.format(name), scalar_text(entry[key])] for key, title, _ in reversed(OF_SIGNAL)
                 if isinstance(entry, dict) and key in entry]
    writer.writerows(head + [[]] if head else [])
    writer.writerow(['Step', 'Time (ms)', 'Comment', *(f'{part} {name}' for part, name in columns)])
    for number, step in enumerate(spec['steps'], 1):
        writer.writerow([number, step['time_ms'], plain(str(step.get('comment', ''))),
                         *(plain(format_cell(part, step[part][name])) if name in step.get(part, {}) else ''
                           for part, name in columns)])
    # With its mark a spreadsheet reads the letters outside ASCII, such as that of a tolerance.
    data = stream.getvalue().encode('utf-8-sig')
    try:
        same = written(parse_csv(data)) == written(spec)
    except ValueError:
        same = False
    if not same:
        raise ValueError('it holds something that a CSV file cannot, such as an entry that no test case has; '
                         'correct it or keep it as JSON')
    return data


def load_case(path):
    """The content of a test case file as it is, for a check that names every problem of it."""
    try:
        if path.suffix.lower() == '.csv':
            return parse_csv(path.read_bytes())
        return json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)
    except ValueError as exc:
        raise ValueError(f'{path}: {exc}') from exc


def case_bytes(spec, path):
    """The file of a test case in the form that the ending of its name asks for."""
    from sil_testcase import case_text

    return case_csv(spec) if path.suffix.lower() == '.csv' else case_text(spec).encode('utf-8')


def convert_case(source, target):
    """Write a test case file in the other form, or anew in its own, and return the lines to report."""
    try:
        spec = read_case(source.read_bytes())
        data = case_bytes(spec, target)
    except ValueError as exc:
        raise ValueError(f'{source}: {exc}') from exc
    with target.open('xb') as stream:
        stream.write(data)
    return [f'Wrote {target}: {len(spec["steps"])} steps, the same test case as {source.name}']
