"""Log scenarios: set the external inputs of a composition from a BLF log, its DBC and a definitions file.

The definitions file has the format of CAN Toolbox; its reader is vendored below vendor/. A tick takes the last
sample at or before its time. Everything that is held, limited, skipped or not judged is listed with the run.
Output rows are decoded to their own time stamps for display; they are never judged.
"""
from array import array
from contextlib import closing, contextmanager
from decimal import Decimal
import difflib
from fractions import Fraction
import importlib
import importlib.util
import math
from pathlib import Path
import struct
import sys
import zlib

from sil_contract import check, float32_number, keys, number


VENDOR = Path(__file__).resolve().parent / 'vendor'
# The files import each other under their own package names, in this order of dependencies.
VENDORED = (('can_toolbox', 'can_toolbox/__init__.py'),
            ('can_toolbox.blf_mat', 'can_toolbox/blf_mat/__init__.py'),
            ('can_toolbox.blf_mat.formula', 'can_toolbox/blf_mat/formula.py'),
            ('can_toolbox.blf_mat.definitions', 'can_toolbox/blf_mat/definitions.py'),
            ('can_toolbox.blf_mat.definition_tables', 'can_toolbox/blf_mat/definition_tables.py'))
PACKAGES = {'can': 'python-can', 'cantools': 'cantools', 'openpyxl': 'openpyxl', 'yaml': 'PyYAML'}
# Payload sizes of CAN FD frames above the eight bytes of classic CAN.
FD_SIZES = (12, 16, 20, 24, 32, 48, 64)
INTEGER_RANGES = {'uint8': (0, 255), 'uint16': (0, 65535), 'uint32': (0, 4294967295), 'sint8': (-128, 127),
                  'sint16': (-32768, 32767), 'sint32': (-2147483648, 2147483647), 'boolean': (0, 1)}
LAST_TICK_MS = 2147483647
# Cyclic messages start within this time; a later first sample deserves a look.
LATE_SAMPLE_US = 1_000_000


def missing_package(exc, purpose):
    name = (exc.name or '').partition('.')[0]
    package = PACKAGES.get(name, name)
    return ValueError(f'{purpose} needs the optional package {package}; install it with: pip install {package}')


def require(module, purpose):
    try:
        return importlib.import_module(module)
    except ImportError as exc:
        raise missing_package(exc, purpose) from exc


def toolbox_names():
    return [name for name in sys.modules if name == 'can_toolbox' or name.startswith('can_toolbox.')]


@contextmanager
def vendored_toolbox():
    """Yield the vendored definitions and formula modules; an installed can_toolbox is put back afterwards."""
    saved = {name: sys.modules.pop(name) for name in toolbox_names()}
    try:
        for name, relative in VENDORED:
            path = VENDOR / relative
            folders = [str(path.parent)] if path.name == '__init__.py' else None
            spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=folders)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
            parent, _, child = name.rpartition('.')
            if parent:
                setattr(sys.modules[parent], child, module)
        yield sys.modules['can_toolbox.blf_mat.definitions'], sys.modules['can_toolbox.blf_mat.formula']
    finally:
        for name in toolbox_names():
            del sys.modules[name]
        sys.modules.update(saved)


def formula_function(formula_module, formula):
    """Return the formula as a function of one plain number, evaluated from its parsed tree without numpy."""
    tree = formula_module._parse_signal_formula(formula)

    def apply(value):
        try:
            result = formula_module._eval_signal_formula_node(tree, float(value))
        except ArithmeticError as exc:
            raise ValueError(f'Formula {formula!r} fails for {value}: {exc}') from exc
        check(isinstance(result, float) and math.isfinite(result),
              f'Formula {formula!r} gives no finite number for {value}')
        return result

    return apply


def load_definitions(path):
    """Return (definitions, {formula: function}) of a signal definitions file."""
    with vendored_toolbox() as (definitions, formula):
        try:
            result = definitions.load_definitions(path)
        except ImportError as exc:
            raise missing_package(exc, f'The definitions file {path.name}') from exc
        functions = {element.formula: formula_function(formula, element.formula)
                     for interface in result.interfaces for element in interface.elements if element.formula}
    return result, functions


class Problems:
    """Collect the problems of one log scenario and report them together."""

    def __init__(self):
        # Message to the input that it is about, or '' for the scenario as a whole.
        self.found = {}

    def add(self, message, name=''):
        self.found.setdefault(message, name)

    def raise_found(self):
        if not self.found:
            return
        found = list(self.found)
        if len(found) == 1:
            raise ValueError(found[0])
        raise ValueError('\n'.join([f'{len(found)} problems found in the log scenario',
                                    *(f'  {message}' for message in found)]))


def norm(name):
    """Compare names the way CAN Toolbox does: letters and digits, lower case."""
    return ''.join(character for character in name.lower() if character.isascii() and character.isalnum())


def named(items, name):
    """Return the items with exactly this name, otherwise those whose name differs in spelling marks only."""
    exact = [item for item in items if item.name == name]
    return exact or [item for item in items if norm(item.name) == norm(name)]


def milliseconds(microseconds):
    return f'{microseconds / 1000:.10g} ms'


def model_value(element, function, value):
    """The value of a CAN physical value in model units: the value map, then the formula."""
    for can_value, mapped in element.value_map:
        if abs(value - can_value) <= 1e-9:
            value = mapped
            break
    return function(value) if function else value


class Input:
    """One external input of the composition and where its value comes from."""

    def __init__(self, name, signal, element, function):
        self.name, self.element, self.function = name, element, function
        self.type, self.initial, scaling = signal['type'], signal['initial'], signal['scaling']
        self.scaling = None if scaling is None else tuple(Fraction(Decimal(text)) for text in scaling)
        self.times, self.values = array('d'), array('d')
        self.converted = {}

    def raw(self, value):
        """Turn a CAN physical value, or the constant, into (raw value, limited)."""
        if value not in self.converted:
            self.converted[value] = self.convert(value)
        return self.converted[value]

    def convert(self, value):
        check(math.isfinite(value), f'receives the value {value}, which is not finite')
        value = model_value(self.element, self.function, value)
        if self.type == 'float32' and self.scaling is None:
            return float32_number(value), False
        # The shortest decimal text of the float is the value that was meant, so that halves stay halves.
        exact = Fraction(repr(float(value)))
        if self.scaling is not None:
            n0, n1, d0 = self.scaling
            exact = (exact * d0 - n0) / n1
        if self.type == 'float32':
            try:
                return float32_number(float(exact)), False
            except OverflowError as exc:
                raise ValueError(f'value {value} is outside the float32 range') from exc
        rounded = math.floor(abs(exact) + Fraction(1, 2))
        rounded = rounded if exact >= 0 else -rounded
        minimum, maximum = INTEGER_RANGES[self.type]
        limited = min(max(rounded, minimum), maximum)
        return limited, limited != rounded


def external_inputs(definitions, functions, signals, problems):
    """Match the input elements of the definitions with the external inputs of the composition."""
    external = sorted(name for name, signal in signals.items() if not signal['writer'])

    def similar(name):
        matches = difflib.get_close_matches(name, external, n=3)
        return f'; similar inputs: {", ".join(matches)}' if matches else '; no input has a similar name'

    inputs, outputs = {}, []
    for interface in definitions.interfaces:
        for element in interface.elements:
            name = f'{interface.name}_{element.name}'
            if interface.side == 'output':
                outputs.append((name, element, functions.get(element.formula)))
                continue
            signal, problem = signals.get(name), None
            if signal is None:
                problem = f'the composition has no external input {name}{similar(name)}'
            elif signal.get('ambiguous'):
                problem = f'{name} names several inputs or service outputs of the composition'
            elif signal['writer']:
                problem = f'{name} has a writer in the composition{similar(name)}'
            elif signal['type'] is None:
                problem = f'{name} has an aggregate type, which a log cannot set'
            elif not element.can_signal and element.constant is None:
                problem = 'needs a CAN signal or a constant'
            elif signal['scaling'] == 'unsupported':
                problem = f'the CompuMethod of {name} is not supported, so its physical values cannot be converted'
            elif name in inputs:
                problem = f'{name} is given twice'
            else:
                inputs[name] = Input(name, signal, element, functions.get(element.formula))
            if problem:
                problems.add(f'Input {interface.name}.{element.name}: {problem}', name)
    return inputs, outputs


def dbc_entries(scenario, spec, problems, hashes):
    """Return (file name, channel or None, database) of every DBC that can be read."""
    from sil_scenarios import hash_file

    check(isinstance(spec, list) and spec, 'Missing dbc list')
    cantools = require('cantools', 'A log scenario')
    result, paths = [], []
    for entry in spec:
        if isinstance(entry, str):
            entry = {'file': entry}
        keys(entry, ('file',), ('channel',))
        check(isinstance(entry['file'], str), 'A dbc entry needs a file name')
        channel = None
        if 'channel' in entry:
            channel = number(entry['channel'], 255)
            check(channel, 'DBC channels count from 1')
        path = (scenario.parent / entry['file']).resolve()
        paths.append(path)
        try:
            check(path.is_file(), 'the file does not exist')
            hashes[path] = hash_file(path)
            database = cantools.database.load_file(str(path), database_format='dbc', strict=False)
        except Exception as exc:  # cantools raises many types
            problems.add(f'Cannot read DBC {entry["file"]}: {exc}')
            continue
        result.append((path.name, channel, database))
    return result, paths


class Unit:
    """One DBC message that some input may take its value from."""

    def __init__(self, file, channel, message):
        self.file, self.channel, self.message = file, channel, message
        self.signals = {}
        self.frames, self.bad, self.first_bad = 0, 0, None
        self.channels = set()
        # Channels that carry the message although the DBC is for another one.
        self.elsewhere = set()

    def label(self):
        channel = f' on channel {self.channel}' if self.channel else ''
        return f'{self.message.name} (0x{self.message.frame_id:X}) of {self.file}{channel}'


def candidates(inputs, databases, problems, label_kind='Input', units=None):
    """Return {name: [(unit, signal name)]} for every input or output that reads CAN."""
    units, result = {} if units is None else units, {}
    for name, item in inputs.items():
        element = item.element
        if not element.can_signal:
            continue
        found, messages_found, signals_found = {}, False, False
        for file, channel, database in databases:
            messages = named(database.messages, element.message) if element.message else database.messages
            messages_found |= bool(messages)
            for message in messages:
                for signal in named(message.signals, element.can_signal):
                    signals_found = True
                    # The same definition in two DBC files decodes the same way, so it is one candidate.
                    identity = (channel, message.name, message.frame_id, message.is_extended_frame, message.length,
                                signal.name, signal.start, signal.length, signal.byte_order, signal.is_signed,
                                signal.is_float, str(signal.scale), str(signal.offset),
                                str(signal.multiplexer_ids), signal.multiplexer_signal)
                    key = file, channel, message.name, message.frame_id, message.is_extended_frame
                    if identity not in found:
                        unit = units.setdefault(key, Unit(file, channel, message))
                        found[identity] = unit, signal.name
        label = f'{label_kind} {name}'
        if element.message and not messages_found:
            problems.add(f'{label}: no DBC has a message {element.message}', name)
        elif not signals_found:
            where = f'message {element.message} has no signal' if element.message else 'no DBC has a signal'
            problems.add(f'{label}: {where} {element.can_signal}', name)
        else:
            result[name] = list(found.values())
    return result


def frames(log):
    """Yield the data frames of a BLF log; any read error stops the run."""
    can = require('can', 'A log scenario')
    from can.io.blf import BLFParseError
    try:
        # python-can leaves a file open whose header it rejects, so it is opened here.
        with log.open('rb') as stream, can.BLFReader(stream) as reader:
            for message in reader:
                if not message.is_error_frame and not message.is_remote_frame:
                    yield message
    except (BLFParseError, can.CanError, struct.error, zlib.error) as exc:
        raise ValueError(f'Invalid BLF log {log}: {exc}') from exc


def fitting_length(message, frame):
    if len(frame.data) == message.length:
        return True
    if not frame.is_fd or message.length <= 8:
        return False
    # CAN FD has fixed payload sizes, so a longer message is padded to the next one.
    return len(frame.data) == next((size for size in FD_SIZES if size >= message.length), 0)


def read_log(log, chosen):
    """Read the log once and keep the samples of the candidate messages only.

    Returns the time stamps of the first and last frame and {(unit, signal name): (times, values)}.
    """
    samples, table = {}, {}
    for entries in chosen.values():
        for unit, signal in entries:
            samples.setdefault((unit, signal), (array('d'), array('d')))
            unit.signals[signal] = samples[unit, signal]
            key = unit.message.frame_id, unit.message.is_extended_frame
            table.setdefault(key, {})[unit] = None
    first = last = None
    with closing(frames(log)) as reader:
        for frame in reader:
            stamp = frame.timestamp
            check(math.isfinite(stamp), f'Invalid time stamp in BLF log {log}')
            if first is None or stamp < first:
                first = stamp
            if last is None or stamp > last:
                last = stamp
            units = table.get((frame.arbitration_id, frame.is_extended_id))
            if not units:
                continue
            # python-can counts channels from 0; the descriptor counts them from 1, as CAN tools show them.
            channel = frame.channel + 1 if isinstance(frame.channel, int) else None
            for unit in units:
                if unit.channel is not None and unit.channel != channel:
                    unit.elsewhere.add(channel)
                    continue
                unit.frames += 1
                unit.channels.add(channel)
                decoded = None
                if fitting_length(unit.message, frame):
                    try:
                        decoded = unit.message.decode(bytes(frame.data), decode_choices=False, scaling=True)
                    except Exception:  # cantools raises many types, for example for an unknown multiplexer value
                        decoded = None
                if decoded is None:
                    unit.bad += 1
                    if unit.first_bad is None or stamp < unit.first_bad:
                        unit.first_bad = stamp
                    continue
                for signal, (times, values) in unit.signals.items():
                    # A multiplexed signal is absent from the frames of the other multiplexer values.
                    if signal in decoded:
                        times.append(stamp)
                        values.append(decoded[signal])
    check(first is not None, f'BLF log {log} has no CAN frame')
    return first, last, samples


def select_sources(chosen, problems):
    """Choose the one message of every input; only a message without rivals that have frames is unambiguous."""
    selected = {}
    for name, entries in chosen.items():
        active = [entry for entry in entries if entry[0].frames]
        if len(active) > 1:
            listed = ', '.join(f'{unit.label()} with {unit.frames} frames' for unit, _ in active)
            problems.add(f'Input {name}: several messages with its CAN signal are in the log: {listed}; name the '
                         'message in the definitions, or give each DBC its channel', name)
        else:
            selected[name] = (active or entries)[0]
    return selected


class Output:
    """One logged output: the CAN signal of an output row."""

    def __init__(self, name, element, function):
        self.name, self.element, self.function = name, element, function


def logged_series(output, samples, first, start, last_tick_us, notes):
    """Return the samples of one logged output within the run, in model units, or None without any."""
    times, values = samples
    relative = [round((stamp - first) * 1_000_000) - start * 1000 for stamp in times]
    series, failed, reason = [], 0, ''
    for index in sorted(range(len(relative)), key=relative.__getitem__):
        if 0 <= relative[index] <= last_tick_us:
            try:
                value = float(model_value(output.element, output.function, values[index]))
                check(math.isfinite(value), f'the value {value} is not finite')
            except ValueError as exc:
                failed, reason = failed + 1, reason or str(exc)
                continue
            series.append((relative[index] / 1000, value))
    if failed:
        notes.append(f'logged output {output.name}: {failed} samples cannot be converted: {reason}')
    if not series:
        notes.append(f'logged output {output.name} has no sample in the log')
        return None
    return series


def held_spans(times_us, end_us, tick_us):
    """The spans in ms in which a value is held because its samples are missing.

    That is the time before the first sample, and a gap of more than three usual sample periods. The usual period
    needs three samples; times_us are sorted and may start before 0.
    """
    if not times_us or times_us[0] >= end_us:
        return [[0, end_us / 1000]]
    spans = [(0, times_us[0])] if times_us[0] > 0 else []
    if len(times_us) >= 3:
        gaps = [later - earlier for earlier, later in zip(times_us, times_us[1:])]
        usual = sorted(gaps)[len(gaps) // 2]
        limit = max(3 * usual, usual + tick_us)
        spans += [(max(earlier + usual, 0), min(later, end_us))
                  for earlier, later in zip(times_us, [*times_us[1:], end_us]) if later - earlier > limit]
    return [[start / 1000, stop / 1000] for start, stop in spans if stop > start]


def read_spec(scenario, spec):
    keys(spec, ('log', 'dbc', 'signals'), ('start_ms', 'duration_ms', 'warmup_ms'))
    check(isinstance(spec['log'], str) and isinstance(spec['signals'], str), 'log and signals must be file names')
    log = (scenario.parent / spec['log']).resolve()
    check(log.suffix.lower() == '.blf' and log.is_file(), f'Invalid BLF log {log}')
    definitions = (scenario.parent / spec['signals']).resolve()
    times = {name: number(spec.get(name, 0), LAST_TICK_MS) for name in ('start_ms', 'warmup_ms')}
    duration = None
    if 'duration_ms' in spec:
        duration = number(spec['duration_ms'], LAST_TICK_MS)
        check(duration, 'duration_ms must be positive')
    return log, definitions, times['start_ms'], duration, times['warmup_ms']


def no_sample_reason(unit):
    """Why an input has no sample within the run."""
    if unit.frames and unit.bad == unit.frames:
        return f'none of its {unit.frames} frames has the length of the DBC or can be decoded'
    if unit.frames:
        return 'none of its frames within the run holds the signal'
    if unit.elsewhere:
        return f'its message is only on channel {", ".join(map(str, sorted(unit.elsewhere, key=str)))} of the log'
    return 'its message is not in the log'


def describe_inputs(definitions, signals, chosen, selected, problems, remarks, notable):
    """How the log sets every input, for --check-log: one entry per input of the composition or the definitions."""
    elements = {f'{interface.name}_{element.name}': element for interface in definitions.interfaces
                if interface.side != 'output' for element in interface.elements}
    found = {}
    for message, name in problems.found.items():
        if name:
            found.setdefault(name, []).append(message.partition(': ')[2])
    result = []
    # A service without a server has its own answer, so its outputs are listed only if the definitions name them.
    # An ambiguous name is that of an input as well.
    unset = [name for name, signal in signals.items()
             if not signal['writer'] and ('column' not in signal or signal.get('ambiguous'))]
    for name in dict.fromkeys([*elements, *found, *unset]):
        element, unit, source = elements.get(name), None, ''
        if element is not None and element.constant is not None:
            source = f'constant {element.constant:.9g}'
        elif name in selected or chosen.get(name):
            unit, signal = selected.get(name) or chosen[name][0]
            source = f'{signal} in {unit.label()}'
        elif element is not None and element.can_signal:
            source = f'{element.can_signal} in {element.message}' if element.message else element.can_signal
        texts = list(remarks.get(name, []))
        if name in found:
            state, texts = 'problem', found[name]
        elif notable.get(name) == 'empty':
            state = 'empty'
            texts = [no_sample_reason(unit), *texts]
        elif element is None:
            signal = signals[name]
            initial = None if signal['type'] is None or signal.get('ambiguous') else signal['initial']
            state, texts = 'unset', ['not in the definitions, held at '
                                     + ('its initial value' if initial is None else f'{initial:.9g}')]
        elif element.constant is not None:
            # The source says which constant it is.
            state, texts = 'constant', [text.partition(', ')[2] for text in texts]
        else:
            if len(unit.channels) > 1:
                texts.append(f'its message is on channels {", ".join(map(str, sorted(unit.channels, key=str)))}; the '
                             'samples of all of them are used')
            if unit.bad:
                texts.append(f'{unit.bad} of {unit.frames} frames skipped (wrong length or not decodable)')
            state = 'remark' if unit.bad or len(unit.channels) > 1 or name in notable else 'ok'
        result.append({'name': name, 'state': state, 'source': source, 'frames': unit.frames if unit else None,
                       'text': '; '.join(texts)})
    return result


def check_log(scenario, fields, model, tick):
    """Read a log scenario like a run and report how it sets the inputs, without writing a dataset."""
    from sil_scenarios import read_json

    report = {}
    try:
        spec = read_json(scenario)
        check(isinstance(spec, dict) and 'log' in spec, 'This is not a log scenario')
        write_log_dataset(scenario, spec, None, fields, model, tick, {}, report)
    except (ValueError, OSError) as exc:
        # Something without which no input can be told, such as a damaged log.
        report = {'inputs': [], 'problems': str(exc).splitlines()}
    return report


def write_log_dataset(scenario, spec, dataset, fields, model, tick, hashes, report=None):
    """Write the replay dataset of one log scenario and return what the run has to know about it.

    A report, an empty dictionary, is filled instead: no dataset is written, and problems of inputs are no error.
    """
    from sil_scenarios import ScenarioData, hash_file

    check(model is not None, 'A log scenario needs a composition project')
    log, definitions_path, start, duration, warmup = read_spec(scenario, spec)
    require('can', 'A log scenario')
    hashes.update({path: hash_file(path) for path in (log, definitions_path) if path.is_file()})
    definitions, functions = load_definitions(definitions_path)
    signals = dict(model['signals'])
    # The outputs of services without a server; a work directory of an earlier version does not list them.
    for name, stub in model.get('stubs', []):
        signals[name] = {**stub, 'ambiguous': name in signals}
    problems = Problems()
    inputs, outputs = external_inputs(definitions, functions, signals, problems)
    mapped = {signals[name].get('column') for name in inputs}
    for service in dict.fromkeys(name.split('.')[1] for name, field in fields.items()
                                 if field.required and name not in mapped):
        problems.add(f'Service {service} has no response; add it to "responses" or "default" of the project, or its '
                     'outputs to the definitions')
    databases, dbc_paths = dbc_entries(scenario, spec['dbc'], problems, hashes)
    units_of_dbc = {}
    chosen = candidates(inputs, databases, problems, units=units_of_dbc)
    # What cannot be found on the output side is listed with the run and never an error.
    shown, missing = {}, Problems()
    for name, element, function in outputs:
        if element.can_signal:
            shown.setdefault(name, Output(name, element, function))
    chosen_outputs = candidates(shown, databases, missing, 'logged output', units_of_dbc)
    first, last, samples = read_log(log, {**{('input', name): entries for name, entries in chosen.items()},
                                          **{('output', name): entries for name, entries in chosen_outputs.items()}})
    selected = select_sources(chosen, problems)

    end = round((last - first) * 1_000_000) - start * 1000
    check(end >= 0, f'start_ms {start} is after the last frame of {log.name}')
    count = end // (tick * 1000) + 1
    if duration is not None:
        count = min(count, (duration + tick - 1) // tick)
    check(count <= LAST_TICK_MS // tick + 1, 'The log is too long for the replay time')
    last_tick = (count - 1) * tick * 1000

    notes, columns, changes, held = [], {}, {}, {}
    # What the run notes about each input, and the inputs that need a look: without any sample, or with a remark.
    remarks, notable = {}, {}

    def note(name, text):
        notes.append(f'input {name} {text}')
        remarks.setdefault(name, []).append(text)

    end_us, tick_us = count * tick * 1000, tick * 1000
    # Columns follow the order of the composition, so that equal scenarios give equal datasets.
    for name, signal in signals.items():
        item = inputs.get(name)
        if item is None:
            continue
        position = len(columns)
        column = signal.get('column', f'set.{name}')
        try:
            if item.element.constant is not None:
                raw, limited = item.raw(item.element.constant)
                columns[column] = raw
                note(name, f'is the constant {item.element.constant:.9g}, raw {raw:.9g}'
                     + (f', limited to the range of {item.type}' if limited else ''))
                continue
            if name not in selected:
                continue
            times, values = samples[selected[name]]
            relative = [round((stamp - first) * 1_000_000) - start * 1000 for stamp in times]
            order = sorted(range(len(relative)), key=relative.__getitem__)
            spans = held_spans([relative[index] for index in order if relative[index] <= last_tick], end_us, tick_us)
            if spans:
                held[column] = spans
            columns[column] = item.initial
            limited_count, limited_first, first_used = 0, None, None
            for index in order:
                time_us = relative[index]
                if time_us > last_tick:
                    break
                raw, limited = item.raw(values[index])
                if limited:
                    limited_count += 1
                    if limited_first is None:
                        limited_first = time_us
                if first_used is None:
                    first_used = time_us
                # The value of a tick is the last sample at or before its time.
                apply = max(0, -(-time_us // (tick * 1000)))
                changes.setdefault(apply, {})[position] = raw
            if first_used is None:
                note(name, f'has no sample in the log, held at {item.initial:.9g}')
                notable[name] = 'empty'
            elif first_used > 0:
                note(name, f'is held at {item.initial:.9g} until its first sample at {milliseconds(first_used)}')
                if first_used > LATE_SAMPLE_US:
                    notable[name] = 'remark'
            if limited_count:
                notable[name] = 'remark'
                note(name, f'is limited to the range of {item.type} in {limited_count} samples, '
                           f'first at {milliseconds(limited_first)}')
        except ValueError as exc:
            problems.add(f'Input {name}: {exc}', name)
    if report is not None:
        report.update(inputs=describe_inputs(definitions, signals, chosen, selected, problems, remarks, notable),
                      problems=[message for message, name in problems.found.items() if not name],
                      outputs=list(missing.found), ticks=count, tick_ms=tick, warmup_ms=warmup)
        return None
    problems.raise_found()

    units = dict.fromkeys(unit for unit, _ in selected.values())
    for unit in units:
        if unit.bad:
            time_us = round((unit.first_bad - first) * 1_000_000) - start * 1000
            notes.append(f'message {unit.message.name}: {unit.bad} frames skipped (wrong length or not decodable), '
                         f'first at {milliseconds(time_us)}')
        if len(unit.channels) > 1:
            notes.append(f'message {unit.message.name} of {unit.file} is on channels '
                         f'{", ".join(map(str, sorted(unit.channels)))}; the samples of all of them are used')
    notes.extend(f'logged output {name} is not judged' for name, _, _ in outputs)
    notes.extend(missing.found)
    logged = []
    for name, entries in chosen_outputs.items():
        active = [entry for entry in entries if entry[0].frames]
        if len(active) > 1:
            notes.append(f'logged output {name}: several messages with its CAN signal are in the log; not shown')
            continue
        unit, signal = (active or entries)[0]
        series = logged_series(shown[name], samples[unit, signal], first, start, last_tick, notes)
        if series:
            logged.append({'name': name, 'signal': name if name in signals else None,
                           'source': f'{unit.message.name}.{signal}', 'times': [time for time, _ in series],
                           'values': [value for _, value in series]})

    write_rows(dataset, fields, columns, changes, count)
    files = {'log': [log], 'dbc': dbc_paths, 'definitions': [definitions_path]}
    return ScenarioData(list(columns), count, warmup, False, notes, files, hashes, log=True, logged=logged, held=held)


def write_rows(dataset, fields, columns, changes, count):
    """Write the binary dataset of the replay; columns holds the value of each column before its first change."""
    field_ids = {name: index for index, name in enumerate(fields)}
    row_format = struct.Struct('<' + ''.join(fields[name].row_code for name in columns))
    values = list(columns.values())
    with dataset.open('wb') as output:
        output.write(struct.pack('<II', count, len(columns)))
        output.write(struct.pack(f'<{len(columns)}I', *(field_ids[name] for name in columns)))
        row = row_format.pack(*values)
        for index in range(count):
            if index in changes:
                for position, value in changes[index].items():
                    values[position] = value
                row = row_format.pack(*values)
            output.write(row)
