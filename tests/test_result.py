"""The result file of a run (--save-result), and that it changes neither verdicts nor baselines."""
import contextlib
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'before_m7.silbase'
HAVE_LOGS = all(importlib.util.find_spec(name) for name in ('can', 'cantools'))
TICKS = 10

CONTROL = '''#include "Rte.h"

void Step(void)
{
    uint16 value = 0;
    (void)Rte_Read_In_Value(&value);
    Rte_IrvWrite_Step_Count((uint16)(Rte_IrvRead_Step_Count() + 1u));
    (void)Rte_Write_Out_Value((sint16)(value + %(step)d));
    if (value > 5u) {
        (void)Rte_Call_Dem_SetEventStatus(1u);
    }
}
'''
SINK = '''#include "Rte.h"

void Run(void)
{
    sint16 value = 0;
    (void)Rte_Read_In_Value(&value);
    (void)Rte_Write_Out_Twice((sint16)(2 * value));
}
'''


def port(direction, name, type_name):
    return {'direction': direction, 'api': f'Rte_{direction.title()}_{name.replace(".", "_")}', 'type': type_name}


def write_project(folder, step=1):
    """Two components: ctrl adds step to the input, sink doubles it; ctrl counts in an IRV and reports."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'ctrl.c').write_text(CONTROL % {'step': step}, encoding='utf-8')
    (folder / 'sink.c').write_text(SINK, encoding='utf-8')
    manifest = {
        'components': {
            'ctrl': {'sources': ['ctrl.c'], 'header': 'Rte.h',
                     'sr': {'In.Value': port('read', 'In.Value', 'uint16'),
                            'Out.Value': port('write', 'Out.Value', 'sint16')},
                     'cs': {'Dem.SetEventStatus': {'api': 'Rte_Call_Dem_SetEventStatus',
                                                   'arguments': [['status', 'in', 'uint8']]}},
                     'irv': {'Count': {'access': [['Step', 'read'], ['Step', 'write']]}}},
            'sink': {'sources': ['sink.c'],
                     'sr': {'In.Value': port('read', 'In.Value', 'sint16'),
                            'Out.Twice': port('write', 'Out.Twice', 'sint16')}}},
        'signals': {
            'In_Value': {'readers': ['ctrl.In.Value']},
            'Out_Value': {'writer': 'ctrl.Out.Value', 'readers': ['sink.In.Value'],
                          'scaling': {'numerator': ['0', '1'], 'denominator': '10'}},
            'Out_Twice': {'writer': 'sink.Out.Twice', 'readers': []}},
        'services': {'dem': {'clients': ['ctrl.Dem.SetEventStatus'], 'default': {'status': 0}}},
        'schedule': [{'instance': 'ctrl', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0},
                     {'instance': 'sink', 'runnable': 'Run', 'event': 'periodic', 'period_ms': 20, 'order': 1}]}
    path = folder / 'project.json'
    path.write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    return path


def write_scenario(path, expected=None, step=1, inputs=None):
    """In_Value is 1, 2, ... ; expected maps a tick to a wrong value, None leaves out expected values."""
    path.parent.mkdir(parents=True, exist_ok=True)
    inputs = inputs or [tick + 1 for tick in range(TICKS)]
    header = ['time_ms', 'set.In_Value'] + ([] if expected is None else ['expect.Out_Value'])
    lines = [','.join(header)]
    for tick, value in enumerate(inputs):
        row = [tick * 10, value] + ([] if expected is None else [expected.get(tick, value + step)])
        lines.append(','.join(map(str, row)))
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def run(*args):
    return subprocess.run([sys.executable, str(ROOT / 'sil.py'), *map(str, args)], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors='replace')


def read(path):
    from sil_result import read_result, unpack

    metadata, entries = read_result(path)
    columns = metadata['columns']
    size = sum(column['width'] for column in columns)
    values, offset = {}, 0
    for column in columns:
        data = b''.join(entries['rows'][start + offset:start + offset + column['width']]
                        for start in range(0, len(entries['rows']), size))
        values[f'{column["kind"]}:{column["name"]}'] = list(unpack(data, column['type']))
        offset += column['width']
    return metadata, entries, values


def trace(output):
    """The trace and verdict lines, without the frame that CTest adds around them."""
    lines = (line.removeprefix('1: ') for line in output.splitlines())
    return [line for line in lines if ' ms ' in line or line in ('PASS', 'FAIL', 'NOT CHECKED')]


class TestResult(unittest.TestCase):
    """Two releases are built once; every test replays them."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        for name, step in (('a', 1), ('b', 3)):
            project = write_project(cls.root / name, step)
            for stage in ('generate', 'build'):
                result = run(project, '--stage', stage, '--work-dir', cls.root / f'w{name}')
                if result.returncode:
                    raise AssertionError(result.stdout)

    def replay(self, name, scenario, *args):
        return run(self.root / name / 'project.json', '--stage', 'replay', '--work-dir', self.root / f'w{name}',
                   '--scenario', scenario, *args)

    def folder(self):
        temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def result(self, scenario, code, *args, release='a'):
        path = self.folder() / 'run.silrun'
        process = self.replay(release, scenario, '--save-result', path, *args)
        self.assertEqual(process.returncode, code, process.stdout)
        self.assertIn(f'Saved result {path}', process.stdout)
        return (*read(path), process.stdout)

    def test_elements_that_the_code_never_reads_are_marked(self):
        from sil_codegen import generate_code

        def unread(name, extra='', header=''):
            folder = self.folder() / name
            write_project(folder)
            project = folder / 'project.json'
            manifest = json.loads(project.read_text(encoding='utf-8'))
            # sink is connected to In_Value as well, through an element that its code does not mention.
            manifest['components']['sink']['sr']['In.Extra'] = port('read', 'In.Extra', 'uint16')
            manifest['signals']['In_Value']['readers'].append('sink.In.Extra')
            project.write_text(json.dumps(manifest), encoding='utf-8')
            (project.parent / 'use.h').write_text(header, encoding='utf-8')
            source = project.parent / 'sink.c'
            source.write_text(f'#include "use.h"\n{SINK}{extra}', encoding='utf-8')
            build = project.parent / 'generated'
            build.mkdir()
            signals = generate_code(project, build)[0].model['description']['signals']
            return {signal['name']: (signal['readers'], signal['unread']) for signal in signals}

        found = unread('plain', '/* Rte_Read_In_Extra */\n')
        self.assertEqual(found, {'In_Value': (['ctrl', 'sink'], ['sink']), 'Out_Value': (['sink'], []),
                                 'Out_Twice': ([], [])})
        self.assertEqual(unread('header', header='#define EXTRA(p) Rte_Read_In_Extra(p)\n')['In_Value'][1], [])
        # A name that the preprocessor puts together cannot be found, so nothing is called unread.
        self.assertEqual(unread('paste', header='#define READ(e) Rte_Read_In_##e\n')['In_Value'][1], [])

    def test_pass_holds_every_value_and_the_composition(self):
        scenario = write_scenario(self.folder() / 'drive.csv', expected={})
        metadata, entries, values, _ = self.result(scenario, 0)
        self.assertEqual((metadata['verdict'], metadata['ticks'], metadata['tick_ms'], metadata['warmup_ms']),
                         ('PASS', TICKS, 10, 0))
        self.assertEqual(values['signal:In_Value'], list(range(1, 11)))
        self.assertEqual(values['signal:Out_Value'], list(range(2, 12)))
        # sink runs every 20 ms.
        self.assertEqual(values['signal:Out_Twice'], [4, 4, 8, 8, 12, 12, 16, 16, 20, 20])
        self.assertEqual(values['irv:ctrl.Count'], list(range(1, 11)))
        self.assertEqual(values['call:count.ctrl.Dem.SetEventStatus'], [0] * 5 + [1] * 5)
        self.assertEqual(values['call:in.ctrl.Dem.SetEventStatus.status'], [0] * 5 + [1] * 5)
        self.assertEqual(metadata['mismatches'], [])
        self.assertIsNone(metadata['baseline'])
        composition = metadata['composition']
        self.assertEqual(composition['components'], ['ctrl', 'sink'])
        out = next(signal for signal in composition['signals'] if signal['name'] == 'Out_Value')
        self.assertEqual((out['writer'], out['readers']), ('ctrl', ['sink']))
        self.assertEqual(composition['irvs'], [{'instance': 'ctrl', 'name': 'Count', 'column': 'ctrl.Count'}])
        self.assertEqual(composition['services'][0]['clients'][0]['instance'], 'ctrl')
        self.assertEqual(composition['schedule'],
                         [{'instance': 'ctrl', 'name': 'Step', 'period': 10, 'offset': 0},
                          {'instance': 'sink', 'name': 'Run', 'period': 20, 'offset': 0}])
        expected, = metadata['expected']
        self.assertEqual((expected['field'], expected['tolerance']), ('expect.Out_Value', 0))
        self.assertEqual(metadata['columns'][expected['column']]['name'], 'Out_Value')
        self.assertIn('operation dem answers status=0', metadata['assumptions'])
        for key in ('project', 'scenario', 'sources'):
            self.assertIn(key, metadata['hashes'])
        names = {Path(item['path']).name for item in metadata['inputs']}
        self.assertLessEqual({'project.json', 'ctrl.c', 'sink.c', 'drive.csv'}, names)
        self.assertEqual(metadata['held'], [])

    def test_fail_records_every_tick_and_keeps_the_console(self):
        scenario = write_scenario(self.folder() / 'drive.csv', expected={3: 99, 7: 99})
        plain = self.replay('a', scenario)
        self.assertEqual(plain.returncode, 1, plain.stdout)
        metadata, entries, values, output = self.result(scenario, 1)
        self.assertEqual(metadata['verdict'], 'FAIL')
        self.assertEqual(values['signal:Out_Value'], list(range(2, 12)))
        mismatch, = metadata['mismatches']
        self.assertEqual((mismatch['field'], mismatch['count'], mismatch['first_tick']), ('expect.Out_Value', 2, 3))
        from sil_result import unpack
        self.assertEqual(list(unpack(entries[mismatch['data']], 'uint32')), [3, 7])
        # The trace ends at the first failure, exactly as without a result.
        self.assertEqual(trace(output), trace(plain.stdout))
        self.assertIn('30 ms expect.Out_Value=5 expected 99', output)
        self.assertNotIn('70 ms', output)

    def test_warmup_and_tolerance(self):
        scenario = write_scenario(self.folder() / 'drive.csv', expected={1: 99})
        metadata = self.result(scenario, 0, '--warmup-ms', '20')[0]
        self.assertEqual((metadata['verdict'], metadata['warmup_ms'], metadata['mismatches']), ('PASS', 20, []))
        policy = self.folder() / 'policy.json'
        policy.write_text(json.dumps({'expect.Out_Value': {'mode': 'absolute', 'tolerance': 2}}))
        path = self.folder() / 'run.silrun'
        near = write_scenario(self.folder() / 'near.csv', expected={2: 6, 5: 10})
        work = self.folder() / 'w'
        process = run(self.root / 'a/project.json', '--work-dir', work, '--policy', policy, '--scenario', near,
                      '--save-result', path)
        self.assertEqual(process.returncode, 1, process.stdout)
        metadata = read(path)[0]
        self.assertEqual(metadata['expected'][0]['tolerance'], 2)
        mismatch, = metadata['mismatches']
        self.assertEqual((mismatch['count'], mismatch['first_tick']), (1, 5))

    def test_not_checked(self):
        scenario = write_scenario(self.folder() / 'drive.csv')
        metadata = self.result(scenario, 3)[0]
        self.assertEqual((metadata['verdict'], metadata['expected'], metadata['mismatches']), ('NOT CHECKED', [], []))

    def test_baseline_verdicts(self):
        scenario = write_scenario(self.folder() / 'drive.csv')
        base = self.folder()
        metadata = self.result(scenario, 3, '--save-baseline', base)[0]
        self.assertEqual(metadata['verdict'], 'NOT CHECKED')
        self.assertTrue(any(line.startswith('Saved baseline') for line in metadata['messages']))
        with zipfile.ZipFile(base / 'drive.silbase') as archive:
            stored = json.loads(archive.read('metadata.json'))
            rows = archive.read('data.bin')
        # Inter-runnable variables stay out of baselines.
        self.assertNotIn('irv', {column['kind'] for column in stored['columns']})
        self.assertEqual(len(rows), TICKS * sum(column['width'] for column in stored['columns']))

        metadata = self.result(scenario, 0, '--baseline', base)[0]
        self.assertEqual((metadata['verdict'], metadata['baseline']['verdict']), ('UNCHANGED', 'UNCHANGED'))
        self.assertIn('drive.silbase', [Path(item['path']).name for item in metadata['inputs']])

        metadata, entries, values, _ = self.result(scenario, 1, '--baseline', base, release='b')
        self.assertEqual(metadata['verdict'], 'CHANGED')
        baseline = metadata['baseline']
        self.assertEqual((baseline['verdict'], baseline['result']['first_ms']), ('CHANGED', 0))
        compared = {metadata['columns'][item['column']]['name']: item for item in baseline['columns']}
        from sil_result import unpack
        self.assertEqual(list(unpack(entries[compared['Out_Value']['values']], 'sint16')), list(range(2, 12)))
        self.assertEqual(list(unpack(entries[compared['Out_Value']['changes']], 'uint32')), list(range(TICKS)))
        self.assertEqual(values['signal:Out_Value'], list(range(4, 14)))
        self.assertNotIn('In_Value', compared)

        other = write_scenario(self.folder() / 'drive.csv', inputs=[7] * TICKS)
        metadata = self.result(other, 1, '--baseline', base)[0]
        self.assertEqual((metadata['verdict'], metadata['baseline']['verdict']), ('ERROR', 'ERROR'))
        self.assertIn('input In_Value differs', metadata['baseline']['result']['reason'])

    def test_no_file_after_an_error_before_the_replay(self):
        folder = self.folder()
        path = folder / 'run.silrun'
        path.write_bytes(b'an old result')
        wrong = folder / 'wrong.csv'
        wrong.write_text('time_ms,set.Missing\n0,1\n')
        scenario = write_scenario(folder / 'drive.csv')
        cases = ((wrong, ()), (scenario, ('--baseline', folder / 'no-such-folder')),
                 (scenario, ('--scenario', scenario)))
        process = self.replay('a', scenario, '--save-result', scenario)
        self.assertEqual(process.returncode, 1, process.stdout)
        self.assertIn('A result file is named NAME.silrun', process.stdout)
        self.assertTrue(scenario.read_text().startswith('time_ms'))
        for number, (first, args) in enumerate(cases):
            with self.subTest(number=number):
                process = self.replay('a', first, '--save-result', path, *args)
                self.assertEqual(process.returncode, 1, process.stdout)
                self.assertNotIn('Saved result', process.stdout)
                self.assertEqual(path.read_bytes(), b'an old result')
        self.assertIn('--save-result takes one scenario', process.stdout)

    def test_replaced_file_and_damaged_file(self):
        from sil_result import read_result

        folder = self.folder()
        path = folder / 'run.silrun'
        path.write_bytes(b'an old result')
        scenario = write_scenario(folder / 'drive.csv')
        process = self.replay('a', scenario, '--save-result', path)
        self.assertEqual(process.returncode, 3, process.stdout)
        self.assertEqual(read_result(path)[0]['verdict'], 'NOT CHECKED')
        self.assertEqual(sorted(item.name for item in folder.iterdir()), ['drive.csv', 'run.silrun'])

        good = path.read_bytes()
        damaged = folder / 'damaged.silrun'
        with zipfile.ZipFile(path) as archive:
            members = {name: archive.read(name) for name in archive.namelist()}

        def rewrite(name, data):
            with zipfile.ZipFile(damaged, 'w') as archive:
                for member, content in {**members, name: data}.items():
                    archive.writestr(member, content)

        cases = {'truncated': lambda: damaged.write_bytes(good[:len(good) // 2]),
                 'not a zip': lambda: damaged.write_bytes(b'nothing'),
                 'changed values': lambda: rewrite('rows', bytes(len(members['rows']))),
                 'missing entry': lambda: rewrite('metadata.json', members['metadata.json'].replace(
                     b'"rows"', b'"absent"')),
                 'other format': lambda: rewrite('metadata.json', members['metadata.json'].replace(
                     b'"format": 1', b'"format": 9'))}
        for name, damage in cases.items():
            with self.subTest(name=name):
                damage()
                with self.assertRaisesRegex(ValueError, 'format 9' if name == 'other format' else 'Damaged result'):
                    read_result(damaged)
        with self.assertRaisesRegex(ValueError, 'Missing result file'):
            read_result(folder / 'none.silrun')

    def test_stage_and_project_rules(self):
        process = run(self.root / 'a/project.json', '--stage', 'build', '--work-dir', self.root / 'wa',
                      '--save-result', 'x.silrun')
        self.assertEqual(process.returncode, 2, process.stdout)
        self.assertIn('belong to the replay stage', process.stdout)
        work = self.folder() / 'w'
        process = run(ROOT / 'examples/demo/project.json', '--stage', 'generate', '--work-dir', work)
        self.assertEqual(process.returncode, 0, process.stdout)
        process = run(ROOT / 'examples/demo/project.json', '--stage', 'replay', '--work-dir', work,
                      '--scenario', ROOT / 'examples/demo/normal.csv', '--save-result', work / 'run.silrun')
        self.assertEqual(process.returncode, 1, process.stdout)
        self.assertIn('Results need a composition project', process.stdout)

    def test_a_baseline_saved_before_results_still_compares(self):
        """The fixture was saved with the release before --save-result, from write_project(step=1)."""
        folder = self.folder()
        shutil.copyfile(FIXTURE, folder / 'drive.silbase')
        scenario = write_scenario(folder / 'scenario/drive.csv')
        process = self.replay('a', scenario, '--baseline', folder)
        self.assertEqual(process.returncode, 0, process.stdout)
        self.assertIn('UNCHANGED: identical to the baseline', process.stdout)
        metadata = self.result(scenario, 0, '--baseline', folder)[0]
        self.assertEqual(metadata['verdict'], 'UNCHANGED')

    @unittest.skipUnless(HAVE_LOGS, 'Optional python-can and cantools packages are unavailable')
    def test_logged_outputs_are_shown_and_never_judged(self):
        import can

        folder = self.folder()
        (folder / 'bus.dbc').write_text(
            'VERSION ""\nNS_ :\nBS_:\nBU_: ECU\n\nBO_ 256 Drive: 8 ECU\n SG_ Value : 0|16@1+ (1,0) [0|0] "" ECU\n\n'
            'BO_ 512 Result: 8 ECU\n SG_ Answer : 0|16@1- (0.5,0) [0|0] "" ECU\n', encoding='ascii')
        (folder / 'signals.csv').write_text(
            'Side,Interface,Data Element,CAN Signal,Message,Formula\ninput,In,Value,Value,,\n'
            'output,Out,Value,Answer,,x*2\noutput,Out,Other,Nowhere,,\n', encoding='utf-8')
        base = 1_750_000_000
        with can.BLFWriter(str(folder / 'drive.blf')) as writer:
            def send(ms, identifier, value):
                writer.on_message_received(can.Message(
                    timestamp=base + ms / 1000, arbitration_id=identifier, is_extended_id=False, channel=0,
                    data=value.to_bytes(2, 'little', signed=True).ljust(8, b'\0')))
            # The input pauses between 20 ms and 80 ms; outputs are not on the ticks.
            for ms in (0, 10, 20, 80, 90, 100):
                send(ms, 256, ms // 10)
            for ms in (3, 47, 95):
                send(ms, 512, -ms)
        (folder / 'drive.json').write_text(json.dumps(
            {'log': 'drive.blf', 'dbc': ['bus.dbc'], 'signals': 'signals.csv'}), encoding='utf-8')
        metadata, entries, values, output = self.result(folder / 'drive.json', 3)
        self.assertEqual(metadata['verdict'], 'NOT CHECKED')
        self.assertEqual(values['signal:In_Value'], [0, 1, 2, 2, 2, 2, 2, 2, 8, 9, 10])
        from sil_result import unpack
        logged, = metadata['logged']
        self.assertEqual((logged['name'], logged['signal'], logged['source']),
                         ('Out_Value', 'Out_Value', 'Result.Answer'))
        self.assertEqual(list(unpack(entries[logged['times']], 'float64')), [3.0, 47.0, 95.0])
        self.assertEqual(list(unpack(entries[logged['values']], 'float64')), [-3.0, -47.0, -95.0])
        for line in ('logged output Out_Value is not judged', 'logged output Out_Other is not judged',
                     'logged output Out_Other: no DBC has a signal Nowhere'):
            self.assertIn(line, metadata['assumptions'])
            self.assertIn(line, output)
        # A gap of more than three periods of 10 ms: held from the first missing sample to the next one.
        held, = metadata['held']
        self.assertEqual(metadata['columns'][held['column']]['name'], 'In_Value')
        self.assertEqual(held['spans'], [[30.0, 80.0]])
        self.assertIn('drive.blf', [Path(item['path']).name for item in metadata['inputs']])

        # A file that changes while the program is built keeps the hash of the content that was used.
        import sil

        definitions = folder / 'signals.csv'
        before, load = hashlib.sha256(definitions.read_bytes()).hexdigest(), sil.load_executable

        def edit_meanwhile(*args):
            definitions.write_text(definitions.read_text() + '\n')
            return load(*args)

        path = folder / 'late.silrun'
        command = ['sil.py', str(self.root / 'a/project.json'), '--stage', 'replay', '--work-dir',
                   str(self.root / 'wa'), '--scenario', str(folder / 'drive.json'), '--save-result', str(path)]
        with mock.patch.object(sil, 'load_executable', edit_meanwhile), mock.patch.object(sys, 'argv', command), \
                contextlib.redirect_stdout(io.StringIO()):
            sil.main()
        hashed = {Path(item['path']).name: item['sha256'] for item in read(path)[0]['inputs']}
        self.assertEqual(hashed['signals.csv'], before)
        self.assertNotEqual(hashlib.sha256(definitions.read_bytes()).hexdigest(), before)


class TestDescriptionFromArxml(unittest.TestCase):
    """Units and enumeration texts come from the ARXML; no native build is needed to see them."""

    def test_units_and_enumerations(self):
        from scripts.scale_check import document, named, ref
        from sil_codegen import generate_code

        method = ('<CATEGORY>TEXTTABLE</CATEGORY><COMPU-INTERNAL-TO-PHYS><COMPU-SCALES>'
                  + ''.join(f'<COMPU-SCALE><LOWER-LIMIT>{raw}</LOWER-LIMIT><UPPER-LIMIT>{raw}</UPPER-LIMIT>'
                            f'<COMPU-CONST><VT>{text}</VT></COMPU-CONST></COMPU-SCALE>'
                            for raw, text in ((0, 'OFF'), (1, 'ON'), (255, 'NOT_AVAILABLE')))
                  + '</COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>')
        linear = ('<CATEGORY>LINEAR</CATEGORY>' + ref('UNIT-REF', 'UNIT', '/T/Kmh')
                  + '<COMPU-INTERNAL-TO-PHYS><COMPU-SCALES><COMPU-SCALE><COMPU-RATIONAL-COEFFS><COMPU-NUMERATOR>'
                    '<V>0</V><V>1</V></COMPU-NUMERATOR><COMPU-DENOMINATOR><V>4</V></COMPU-DENOMINATOR>'
                    '</COMPU-RATIONAL-COEFFS></COMPU-SCALE></COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>')

        def data_type(name, compu):
            return named('IMPLEMENTATION-DATA-TYPE', name, '<CATEGORY>VALUE</CATEGORY><SW-DATA-DEF-PROPS>'
                         + ref('BASE-TYPE-REF', 'SW-BASE-TYPE', '/T/u8')
                         + ref('COMPU-METHOD-REF', 'COMPU-METHOD', f'/T/{compu}') + '</SW-DATA-DEF-PROPS>')

        types = document('T', [
            named('SW-BASE-TYPE', 'u8', '<BASE-TYPE-SIZE>8</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE'
                                        '</BASE-TYPE-ENCODING>'),
            named('UNIT', 'Kmh', '<DISPLAY-NAME>km/h</DISPLAY-NAME>'), named('COMPU-METHOD', 'Switch', method),
            named('COMPU-METHOD', 'Speed', linear), data_type('Switch_T', 'Switch'), data_type('Speed_T', 'Speed')])
        elements = ''.join(named('VARIABLE-DATA-PROTOTYPE', name,
                                 ref('TYPE-TREF', 'IMPLEMENTATION-DATA-TYPE', f'/T/{name}_T'))
                           for name in ('Switch', 'Speed'))
        interfaces = document('I', [named('SENDER-RECEIVER-INTERFACE', 'Data',
                                          f'<DATA-ELEMENTS>{elements}</DATA-ELEMENTS>')])
        port_xml = named('R-PORT-PROTOTYPE', 'In', ref('REQUIRED-INTERFACE-TREF', 'SENDER-RECEIVER-INTERFACE',
                                                       '/I/Data'))
        irv = named('VARIABLE-DATA-PROTOTYPE', 'Last', ref('TYPE-TREF', 'IMPLEMENTATION-DATA-TYPE', '/T/Speed_T'))
        access = named('VARIABLE-ACCESS', 'w', '<ACCESSED-VARIABLE>' + ref(
            'LOCAL-VARIABLE-REF', 'VARIABLE-DATA-PROTOTYPE', '/C/Swc/B/Last') + '</ACCESSED-VARIABLE>')
        behavior = named('SWC-INTERNAL-BEHAVIOR', 'B',
                         f'<EXPLICIT-INTER-RUNNABLE-VARIABLES>{irv}</EXPLICIT-INTER-RUNNABLE-VARIABLES><EVENTS>'
                         + named('TIMING-EVENT', 'Step', ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', '/C/Swc/B/Run')
                                 + '<PERIOD>0.01</PERIOD>') + '</EVENTS><RUNNABLES>'
                         + named('RUNNABLE-ENTITY', 'Run', f'<WRITTEN-LOCAL-VARIABLES>{access}'
                                                           '</WRITTEN-LOCAL-VARIABLES><SYMBOL>Run</SYMBOL>')
                         + '</RUNNABLES>')
        swc = named('APPLICATION-SW-COMPONENT-TYPE', 'Swc', f'<PORTS>{port_xml}</PORTS><INTERNAL-BEHAVIORS>'
                                                            f'{behavior}</INTERNAL-BEHAVIORS>')
        outer = named('R-PORT-PROTOTYPE', 'Veh', ref('REQUIRED-INTERFACE-TREF', 'SENDER-RECEIVER-INTERFACE',
                                                     '/I/Data'))
        connector = named('DELEGATION-SW-CONNECTOR', 'd', '<INNER-PORT-IREF><R-PORT-IN-COMPOSITION-INSTANCE-REF>'
                          + ref('CONTEXT-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', '/S/Top/one')
                          + ref('TARGET-R-PORT-REF', 'R-PORT-PROTOTYPE', '/C/Swc/In')
                          + '</R-PORT-IN-COMPOSITION-INSTANCE-REF></INNER-PORT-IREF>'
                          + ref('OUTER-PORT-REF', 'R-PORT-PROTOTYPE', '/S/Top/Veh'))
        prototype = named('SW-COMPONENT-PROTOTYPE', 'one',
                          ref('TYPE-TREF', 'APPLICATION-SW-COMPONENT-TYPE', '/C/Swc'))
        top = named('COMPOSITION-SW-COMPONENT-TYPE', 'Top', f'<PORTS>{outer}</PORTS><COMPONENTS>{prototype}'
                                                            f'</COMPONENTS><CONNECTORS>{connector}</CONNECTORS>')
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder).resolve()
            for name, text in (('types', types), ('interfaces', interfaces), ('components', document('C', [swc])),
                               ('system', document('S', [top]))):
                (folder / f'{name}.arxml').write_text(text, encoding='utf-8')
            (folder / 'swc.c').write_text('#include "Rte.h"\nvoid Run(void) {}\n', encoding='utf-8')
            project = {'arxml': [f'{name}.arxml' for name in ('types', 'interfaces', 'components', 'system')],
                       'composition': '/S/Top', 'instances': {'one': {'sources': ['swc.c']}},
                       'schedule': [{'instance': 'one', 'event': 'Step', 'order': 0}]}
            (folder / 'project.json').write_text(json.dumps(project), encoding='utf-8')
            model = generate_code(folder / 'project.json', folder / 'out')[0].model
            (folder / 'types.arxml').write_text(types.replace('LINEAR', 'RAT_FUNC'), encoding='utf-8')
            other = generate_code(folder / 'project.json', folder / 'other')[0].model
        # Not read is not the same as equal to the raw value.
        self.assertEqual(other['irv_columns'][0]['scaling'], 'unsupported')
        signals = {signal['name']: signal for signal in model['description']['signals']}
        self.assertEqual(signals['Veh_Switch']['enum'], [[0, 'OFF'], [1, 'ON'], [255, 'NOT_AVAILABLE']])
        self.assertNotIn('unit', signals['Veh_Switch'])
        self.assertEqual(signals['Veh_Speed']['unit'], 'km/h')
        irv_description, = model['description']['irvs']
        self.assertEqual(irv_description['unit'], 'km/h')
        column, = model['irv_columns']
        self.assertEqual(column['scaling'], ['0', '1', '4'])


if __name__ == '__main__':
    unittest.main()
