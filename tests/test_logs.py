"""Log scenarios: a BLF, its DBC and a signal definitions file set the external inputs of a composition."""
import csv
import importlib.util
import json
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

from sil_codegen import generate_code, load_manifest
from tests import test_arxml


ROOT = Path(__file__).resolve().parents[1]
HAVE_LOGS = all(importlib.util.find_spec(name) for name in ('can', 'cantools'))
HAVE_FORMATS = all(importlib.util.find_spec(name) for name in ('openpyxl', 'yaml'))
TICK = 10
TICKS = 101
BASE = 1_750_000_000.0

# name: (type, scaling of the manifest as (numerator, denominator), initial raw value)
INPUTS = {
    'Veh_Speed': ('float32', None, 1.5),
    'Veh_Torque': ('sint16', (('0', '1'), '10'), 7),           # physical = raw / 10
    'Veh_Temp': ('uint8', (('-40', '1'), '1'), 9),             # physical = raw - 40
    'Veh_Mode': ('uint8', None, 5),
    'Veh_Odo': ('uint32', None, 3),
    'Veh_Level': ('uint16', None, 4),
    'Veh_Wide': ('uint16', None, 2),
    'Veh_Flag': ('boolean', None, 0),
    'Chassis_Brake': ('uint16', None, 6),
    'Veh_Silent': ('uint16', None, 8),                         # has a CAN signal that never appears
    'Veh_Free': ('uint16', None, 11),                          # not in the definitions
}

VEHICLE_DBC = '''VERSION ""
NS_ :
BS_:
BU_: ECU

BO_ 256 Fast: 8 ECU
 SG_ Speed : 0|32@1- (1,0) [0|0] "" ECU
 SG_ Torque : 32|16@1- (0.5,0) [0|0] "" ECU

BO_ 512 Mid: 8 ECU
 SG_ Temp : 0|8@1+ (1,-50) [0|0] "" ECU
 SG_ Mode : 8|8@1+ (1,0) [0|0] "" ECU
 SG_ Page M : 16|8@1+ (1,0) [0|0] "" ECU
 SG_ Level m0 : 24|16@1+ (1,0) [0|0] "" ECU
 SG_ Other m1 : 24|16@1+ (1,0) [0|0] "" ECU

BO_ 2566848512 Slow: 8 ECU
 SG_ Odo : 0|32@1+ (5,0) [0|0] "" ECU

BO_ 768 Fd: 16 ECU
 SG_ Wide : 96|16@1+ (1,0) [0|0] "" ECU

BO_ 1024 Never: 8 ECU
 SG_ Silent : 0|16@1+ (1,0) [0|0] "" ECU

SIG_VALTYPE_ 256 Speed : 1;
'''
# The same identifier as Fast, on the other channel.
CHASSIS_DBC = '''VERSION ""
NS_ :
BS_:
BU_: ECU

BO_ 256 Brakes: 8 ECU
 SG_ Brake : 0|16@1+ (1,0) [0|0] "" ECU
'''

COLUMNS = ('Side', 'Interface', 'Data Element', 'CAN Signal', 'Message', 'Value Map', 'Formula', 'Constant')
ROWS = [
    ('input', 'Veh', 'Speed', 'Speed', 'Fast', '', '', ''),
    ('input', 'Veh', 'Torque', 'Torque', '', '', '', ''),
    ('input', 'Veh', 'Temp', 'Temp', '', '', '', ''),
    ('input', 'Veh', 'Mode', 'Mode', '', '0=3, 1=9', '', ''),
    ('input', 'Veh', 'Odo', 'Odo', '', '', '/5', ''),
    ('input', 'Veh', 'Level', 'Level', '', '', 'x*2+1', ''),
    ('input', 'Veh', 'Wide', 'Wide', '', '', '', ''),
    ('input', 'Veh', 'Flag', '', '', '', '', '1'),
    ('input', 'Chassis', 'Brake', 'Brake', '', '', '', ''),
    ('input', 'Veh', 'Silent', 'Silent', '', '', '', ''),
    ('output', 'Veh', 'Command', 'Torque', '', '', '', ''),
]


def project_files(folder, *, inputs=INPUTS, service=True):
    """Write a composition whose only component reads every input; it is never compiled here."""
    sr = {}
    signals = {}
    for name, (type_name, scaling, initial) in inputs.items():
        port, element = name.split('_')
        sr[f'{port}.{element}'] = {'direction': 'read', 'api': f'Rte_Read_{port}_{element}', 'type': type_name}
        signals[name] = {'readers': [f'swc.{port}.{element}'], 'initial': initial}
        if scaling:
            signals[name]['scaling'] = (scaling if scaling == 'unsupported'
                                        else {'numerator': list(scaling[0]), 'denominator': scaling[1]})
    sr['Out.Value'] = {'direction': 'write', 'api': 'Rte_Write_Out_Value'}
    signals['Out_Value'] = {'writer': 'swc.Out.Value', 'readers': []}
    component = {'sources': ['swc.c'], 'sr': sr}
    manifest = {'components': {'swc': component}, 'signals': signals, 'services': {},
                'schedule': [{'instance': 'swc', 'runnable': 'Step', 'event': 'periodic', 'period_ms': TICK, 'order': 0}]}
    if service:
        component['cs'] = {'Nv.Read': {'api': 'Rte_Call_Nv_Read', 'arguments': [['value', 'out']]}}
        manifest['services']['nv'] = {'clients': ['swc.Nv.Read'], 'default': {'status': 0, 'out': {'value': 1}}}
    (folder / 'swc.c').write_text('#include "Rte.h"\nvoid Step(void) {}\n', encoding='utf-8')
    path = folder / 'project.json'
    path.write_text(json.dumps(manifest), encoding='utf-8')
    return path


def write_csv(path, rows, columns=COLUMNS):
    with path.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(columns)
        writer.writerows(rows)


def jittered(cycle_us, offset_us, seed):
    """Send times of one message over one second, each a little early or late."""
    noise = random.Random(seed)
    return [max(0, offset_us + k * cycle_us + noise.randrange(-900, 900)) for k in range(1_000_000 // cycle_us + 1)]


def traffic():
    """Return the frames as (time in us, channel, identifier, payload) and the samples of every input."""
    frames, samples = [], {name: [] for name in INPUTS}

    def send(time_us, identifier, payload, channel=1, **options):
        frames.append((time_us, channel, identifier, bytes(payload), options))

    # The first frame defines time 0, so the fast message starts exactly there.
    for k, time_us in enumerate([0, *jittered(10_000, 10_000, 1)[:-1]]):
        speed, torque = 0.25 * k, (k % 41 - 20) * 0.5
        send(time_us, 0x100, struct.pack('<fh2x', speed, int(torque * 2)))
        samples['Veh_Speed'].append((time_us, speed))
        samples['Veh_Torque'].append((time_us, int(torque * 10)))
        # The same identifier on channel 2 is another message.
        send(time_us + 300, 0x100, struct.pack('<H6x', 1000 + k), channel=2)
        samples['Chassis_Brake'].append((time_us + 300, 1000 + k))
    for k, time_us in enumerate(jittered(20_000, 35_000, 2)):
        temp_raw, mode, page = 60 + k % 7, k % 3, k % 2
        level = 100 + k
        send(time_us, 0x200, bytes([temp_raw, mode, page]) + struct.pack('<H3x', level))
        samples['Veh_Temp'].append((time_us, temp_raw - 50 + 40))
        samples['Veh_Mode'].append((time_us, {0: 3, 1: 9}.get(mode, mode)))
        if page == 0:
            samples['Veh_Level'].append((time_us, level * 2 + 1))
    for k, time_us in enumerate(jittered(100_000, 70_000, 3)):
        odo = 1000 + 7 * k
        send(time_us, 0x18FF0000, struct.pack('<I4x', odo), is_extended_id=True)
        samples['Veh_Odo'].append((time_us, odo))
    for k, time_us in enumerate(jittered(100_000, 120_000, 4)):
        send(time_us, 0x300, bytes(12) + struct.pack('<H2x', 500 + k), is_fd=True)
        samples['Veh_Wide'].append((time_us, 500 + k))
    # Error and remote frames are ignored, even with the identifier of a needed message.
    send(500_000, 0x100, bytes(8), is_error_frame=True)
    send(500_000, 0x200, b'', is_remote_frame=True, dlc=8)
    return frames, samples


def write_blf(path, frames):
    """Write the frames in the given order, which need not be the order of their time stamps."""
    import can

    with can.BLFWriter(str(path)) as writer:
        for time_us, channel, identifier, payload, options in frames:
            values = {'is_extended_id': False, 'channel': channel - 1, **options}
            writer.on_message_received(can.Message(timestamp=BASE + time_us / 1e6, arbitration_id=identifier,
                                                   data=payload, **values))


def held(samples, initial, ticks, start_us=0):
    """Reference sample-and-hold: the last sample at or before each tick, else the initial value."""
    ordered = sorted(samples, key=lambda sample: sample[0])
    result, position, value = [], 0, initial
    for tick in range(ticks):
        while position < len(ordered) and ordered[position][0] - start_us <= tick * TICK * 1000:
            value = ordered[position][1]
            position += 1
        result.append(value)
    return result


def read_dataset(path, fields):
    """Decode the binary dataset into {input name: values per tick}."""
    names = list(fields)
    data = path.read_bytes()
    count, width = struct.unpack_from('<II', data)
    columns = [names[index] for index in struct.unpack_from(f'<{width}I', data, 8)]
    row = struct.Struct('<' + ''.join(fields[name].row_code for name in columns))
    offset = 8 + 4 * width
    assert len(data) == offset + count * row.size
    rows = list(row.iter_unpack(data[offset:]))
    return {name.removeprefix('set.'): [values[index] for values in rows] for index, name in enumerate(columns)}


@unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools packages are unavailable')
class TestLogScenarios(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = project_files(self.root)
        (self.root / 'vehicle.dbc').write_text(VEHICLE_DBC, encoding='ascii')
        (self.root / 'chassis.dbc').write_text(CHASSIS_DBC, encoding='ascii')
        write_csv(self.root / 'signals.csv', ROWS)
        self.frames, self.samples = traffic()
        write_blf(self.root / 'drive.blf', self.frames)

    def scenario(self, name='drive', **changes):
        spec = {'log': 'drive.blf', 'signals': 'signals.csv',
                'dbc': [{'file': 'vehicle.dbc', 'channel': 1}, {'file': 'chassis.dbc', 'channel': 2}], **changes}
        path = self.root / f'{name}.json'
        path.write_text(json.dumps(spec), encoding='utf-8')
        return path

    def encode(self, scenario, folder='out'):
        from sil_scenarios import prepare_replay

        build = self.root / 'generated'
        project, tick, _, _ = generate_code(self.path, build)
        data, = prepare_replay([scenario], self.root / folder, project.fields, tick, model=project.model,
                               require_expected=False)
        return data, self.root / folder / 'scenario-1.bin', project.fields

    def decode(self, scenario):
        data, dataset, fields = self.encode(scenario)
        return data, read_dataset(dataset, fields)

    def test_values_follow_the_log(self):
        data, values = self.decode(self.scenario())
        last = max(frame[0] for frame in self.frames)
        ticks = last // (TICK * 1000) + 1
        self.assertEqual((data.ticks, data.expected, data.warmup), (ticks, False, 0))
        expected = {name: held(self.samples[name], INPUTS[name][2], ticks)
                    for name in INPUTS if self.samples[name]}
        expected['Veh_Flag'] = [1] * ticks
        expected['Veh_Silent'] = [8] * ticks
        self.assertEqual(sorted(values), sorted(expected))
        for name, column in expected.items():
            with self.subTest(name=name):
                self.assertEqual(values[name], column)
        # Before its first sample an input keeps its initial value.
        self.assertEqual(values['Veh_Wide'][:11], [2] * 11)
        self.assertEqual(values['Veh_Wide'][13], 500)
        for line in ('input Veh_Flag is the constant 1, raw 1', 'input Veh_Silent has no sample in the log, held at 8',
                     'logged output Veh_Command is not judged'):
            self.assertIn(line, data.notes)
        self.assertRegex('\n'.join(data.notes), r'input Veh_Wide is held at 2 until its first sample at 1[12]\d\.')
        self.assertFalse([line for line in data.notes if 'skipped' in line or 'limited' in line])

    def test_start_duration_and_warmup(self):
        data, values = self.decode(self.scenario(start_ms=250, duration_ms=300, warmup_ms=40))
        self.assertEqual((data.ticks, data.warmup), (30, 40))
        start = 250_000
        for name in ('Veh_Speed', 'Veh_Temp', 'Veh_Odo', 'Veh_Wide'):
            with self.subTest(name=name):
                self.assertEqual(values[name], held(self.samples[name], INPUTS[name][2], 30, start))
        # Frames before the start count: the slow signal is already known at tick 0.
        self.assertEqual(values['Veh_Odo'][0], 1007)
        self.assertNotIn('Veh_Odo is held', '\n'.join(data.notes))
        with self.assertRaisesRegex(ValueError, 'start_ms 5000 is after the last frame'):
            self.decode(self.scenario(start_ms=5000))

    def test_time_order_and_channels(self):
        _, ordered = self.decode(self.scenario())
        shuffled = self.frames[:]
        random.Random(7).shuffle(shuffled)
        # The first written frame defines only the start time of the file, not time 0 of the run.
        write_blf(self.root / 'drive.blf', [min(shuffled, key=lambda frame: frame[0]), *shuffled])
        _, unordered = self.decode(self.scenario())
        self.assertEqual(ordered, unordered)
        # A DBC without a channel applies to all channels, and the run says where the samples came from.
        write_blf(self.root / 'drive.blf', self.frames)
        data, values = self.decode(self.scenario(dbc=['vehicle.dbc', {'file': 'chassis.dbc', 'channel': 2}]))
        self.assertIn('message Fast of vehicle.dbc is on channels 1, 2; the samples of all of them are used',
                      data.notes)
        self.assertEqual(values['Chassis_Brake'], ordered['Chassis_Brake'])
        self.assertNotEqual(values['Veh_Torque'], ordered['Veh_Torque'])

    def test_limited_values_are_counted(self):
        rows = [row for row in ROWS if row[2] not in ('Temp', 'Odo')]
        rows += [('input', 'Veh', 'Temp', 'Temp', '', '', '*10', ''),
                 ('input', 'Veh', 'Odo', '', '', '', '', '-2')]
        write_csv(self.root / 'signals.csv', rows)
        data, values = self.decode(self.scenario())
        self.assertEqual(set(values['Veh_Temp'][5:]), {140, 150, 160, 170, 180, 190, 200})
        self.assertEqual(values['Veh_Odo'], [0] * data.ticks)
        self.assertIn('input Veh_Odo is the constant -2, raw 0, limited to the range of uint32', data.notes)
        self.assertFalse([line for line in data.notes if 'Veh_Temp is limited' in line])
        rows[-2] = ('input', 'Veh', 'Temp', 'Temp', '', '', '*100', '')
        write_csv(self.root / 'signals.csv', rows)
        data, values = self.decode(self.scenario())
        self.assertEqual(set(values['Veh_Temp'][5:]), {255})
        count = len([sample for sample in self.samples['Veh_Temp'] if sample[0] <= (data.ticks - 1) * TICK * 1000])
        self.assertRegex('\n'.join(data.notes),
                         rf'input Veh_Temp is limited to the range of uint8 in {count} samples, first at 3\d')

    def test_rounding_of_halves_and_non_finite_values(self):
        rows = [row for row in ROWS if row[2] != 'Torque']
        write_csv(self.root / 'signals.csv', [*rows, ('input', 'Veh', 'Torque', 'Torque', '', '', '/10', '')])
        _, values = self.decode(self.scenario())
        # physical = raw / 10, so CAN values of +-0.5, divided by 10, are exact halves of a raw step.
        expected = held([(time_us, round_half_away(raw / 10)) for time_us, raw in self.samples['Veh_Torque']], 7,
                        len(values['Veh_Torque']))
        self.assertEqual(values['Veh_Torque'], expected)
        self.assertIn(-1, expected)
        self.assertIn(1, expected)
        write_csv(self.root / 'signals.csv', [*rows, ('input', 'Veh', 'Torque', 'Torque', '', '', '1/(x-x)', '')])
        with self.assertRaisesRegex(ValueError, r"Input Veh_Torque: Formula '1/\(x-x\)' fails"):
            self.decode(self.scenario())

    def test_undecodable_frames_are_skipped_and_listed(self):
        frames = self.frames + [(200_000, 1, 0x200, bytes(4), {'is_extended_id': False}),
                                (400_000, 1, 0x200, bytes(4), {'is_extended_id': False}),
                                (300_000, 1, 0x100, bytes(12), {'is_fd': True}),
                                # An unknown multiplexer value cannot be decoded either.
                                (600_000, 1, 0x200, bytes([60, 0, 5, 0, 0, 0, 0, 0]), {})]
        write_blf(self.root / 'drive.blf', frames)
        data, values = self.decode(self.scenario())
        self.assertIn('message Mid: 3 frames skipped (wrong length or not decodable), first at 200 ms', data.notes)
        self.assertIn('message Fast: 1 frames skipped (wrong length or not decodable), first at 300 ms', data.notes)
        self.assertEqual(values['Veh_Temp'], held(self.samples['Veh_Temp'], 9, data.ticks))

    def test_command_line_replay(self):
        (self.root / 'swc.c').write_text(
            '#include "Rte.h"\nvoid Step(void)\n{\n    sint16 torque = 0;\n    (void)Rte_Read_Veh_Torque(&torque);\n'
            '    (void)Rte_Write_Out_Value((uint16)torque);\n}\n', encoding='utf-8')
        scenario, work, base = self.scenario(warmup_ms=40), self.root / 'work', self.root / 'base'

        def run(*args, code):
            result = subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), '--work-dir', str(work),
                                     *map(str, args)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    errors='replace')
            self.assertEqual(result.returncode, code, result.stdout)
            return result.stdout

        run('--stage', 'generate', code=0)
        run('--stage', 'build', code=0)
        replay = ('--stage', 'replay', '--scenario', scenario)
        output = run(*replay, '--save-baseline', base, code=3)
        for line in ('NOT CHECKED', '  logged output Veh_Command is not judged',
                     '  warm-up: ticks before 40 ms are not judged'):
            self.assertIn(line, output.splitlines())
        self.assertIn('UNCHANGED: identical to the baseline drive.silbase', run(*replay, '--baseline', base, code=0))
        self.assertIn('--warmup-ms applies to CSV scenarios', run(*replay, '--warmup-ms', '10', code=1))

    def check(self, scenario):
        from sil_logs import check_log

        project, tick, _, _ = generate_code(self.path, self.root / 'checked')
        report = check_log(scenario, project.fields, project.model, tick)
        return report, {entry['name']: entry for entry in report['inputs']}

    def test_a_check_tells_how_every_input_is_set(self):
        report, inputs = self.check(self.scenario())
        self.assertEqual((report['problems'], report['tick_ms']), ([], TICK))
        self.assertEqual(set(inputs), set(INPUTS))
        self.assertEqual((inputs['Veh_Speed']['state'], inputs['Veh_Speed']['source']),
                         ('ok', 'Speed in Fast (0x100) of vehicle.dbc on channel 1'))
        self.assertGreater(inputs['Veh_Speed']['frames'], 90)
        self.assertEqual((inputs['Veh_Silent']['state'], inputs['Veh_Silent']['frames']), ('empty', 0))
        self.assertIn('its message is not in the log', inputs['Veh_Silent']['text'])
        self.assertEqual((inputs['Veh_Free']['state'], inputs['Veh_Free']['text']),
                         ('unset', 'not in the definitions, held at 11'))
        # Every cyclic message starts a little later than the log; only a long wait needs a look.
        self.assertEqual(inputs['Veh_Temp']['state'], 'ok')
        self.assertIn('until its first sample', inputs['Veh_Temp']['text'])
        with patch('sil_logs.LATE_SAMPLE_US', 1000):
            self.assertEqual(self.check(self.scenario())[1]['Veh_Temp']['state'], 'remark')

    def test_a_check_finds_the_channel_of_a_message(self):
        _, inputs = self.check(self.scenario(dbc=[{'file': 'vehicle.dbc', 'channel': 3},
                                                  {'file': 'chassis.dbc', 'channel': 2}]))
        self.assertEqual((inputs['Veh_Speed']['state'], inputs['Chassis_Brake']['state']), ('empty', 'ok'))
        self.assertIn('its message is only on channel 1, 2 of the log', inputs['Veh_Speed']['text'])

    def test_a_check_names_samples_of_several_channels(self):
        _, inputs = self.check(self.scenario(dbc=['vehicle.dbc', {'file': 'chassis.dbc', 'channel': 2}]))
        self.assertEqual(inputs['Veh_Speed']['state'], 'remark')
        self.assertIn('its message is on channels 1, 2', inputs['Veh_Speed']['text'])

    def test_a_check_lists_an_input_that_shares_its_name(self):
        from sil_logs import describe_inputs

        signals = {'A_B': {'writer': False, 'type': 'uint8', 'initial': 3, 'column': 'out.A.B', 'ambiguous': True},
                   'S_x': {'writer': False, 'type': 'uint8', 'initial': 0, 'column': 'out.S.x', 'ambiguous': False}}
        definitions = types.SimpleNamespace(interfaces=[])
        entry, = describe_inputs(definitions, signals, {}, {}, types.SimpleNamespace(found={}), {}, {})
        # The initial value there is that of the service, so it is not named.
        self.assertEqual((entry['name'], entry['state'], entry['text']),
                         ('A_B', 'unset', 'not in the definitions, held at its initial value'))

    def test_a_check_goes_on_after_problems_and_names_fatal_ones(self):
        report, inputs = self.check(self.scenario(dbc=[{'file': 'chassis.dbc', 'channel': 2},
                                                       'missing.dbc']))
        self.assertEqual([text.partition(':')[0] for text in report['problems']], ['Cannot read DBC missing.dbc'])
        self.assertEqual(inputs['Veh_Speed']['state'], 'problem')
        self.assertIn('no DBC has', inputs['Veh_Speed']['text'])
        self.assertEqual(inputs['Chassis_Brake']['state'], 'ok')
        (self.root / 'drive.blf').write_bytes(b'no log')
        report, inputs = self.check(self.scenario())
        self.assertEqual(inputs, {})
        self.assertIn('Invalid BLF log', report['problems'][0])

    def test_a_check_and_a_run_agree(self):
        """What a check calls a problem stops a run, and the other way round."""
        for name, dbc in (('good', ['vehicle.dbc', 'chassis.dbc']), ('bad', ['chassis.dbc'])):
            with self.subTest(name):
                changes = {} if name == 'good' else {'dbc': dbc}
                scenario = self.scenario(**changes)
                report, inputs = self.check(scenario)
                bad = bool(report['problems']) or any(entry['state'] == 'problem' for entry in inputs.values())
                self.assertEqual(bad, name == 'bad')
                if bad:
                    with self.assertRaises(ValueError):
                        self.encode(scenario)
                else:
                    self.encode(scenario)

    def test_check_log_of_the_command_line(self):
        from tests.test_result import run

        target = self.root / 'report.json'
        result = run(self.path, '--scenario', self.scenario(), '--check-log', target)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('empty    Veh_Silent', result.stdout)
        self.assertEqual({entry['name'] for entry in json.loads(target.read_text(encoding='utf-8'))['inputs']},
                         set(INPUTS))
        # Neither a report nor, by mistake, the log itself is written over.
        for existing in (target, self.root / 'drive.blf'):
            before = existing.read_bytes()
            result = run(self.path, '--scenario', self.scenario(), '--check-log', existing)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('never replaced', result.stdout + (result.stderr or ''))
            self.assertEqual(existing.read_bytes(), before)
        target = self.root / 'second.json'
        result = run(self.path, '--scenario', self.scenario(dbc=['chassis.dbc']), '--check-log', target)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn('This scenario cannot run', result.stdout)
        self.assertEqual(run(self.path, '--check-log', target).returncode, 2)
        self.assertEqual(run(self.path, '--scenario', self.scenario(), '--check-log', target, '--quiet').returncode, 2)

    def converted(self, scenario):
        """The test case of a log scenario, after both were encoded and compared from the outside as well."""
        from sil_logtest import write_log_test

        _, dataset, fields = self.encode(scenario, 'log')
        project, tick, _, _ = generate_code(self.path, self.root / 'generated')
        target = self.root / f'{scenario.stem}-test.json'
        lines = write_log_test(scenario, target, project.fields, project.model, tick)
        _, copy, _ = self.encode(target, 'test')
        self.assertEqual(copy.read_bytes(), dataset.read_bytes())
        return json.loads(target.read_text(encoding='utf-8')), lines

    def test_a_test_case_gives_the_inputs_of_the_log(self):
        case, lines = self.converted(self.scenario())
        steps = {step['time_ms']: step['set'] for step in case['steps']}
        self.assertEqual(case['duration_ms'], (max(frame[0] for frame in self.frames) // (TICK * 1000) + 1) * TICK)
        self.assertFalse([step for step in case['steps'] if 'expect' in step])
        # Physical values, and a signal only where it changes.
        self.assertEqual((steps[0]['Veh_Temp'], steps[0]['Veh_Torque'], steps[0]['Veh_Flag']), (-31, -10, True))
        self.assertEqual([time for time in steps if 'Veh_Silent' in steps[time]], [0])
        last = {}
        for time in sorted(steps):
            for name, value in steps[time].items():
                self.assertNotEqual(last.get(name), value, (time, name))
                last[name] = value
        self.assertIn('  input Veh_Silent has no sample in the log, held at 8', lines)
        self.assertIn('only repeat the one before', lines[0])

    def test_a_test_case_of_a_part_with_a_warm_up(self):
        case, lines = self.converted(self.scenario('part', start_ms=200, duration_ms=300, warmup_ms=95))
        self.assertEqual(case['duration_ms'], 300)
        # A test case has no warm-up, so the step says where it ends.
        marked, = [step for step in case['steps'] if 'comment' in step]
        self.assertEqual(marked['time_ms'], 100)
        self.assertIn('expect nothing before', marked['comment'])
        self.assertTrue([line for line in lines if 'before 95 ms' in line])
        case, _ = self.converted(self.scenario('long', duration_ms=100, warmup_ms=5000))
        self.assertFalse([step for step in case['steps'] if 'comment' in step])

    def test_the_sign_of_zero_and_the_last_bit_of_a_float_stay(self):
        write_blf(self.root / 'zero.blf', [(10_000 * index, 1, 0x100, struct.pack('<f4x', value), {}) for index, value in
                                           enumerate((0.0, 0.0, 0.1, 1 / 3, 1e-40, 0.0, 3.4e38, 16777217.0))])
        write_csv(self.root / 'negative.csv', [('input', 'Veh', 'Speed', 'Speed', 'Fast', '', 'x*(-1)', '')])
        case, _ = self.converted(self.scenario('zero', log='zero.blf', signals='negative.csv'))
        self.assertEqual([str(step['set']['Veh_Speed']) for step in case['steps'][:3]], ['-0.0', '-0.1', '-0.333333343'])
        self.assertEqual(len(case['steps']), 7)

    def test_log_to_test_of_the_command_line(self):
        from tests.test_result import run

        target, scenario = self.root / 'made.json', self.scenario()
        result = run(self.path, '--log-to-test', scenario, '--output', target)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('Its inputs equal those of the log scenario in every tick', result.stdout)
        before = target.read_bytes()
        result = run(self.path, '--log-to-test', scenario, '--output', target)
        self.assertIn('exists already', result.stdout + (result.stderr or ''))
        self.assertEqual((result.returncode, target.read_bytes()), (1, before))
        # The problems of a log scenario are those of a run, and nothing is written.
        other = self.root / 'other.json'
        for source, part in ((self.scenario('wrong', dbc=['chassis.dbc']), 'no DBC has a message Fast'),
                             (target, 'not a log scenario')):
            result = run(self.path, '--log-to-test', source, '--output', other)
            self.assertEqual(result.returncode, 1)
            self.assertIn(part, result.stdout + (result.stderr or ''))
            self.assertFalse(other.exists())
        self.assertEqual(run(self.path, '--log-to-test', scenario).returncode, 2)
        self.assertEqual(run(self.path, '--log-to-test', scenario, '--output', other, '--quiet').returncode, 2)

    def test_every_note_of_a_log_has_a_group(self):
        from sil_scenarios import assumption_lines, group_assumptions

        data, _, _ = self.encode(self.scenario())
        project = generate_code(self.path, self.root / 'grouped')[0]
        groups = {group: lines for group, _, lines in
                  group_assumptions(assumption_lines(project.assumptions, data.columns) + data.notes)}
        self.assertNotIn('other', groups)
        self.assertTrue(any('Veh_Silent' in line for line in groups['no data']))
        self.assertTrue(any('Veh_Free' in line for line in groups['no data']))
        self.assertTrue(any('Veh_Temp' in line for line in groups['late']))

    def test_legacy_projects_have_no_log_scenarios(self):
        project, tick, _, _ = generate_code(ROOT / 'examples/demo/project.json', self.root / 'legacy')
        from sil_scenarios import prepare_replay

        with self.assertRaisesRegex(ValueError, 'A log scenario needs a composition project'):
            prepare_replay([self.scenario()], self.root / 'data', project.fields, tick, model=project.model,
                           require_expected=False)

    def test_an_automatic_response_does_not_block_a_log(self):
        project_files(self.root)
        manifest = json.loads(self.path.read_text())
        manifest['services']['nv']['default'] = 'automatic'
        self.path.write_text(json.dumps(manifest))
        project, tick, _, _ = generate_code(self.path, self.root / 'automatic')
        from sil_scenarios import assumption_lines, prepare_replay

        data, = prepare_replay([self.scenario()], self.root / 'data', project.fields, tick, model=project.model,
                               require_expected=False)
        lines = assumption_lines(project.assumptions, data.columns)
        self.assertEqual(len([line for line in lines if line.startswith('operation nv has no provider')]), 1, lines)

    def test_problems_are_reported_together(self):
        inputs = {**INPUTS, 'Veh_Bad': ('uint16', 'unsupported', 0), 'Veh_Missing': ('uint16', None, 0),
                  'Veh_Blank': ('uint16', None, 0), 'Veh_Twice': ('uint16', None, 0)}
        project_files(self.root, inputs=inputs)
        manifest = json.loads(self.path.read_text())
        del manifest['services']['nv']['default']
        self.path.write_text(json.dumps(manifest))
        (self.root / 'other.dbc').write_text(CHASSIS_DBC.replace('Brakes', 'Twin').replace('Brake :', 'Speed :'))
        write_csv(self.root / 'signals.csv', [
            ('input', 'Veh', 'Spede', 'Speed', '', '', '', ''),
            ('input', 'Out', 'Value', 'Speed', 'Fast', '', '', ''),
            ('input', 'Veh', 'Blank', '', '', '', '', ''),
            ('input', 'Veh', 'Bad', 'Speed', 'Fast', '', '', ''),
            ('input', 'Veh', 'Missing', 'NoSuchSignal', '', '', '', ''),
            ('input', 'Veh', 'Twice', 'Speed', 'NoSuchMessage', '', '', ''),
            ('input', 'Veh', 'Torque', 'Speed', 'Mid', '', '', ''),
            ('input', 'Veh', 'Speed', 'Speed', '', '', '', ''),
        ])
        with self.assertRaises(ValueError) as raised:
            self.decode(self.scenario(dbc=['vehicle.dbc', 'other.dbc']))
        message = str(raised.exception)
        for expected in (
                '9 problems found in the log scenario',
                'Service nv has no response',
                'Input Veh.Spede: the composition has no external input Veh_Spede; similar inputs: Veh_Speed',
                'Input Out.Value: Out_Value has a writer in the composition',
                'Input Veh.Blank: needs a CAN signal or a constant',
                'Input Veh.Bad: the CompuMethod of Veh_Bad is not supported',
                'Input Veh_Missing: no DBC has a signal NoSuchSignal',
                'Input Veh_Twice: no DBC has a message NoSuchMessage',
                'Input Veh_Torque: message Mid has no signal Speed',
                'Input Veh_Speed: several messages with its CAN signal are in the log: Fast (0x100) of vehicle.dbc',
                'Twin (0x100) of other.dbc'):
            self.assertIn(expected, message)
        # An unused message with the same signal is no ambiguity.
        (self.root / 'other.dbc').write_text(CHASSIS_DBC.replace('256', '1234').replace('Brake :', 'Speed :'))
        project_files(self.root)
        write_csv(self.root / 'signals.csv', [('input', 'Veh', 'Speed', 'Speed', '', '', '', '')])
        _, values = self.decode(self.scenario(dbc=[{'file': 'vehicle.dbc', 'channel': 1}, 'other.dbc']))
        self.assertEqual(values['Veh_Speed'], held(self.samples['Veh_Speed'], 1.5, len(values['Veh_Speed'])))

    def test_aggregate_inputs_cannot_be_set(self):
        manifest = json.loads(self.path.read_text())
        manifest['types'] = {'Pair': {'kind': 'array', 'element': 'uint16', 'length': 2}}
        manifest['components']['swc']['sr']['Veh.Speed']['type'] = 'Pair'
        del manifest['signals']['Veh_Speed']['initial']
        self.path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'Veh_Speed has an aggregate type, which a log cannot set'):
            self.decode(self.scenario())
        manifest['signals']['Veh_Speed']['scaling'] = {'numerator': ['0', '1'], 'denominator': '1'}
        self.path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, 'Scaling of aggregate signal Veh_Speed'):
            self.decode(self.scenario())

    def test_damaged_and_missing_logs(self):
        (self.root / 'drive.blf').write_bytes(b'not a log')
        with self.assertRaisesRegex(ValueError, 'Invalid BLF log'):
            self.decode(self.scenario())
        with self.assertRaisesRegex(ValueError, 'Invalid BLF log'):
            self.decode(self.scenario(log='none.blf'))
        write_blf(self.root / 'drive.blf', [])
        with self.assertRaisesRegex(ValueError, 'no CAN frame'):
            self.decode(self.scenario())
        (self.root / 'vehicle.dbc').write_text('BO_ broken')
        write_blf(self.root / 'drive.blf', self.frames)
        with self.assertRaisesRegex(ValueError, 'Cannot read DBC vehicle.dbc'):
            self.decode(self.scenario())

    @unittest.skipUnless(HAVE_FORMATS, 'Optional openpyxl and PyYAML packages are unavailable')
    def test_definition_formats_give_the_same_dataset(self):
        import openpyxl
        import yaml

        _, dataset, _ = self.encode(self.scenario(), 'csv')
        interfaces = {}
        keys = ('element', 'can_signal', 'message', 'value_map', 'formula', 'constant')
        for side, interface, *cells in ROWS:
            entry = interfaces.setdefault((side, interface), {'name': interface, 'side': side, 'elements': []})
            entry['elements'].append({key: cell for key, cell in zip(keys, cells) if cell})
        (self.root / 'signals.yaml').write_text(yaml.safe_dump({'version': 3, 'interfaces': list(interfaces.values())}))
        book = openpyxl.Workbook()
        book.remove(book.active)
        for title, side in (('Inputs', 'input'), ('Outputs', 'output')):
            sheet = book.create_sheet(title)
            sheet.append(list(COLUMNS[1:]))
            for row in ROWS:
                if row[0] == side:
                    sheet.append([cell or None for cell in row[1:]])
        book.save(self.root / 'signals.xlsx')
        for suffix in ('yaml', 'xlsx'):
            with self.subTest(suffix=suffix):
                _, other, _ = self.encode(self.scenario(suffix, signals=f'signals.{suffix}'), suffix)
                self.assertEqual(other.read_bytes(), dataset.read_bytes())

    def test_missing_packages(self):
        (self.root / 'signals.yaml').write_text('interfaces: []\n')
        (self.root / 'signals.xlsx').write_bytes(b'')
        cases = (('can', 'python-can', {}), ('cantools', 'cantools', {}),
                 ('yaml', 'PyYAML', {'signals': 'signals.yaml'}), ('openpyxl', 'openpyxl', {'signals': 'signals.xlsx'}))
        for module, package, options in cases:
            scenario = self.scenario(module, **options)
            with self.subTest(module=module), patch.dict(sys.modules, {module: None}):
                with self.assertRaisesRegex(ValueError, f'needs the optional package {package}; install it with: '
                                                        f'pip install {package}'):
                    self.decode(scenario)

    def test_installed_can_toolbox_is_left_alone(self):
        installed = types.ModuleType('can_toolbox')
        with patch.dict(sys.modules, {'can_toolbox': installed}):
            self.encode(self.scenario())
            self.assertIs(sys.modules['can_toolbox'], installed)
            self.assertEqual([name for name in sys.modules if name.startswith('can_toolbox.')], [])

    def test_command_line_loads_nothing_of_logs(self):
        code = ('import sys, sil; print(sorted(name for name in sys.modules '
                'if name.startswith("can") or name in ("sil_logs", "sil_baseline")))')
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True)
        self.assertEqual(result.stdout.strip(), '[]')


def round_half_away(value):
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


class TestVendoredCheck(unittest.TestCase):
    def test_exit_codes(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'src/can_toolbox/blf_mat'
            target.mkdir(parents=True)

            def run():
                return subprocess.run([sys.executable, str(ROOT / 'scripts/check_vendored.py'), folder],
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True).returncode

            self.assertEqual(run(), 2)
            for source in (ROOT / 'vendor/can_toolbox/blf_mat').glob('*.py'):
                if source.name != '__init__.py':
                    # Line endings do not count.
                    (target / source.name).write_bytes(source.read_bytes().replace(b'\n', b'\r\n'))
            self.assertEqual(run(), 0)
            (target / 'formula.py').write_text('changed\n')
            self.assertEqual(run(), 1)


class TestImportedScaling(unittest.TestCase):
    """The ARXML importer records how the physical value of each sender-receiver element follows from raw."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'project.json'

    def scaling(self, *methods, **options):
        test_arxml.TestArxmlInitialValues.write(self, methods=list(methods), **options)
        return load_manifest(self.path)['signals'][test_arxml.SIGNAL].get('scaling')

    def test_linear_methods(self):
        forward = test_arxml.linear('Scale', ('-40', '0.1'))
        self.assertEqual(self.scaling(forward, application='Scale'),
                         {'numerator': ['-40', '0.1'], 'denominator': '1'})
        # raw = (400 + 10 * phys) / 1 is inverted exactly: phys = (-400 + 1 * raw) / 10.
        inverse = test_arxml.linear('Scale', ('400', '10'), direction='COMPU-PHYS-TO-INTERNAL')
        self.assertEqual(self.scaling(inverse, application='Scale'),
                         {'numerator': ['-400', '1'], 'denominator': '10'})
        negative = test_arxml.linear('Scale', ('-4.5', '1E1'), ('3',), direction='COMPU-PHYS-TO-INTERNAL')
        self.assertEqual(self.scaling(negative, implementation='Scale'),
                         {'numerator': ['4.5', '3'], 'denominator': '1E1'})

    def test_raw_and_unsupported_values(self):
        identical = test_arxml.compu_method('Scale', 'IDENTICAL')
        table = test_arxml.texttable('Scale', [(0, 0, 'OFF')])
        for method in (identical, table):
            self.assertIsNone(self.scaling(method, application='Scale'))
        self.assertIsNone(self.scaling())
        # Neither fails the import; only a log scenario that maps the signal needs the scaling.
        for method in (test_arxml.compu_method('Scale', 'SCALE_LINEAR'), test_arxml.linear('Scale', ('1', '0'))):
            self.assertEqual(self.scaling(method, application='Scale'), 'unsupported')
        self.assertIsNone(self.scaling(test_arxml.compu_method('Scale', 'SCALE_LINEAR'), application='Scale',
                                       impl='record'))

    def test_invalid_manifest_scaling(self):
        test_arxml.TestArxmlInitialValues.write(self)
        manifest = load_manifest(self.path)
        for scaling in ({'numerator': ['0', '0'], 'denominator': '1'}, {'numerator': ['0', '1'], 'denominator': '0'},
                        {'numerator': ['0'], 'denominator': '1'}, {'numerator': [0, 1], 'denominator': '1'}, 'linear'):
            with self.subTest(scaling=scaling):
                manifest['signals'][test_arxml.SIGNAL]['scaling'] = scaling
                path = self.path.with_name('resolved.json')
                path.write_text(json.dumps(manifest))
                for name in ('writer', 'reader'):
                    self.path.with_name(f'{name}.c').write_text('')
                with self.assertRaisesRegex(ValueError, f'Invalid scaling of signal {test_arxml.SIGNAL}'):
                    generate_code(path, self.path.with_name('generated'))


if __name__ == '__main__':
    unittest.main()
