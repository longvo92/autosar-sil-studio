"""NOT CHECKED runs, recording, baselines and their verdicts, with a few prebuilt releases of one composition."""
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from sil_build import atomic_json, hash_data


ROOT = Path(__file__).resolve().parents[1]
INPUT = (10, 10, 30, 30, 60, 60, 10, 10, 10, 10)
TICKS = len(INPUT)

SOURCE = '''#include "Rte.h"

#define STEP %(step)su
#define LIMIT %(limit)su

void Step(void)
{
    static uint16 counter = 0;
    uint16 value = 0;
    sint16 gain = 0;

    (void)Rte_Read_In_Value(&value);
    (void)Rte_Read_Gain_Value(&gain);
    counter = (uint16)(counter + 1u);
    (void)Rte_Write_Out_Value((uint16)(value + ((counter > 5u && counter < 9u) ? STEP : 1u)));
    (void)Rte_Write_%(second)s_Value((uint16)gain);
    (void)Rte_Call_Dem_SetEventStatus((uint8)(value > LIMIT));
}

void Other(void)
{
}
'''


def write_release(folder, *, step=1, limit=50, second='Aux', swapped=False):
    """One release of the composition: the constants of its code, its second output and its runnable order."""
    folder.mkdir()
    (folder / 'ctrl.c').write_text(SOURCE % {'step': step, 'limit': limit, 'second': second}, encoding='utf-8')
    tenth = {'numerator': ['0', '1'], 'denominator': '10'}
    order = ('Other', 'Step') if swapped else ('Step', 'Other')
    manifest = {
        'components': {'ctrl': {
            'sources': ['ctrl.c'],
            'sr': {'In.Value': {'direction': 'read', 'api': 'Rte_Read_In_Value'},
                   'Gain.Value': {'direction': 'read', 'api': 'Rte_Read_Gain_Value', 'type': 'sint16'},
                   'Out.Value': {'direction': 'write', 'api': 'Rte_Write_Out_Value'},
                   f'{second}.Value': {'direction': 'write', 'api': f'Rte_Write_{second}_Value'}},
            'cs': {'Dem.SetEventStatus': {'api': 'Rte_Call_Dem_SetEventStatus',
                                          'arguments': [['status', 'in', 'uint8']]}}}},
        'signals': {'input': {'readers': ['ctrl.In.Value']},
                    'gain': {'readers': ['ctrl.Gain.Value'], 'initial': -1},
                    'out': {'writer': 'ctrl.Out.Value', 'readers': [], 'scaling': tenth},
                    second.lower(): {'writer': f'ctrl.{second}.Value', 'readers': []}},
        'services': {'dem': {'clients': ['ctrl.Dem.SetEventStatus'], 'default': {'status': 0}}},
        'schedule': [{'instance': 'ctrl', 'runnable': name, 'event': 'periodic', 'period_ms': 10, 'order': index}
                     for index, name in enumerate(order)]}
    (folder / 'project.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')


def write_scenario(path, inputs=INPUT, expected=None):
    """A scenario of the input values; expected adds the output of the first release with these changes."""
    lines = ['time_ms,set.input,set.gain' + (',expect.out' if expected is not None else '')]
    for tick, value in enumerate(inputs):
        line = f'{tick * 10},{value},5'
        if expected is not None:
            line += f',{expected.get(tick * 10, value + 1)}'
        lines.append(line)
    path.parent.mkdir(exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return path


def run(*args):
    return subprocess.run([sys.executable, str(ROOT / 'sil.py'), *map(str, args)], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, errors='replace')


def trace(output):
    """The trace and verdict lines of a replay, without the frame that CTest or the command line adds."""
    lines = (line.removeprefix('1: ') for line in output.splitlines())
    return [line for line in lines if ' ms ' in line or line in ('PASS', 'FAIL', 'NOT CHECKED')]


class TestBaseline(unittest.TestCase):
    """The releases are built once; every test replays them."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.policy = cls.root / 'policy.json'
        cls.policy.write_text(json.dumps({'expect.out': {'mode': 'absolute', 'tolerance': 2}}))
        releases = {'a': {}, 'b': {'step': 3}, 'c': {'limit': 20, 'second': 'Extra'}, 'd': {'swapped': True},
                    'p': {'step': 3}}
        for name, options in releases.items():
            write_release(cls.root / name, **options)
            extra = ('--policy', cls.policy) if name == 'p' else ()
            for stage in ('generate', 'build'):
                result = run(cls.root / name / 'project.json', '--stage', stage, '--work-dir', cls.work(name), *extra)
                if result.returncode:
                    raise AssertionError(result.stdout)
        cls.unchecked = write_scenario(cls.root / 'values/drive.csv')
        cls.checked = write_scenario(cls.root / 'checked/drive.csv', expected={})
        cls.base = cls.root / 'base'
        result = cls.replay('a', cls.unchecked, '--save-baseline', cls.base)
        if result.returncode != 3:
            raise AssertionError(result.stdout)
        cls.saved = result.stdout

    @classmethod
    def work(cls, name):
        return cls.root / f'w{name}'

    @classmethod
    def replay(cls, name, scenario, *args):
        return run(cls.root / name / 'project.json', '--stage', 'replay', '--work-dir', cls.work(name),
                   '--scenario', scenario, *args)

    def compare(self, name, scenario=None, *args):
        return self.replay(name, scenario or self.unchecked, '--baseline', self.base, *args)

    def changes(self, name):
        return json.loads((self.work(name) / 'changes.json').read_text())

    def assert_exit(self, result, code):
        self.assertEqual(result.returncode, code, result.stdout)

    def folder(self):
        temp = tempfile.TemporaryDirectory(dir=self.root)
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_warmup_of_expected_values(self):
        wrong = write_scenario(self.folder() / 'drive.csv', expected={20: 999})
        self.assert_exit(self.replay('a', wrong), 1)
        self.assert_exit(self.replay('a', wrong, '--warmup-ms', '30', '--quiet'), 0)
        result = self.replay('a', wrong, '--warmup-ms', '20')
        self.assert_exit(result, 1)
        self.assertIn('20 ms expect.out=31 expected 999', result.stdout)

    def test_unchanged(self):
        self.assertIn('Saved baseline', self.saved)
        result = self.compare('a')
        self.assert_exit(result, 0)
        self.assertIn('UNCHANGED: identical to the baseline drive.silbase, which does not prove that the behavior is '
                      'correct', result.stdout.splitlines())
        self.assertNotIn('note:', result.stdout)
        self.assertEqual([entry['verdict'] for entry in self.changes('a')], ['UNCHANGED'])
        with zipfile.ZipFile(self.base / 'drive.silbase') as archive:
            text = archive.read('metadata.json').decode()
        metadata = json.loads(text)
        self.assertEqual((metadata['tick_ms'], metadata['ticks'], metadata['warmup_ms']), (10, TICKS, 0))
        self.assertIn('a/ctrl.c', metadata['hashes']['sources'])
        self.assertIn('operation dem answers status=0', metadata['assumptions'])
        # A baseline is shared between PCs.
        self.assertNotIn(self.root.name, text)
        self.assertNotIn('irv', json.dumps([column['name'] for column in metadata['columns']]))

    def test_changed_code(self):
        report = self.folder() / 'report.xml'
        result = self.compare('b', None, '--junit', report)
        self.assert_exit(result, 1)
        for line in ('CHANGED: first difference with the baseline drive.silbase at 50 ms in out',
                     '    out: baseline 61 (physical 6.1), now 63 (physical 6.3)',
                     '    out: 3 ticks, first at 50 ms, largest difference 2',
                     '  note: application sources differ: a/ctrl.c, b/ctrl.c'):
            self.assertIn(line, result.stdout.splitlines())
        changes, = self.changes('b')
        self.assertEqual((changes['verdict'], changes['first_ms']), ('CHANGED', 50))
        self.assertEqual(changes['first'], [{'name': 'out', 'baseline': 61, 'current': 63}])
        self.assertEqual(changes['changed'], [{'name': 'out', 'ticks': 3, 'first_ms': 50, 'largest_difference': 2}])
        failure = ET.parse(report).getroot().find('testcase/failure')
        self.assertIn('at 50 ms in out', failure.get('message'))

    def test_warmup_hides_an_early_difference(self):
        result = self.compare('b', None, '--warmup-ms', '80')
        self.assert_exit(result, 0)
        self.assertIn('ticks before 80 ms are not compared', result.stdout)
        result = self.compare('b', None, '--warmup-ms', '60')
        self.assert_exit(result, 1)
        self.assertIn('at 60 ms in out', result.stdout)
        result = self.compare('b', None, '--warmup-ms', '100')
        self.assert_exit(result, 3)
        self.assertIn('the warm-up covers the whole run', result.stdout)

    def test_policy(self):
        result = self.compare('p')
        self.assert_exit(result, 0)
        self.assertIn('UNCHANGED: no difference beyond the policy tolerances from the baseline drive.silbase',
                      result.stdout)

    def test_new_and_removed_outputs_and_changed_dem_call(self):
        result = self.compare('c')
        self.assert_exit(result, 1)
        for line in ('CHANGED: first difference with the baseline drive.silbase at 20 ms in '
                     'in.ctrl.Dem.SetEventStatus.status',
                     '    in.ctrl.Dem.SetEventStatus.status: baseline 0, now 1',
                     '    in.ctrl.Dem.SetEventStatus.status: 2 ticks, first at 20 ms, largest difference 1',
                     '  only in the baseline: aux', '  only in this run: extra'):
            self.assertIn(line, result.stdout.splitlines())

    def test_refused_comparisons(self):
        folder = self.folder()
        cases = (
            ('a', write_scenario(folder / 'x/drive.csv', (*INPUT[:2], 31, *INPUT[3:])),
             'input input differs at 20 ms: baseline 30, this run 31'),
            ('a', write_scenario(folder / 'y/drive.csv', INPUT[:-1]),
             'the number of ticks differs: baseline 10, this run 9'),
            ('d', self.unchecked, 'the schedule differs'))
        for name, scenario, reason in cases:
            with self.subTest(reason=reason):
                report = folder / 'report.xml'
                result = self.compare(name, scenario, '--junit', report)
                self.assert_exit(result, 1)
                self.assertIn(f'ERROR: cannot compare with the baseline drive.silbase: {reason}', result.stdout)
                self.assertNotIn('UNCHANGED', result.stdout)
                self.assertEqual(ET.parse(report).getroot().get('errors'), '1')

    def test_damaged_and_missing_baselines(self):
        folder = self.folder()
        good = (self.base / 'drive.silbase').read_bytes()

        def rewritten(change):
            buffer = io.BytesIO()
            with zipfile.ZipFile(io.BytesIO(good)) as source, zipfile.ZipFile(buffer, 'w') as target:
                for member in source.namelist():
                    data = source.read(member)
                    replaced = change(member, data)
                    if replaced is not None:
                        target.writestr(member, replaced)
            return buffer.getvalue()

        cases = (('Damaged baseline', b'not a zip file'), ('Damaged baseline', good[:len(good) // 2]),
                 ('Damaged baseline', rewritten(lambda name, data: None if name == 'data.bin' else data)),
                 ('Damaged baseline', rewritten(lambda name, data: data[:-1] + b'\x01' if name == 'data.bin' else data)),
                 ('has format 9', rewritten(lambda name, data: data.replace(b'"format": 1', b'"format": 9'))))
        for message, content in cases:
            with self.subTest(message=message, size=len(content)):
                (folder / 'drive.silbase').write_bytes(content)
                result = self.replay('a', self.unchecked, '--baseline', folder)
                self.assert_exit(result, 1)
                self.assertIn(message, result.stdout)
                self.assertNotIn('NOT CHECKED', result.stdout)
        result = self.replay('a', self.unchecked, '--baseline', folder / 'empty')
        self.assert_exit(result, 1)
        self.assertIn('Missing baseline', result.stdout)

    def test_saving_is_refused(self):
        result = self.replay('a', self.unchecked, '--save-baseline', self.base)
        self.assert_exit(result, 1)
        self.assertIn('Baseline already exists', result.stdout)
        folder = self.folder()
        result = self.replay('a', self.unchecked, '--scenario', self.checked, '--save-baseline', folder / 'new')
        self.assert_exit(result, 1)
        self.assertIn('have the same name', result.stdout)
        wrong = write_scenario(folder / 'wrong.csv', expected={20: 999})
        result = self.replay('a', wrong, '--save-baseline', folder / 'new', '--quiet')
        self.assert_exit(result, 1)
        self.assertIn('Baseline not saved, because the run failed: wrong.silbase', result.stdout)
        self.assertFalse((folder / 'new').exists())
        result = self.replay('a', wrong, '--save-baseline', folder / 'new', '--warmup-ms', '30')
        self.assert_exit(result, 0)
        self.assertTrue((folder / 'new/wrong.silbase').is_file())

    def test_expected_values_and_baseline(self):
        # The second release fails the expected values of the first and differs from its baseline.
        report = self.folder() / 'report.xml'
        result = self.compare('b', self.checked, '--junit', report)
        self.assert_exit(result, 1)
        self.assertIn('50 ms expect.out=63 expected 61', result.stdout)
        # The record goes on after the first mismatch, so the baseline still sees every tick.
        self.assertIn('out: 3 ticks, first at 50 ms', result.stdout)
        self.assertEqual(ET.parse(report).getroot().get('failures'), '1')
        updated = write_scenario(self.folder() / 'drive.csv', expected={50: 63, 60: 13, 70: 13})
        result = self.compare('b', updated)
        self.assert_exit(result, 1)
        self.assertIn('PASS', result.stdout.splitlines())
        self.assertIn('CHANGED: first difference', result.stdout)
        result = self.compare('a', write_scenario(self.folder() / 'drive.csv', expected={20: 999}))
        self.assert_exit(result, 1)
        self.assertIn('UNCHANGED', result.stdout)

    def test_recording_does_not_change_the_trace(self):
        folder = self.folder()
        wrong = write_scenario(folder / 'wrong.csv', expected={50: 999})
        for scenario, args in ((self.checked, ()), (wrong, ()), (wrong, ('--quiet',))):
            with self.subTest(scenario=scenario.name, args=args):
                plain = self.replay('a', scenario, '--junit', folder / 'plain.xml', *args)
                saved = self.replay('a', scenario, '--save-baseline', folder / f'{scenario.stem}{len(args)}', *args)
                self.assertEqual(saved.returncode, plain.returncode)
                self.assertIn(' ms expect.out=', saved.stdout)
                self.assertEqual(trace(saved.stdout), trace(plain.stdout))

    def test_batch_verdicts(self):
        folder = self.folder()
        passing = write_scenario(folder / 'good.csv', expected={})
        unchecked = write_scenario(folder / 'open.csv')
        failing = write_scenario(folder / 'bad.csv', expected={20: 999})
        report = folder / 'report.xml'
        for args in ((), ('--quiet',)):
            with self.subTest(args=args):
                result = self.replay('a', passing, '--scenario', unchecked, '--junit', report, *args)
                self.assert_exit(result, 3)
                self.assertIn(f'PASS        {passing}', result.stdout.splitlines())
                self.assertIn(f'NOT CHECKED {unchecked}', result.stdout.splitlines())
                result = self.replay('a', passing, '--scenario', unchecked, '--scenario', failing, '--junit', report,
                                     *args)
                self.assert_exit(result, 1)
                self.assertIn(f'FAIL        {failing}', result.stdout.splitlines())
                suite = ET.parse(report).getroot()
                self.assertEqual([suite.get(key) for key in ('tests', 'failures', 'errors', 'skipped')],
                                 ['3', '1', '0', '1'])
                cases = suite.findall('testcase')
                self.assertEqual([case.get('name') for case in cases], ['replay_1', 'replay_2', 'replay_3'])
                self.assertEqual([[child.tag for child in case if child.tag in ('failure', 'skipped', 'error')]
                                  for case in cases], [[], ['skipped'], ['failure']])
        # A batch of checked scenarios still runs through CTest and names the failed one.
        result = self.replay('a', passing, '--scenario', failing)
        self.assert_exit(result, 1)
        self.assertIn('Test project', result.stdout)
        self.assertIn(f'FAIL        {failing}', result.stdout.splitlines())
        result = self.replay('a', passing, '--scenario', passing)
        self.assert_exit(result, 0)

    def test_batch_compares_each_scenario(self):
        folder = self.folder()
        first, second = write_scenario(folder / 'one.csv'), write_scenario(folder / 'two.csv', INPUT[:-1])
        result = self.replay('a', first, '--scenario', second, '--save-baseline', folder / 'base')
        self.assert_exit(result, 3)
        result = self.replay('b', first, '--scenario', second, '--baseline', folder / 'base')
        self.assert_exit(result, 1)
        self.assertIn(f'CHANGED     {first} (expected values NOT CHECKED, baseline CHANGED)', result.stdout.splitlines())
        self.assertEqual([entry['baseline'] for entry in self.changes('b')], ['one.silbase', 'two.silbase'])

    def test_older_work_directory(self):
        work = self.folder() / 'w'
        shutil.copytree(self.work('a'), work)
        # An earlier version stored neither the runtime version nor the model, and identified what it had.
        state = json.loads((work / 'generation.json').read_text())
        current = state.pop('id')
        del state['runtime'], state['model']
        identity = hash_data(state)
        (work / f'g-{current[:24]}').rename(work / f'g-{identity[:24]}')
        atomic_json(work / 'generation.json', {**state, 'id': identity})
        # A CMake cache cannot move with the folder.
        shutil.rmtree(work / f'g-{identity[:24]}' / 'build')
        project = self.root / 'a/project.json'
        self.assert_exit(run(project, '--stage', 'build', '--work-dir', work), 0)
        replay = (project, '--stage', 'replay', '--work-dir', work, '--scenario')
        self.assert_exit(run(*replay, self.checked), 0)
        for args in ((self.unchecked,), (self.checked, '--warmup-ms', '10'), (self.checked, '--baseline', self.base),
                     (self.checked, '--save-baseline', work / 'new')):
            with self.subTest(args=args):
                result = run(*replay, *args)
                self.assert_exit(result, 1)
                self.assertIn('regenerate it', result.stdout)

    def test_replay_options_belong_to_the_replay_stage(self):
        for args in (('--warmup-ms', '10'), ('--baseline', self.base), ('--save-baseline', self.base)):
            result = run(self.root / 'a/project.json', '--stage', 'generate', '--work-dir', self.work('a'), *args)
            self.assert_exit(result, 2)
            self.assertIn('belong to the replay stage', result.stdout)

    def test_legacy_projects_have_no_baselines(self):
        result = run(ROOT / 'examples/demo/project.json', '--save-baseline', self.folder())
        self.assert_exit(result, 1)
        self.assertIn('Baselines need a composition project', result.stdout)

    @unittest.skipUnless(shutil.which('gcc'), 'Optional GCC compiler is unavailable')
    def test_gcc_verdicts(self):
        folder = self.folder()
        passing = write_scenario(folder / 'good.csv', expected={})
        unchecked = write_scenario(folder / 'open.csv')
        report = folder / 'report.xml'
        result = run(self.root / 'a/project.json', '--backend', 'gcc', '--scenario', passing, '--scenario', unchecked,
                     '--junit', report)
        self.assert_exit(result, 3)
        self.assertEqual(ET.parse(report).getroot().get('skipped'), '1')
        result = run(self.root / 'b/project.json', '--backend', 'gcc', '--scenario', self.unchecked, '--baseline',
                     self.base)
        self.assert_exit(result, 1)
        self.assertIn('at 50 ms in out', result.stdout)


class TestNotChecked(unittest.TestCase):
    """A run without expected values finishes, but is never called a pass."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        shutil.copytree(ROOT / 'examples/composition', cls.root / 'composition')
        cls.project = cls.root / 'composition/project.json'
        cls.checked = cls.project.with_name('normal.csv')
        rows = [line.split(',') for line in cls.checked.read_text().splitlines()]
        kept = [index for index, name in enumerate(rows[0]) if not name.startswith('expect.')]
        cls.open = cls.project.with_name('open.csv')
        cls.open.write_text(''.join(','.join(row[index] for index in kept) + '\n' for row in rows))
        cls.work = cls.root / 'work'
        for stage in ('generate', 'build'):
            result = run(cls.project, '--stage', stage, '--work-dir', cls.work)
            if result.returncode:
                raise AssertionError(result.stdout)

    def replay(self, *args):
        return run(self.project, '--stage', 'replay', '--work-dir', self.work, *args)

    def assert_exit(self, result, code):
        self.assertEqual(result.returncode, code, result.stdout)

    def test_console_exit_code_and_junit(self):
        report = self.root / 'report.xml'
        for args in ((), ('--quiet',)):
            with self.subTest(args=args):
                result = self.replay('--scenario', self.open, '--junit', report, *args)
                self.assert_exit(result, 3)
                self.assertIn('NOT CHECKED', result.stdout.splitlines())
                self.assertNotIn('PASS', result.stdout)
                suite = ET.parse(report).getroot()
                self.assertEqual([suite.get(key) for key in ('tests', 'failures', 'errors', 'skipped')],
                                 ['1', '0', '0', '1'])
                self.assertIn('NOT CHECKED', suite.find('testcase/skipped').get('message'))
        # One run of all stages ends the same way.
        result = run(self.project, '--scenario', self.open, '--quiet')
        self.assert_exit(result, 3)

    def test_batch(self):
        result = self.replay('--scenario', self.checked, '--scenario', self.open)
        self.assert_exit(result, 3)
        self.assertIn(f'PASS        {self.checked}', result.stdout.splitlines())
        self.assertIn(f'NOT CHECKED {self.open}', result.stdout.splitlines())

    def test_warmup_over_the_whole_run(self):
        for warmup in ('1000', '2147483647'):
            result = self.replay('--scenario', self.checked, '--warmup-ms', warmup)
            self.assert_exit(result, 3)
            self.assertIn(f'warm-up: ticks before {warmup} ms are not judged', result.stdout)
        self.assert_exit(self.replay('--scenario', self.checked, '--warmup-ms', '1'), 0)
        result = self.replay('--scenario', self.checked, '--warmup-ms', '-1')
        self.assert_exit(result, 1)
        self.assertIn('Invalid value -1', result.stdout)


class TestVerdicts(unittest.TestCase):
    def test_native_exit_codes_need_their_verdict(self):
        from sil_replay import native_verdict

        def verdict(code, output, judged=False):
            return native_verdict(subprocess.CompletedProcess([], code, output), judged)

        self.assertEqual(verdict(3, 'trace\nNOT CHECKED\n'), 'NOT CHECKED')
        # abort() ends with code 3 on Windows, and an early exit with code 0 compared nothing.
        for code, output in ((3, 'trace\n'), (3, ''), (0, 'NOT CHECKED\n'), (0, 'trace\n'), (1, 'NOT CHECKED\n')):
            self.assertEqual(verdict(code, output), 'FAIL')
        self.assertEqual(verdict(0, 'PASS\n', judged=True), 'PASS')
        self.assertEqual(verdict(3, 'NOT CHECKED\n', judged=True), 'FAIL')

    def test_last_call_alone_cannot_prove_equivalence(self):
        from sil_baseline import compare
        column = {'kind': 'call', 'name': 'count.Remote', 'group': 'Remote', 'role': 'output',
                  'type': 'uint16', 'width': 2, 'scaling': None, 'count': None, 'status': None}
        meta = {'tick_ms': 10, 'ticks': 1, 'warmup_ms': 0, 'schedule': [], 'columns': [column], 'hashes': {}}
        for old, new, expected in ((2, 2, 'NOT CHECKED'), (1, 1, 'UNCHANGED'), (2, 1, 'CHANGED')):
            verdict, _, _ = compare('x', (meta, bytes([old, 0])), meta, bytes([new, 0]),
                                    {('call', 'count.Remote'): 0})
            self.assertEqual(verdict, expected)

    def test_refused_inputs_and_types(self):
        from sil_baseline import compare

        def column(name, role, type_name='uint16'):
            return {'kind': 'signal', 'name': name, 'group': name, 'role': role, 'type': type_name,
                    'width': 2, 'scaling': None, 'count': None, 'status': None}

        def side(*columns, tick=10):
            metadata = {'tick_ms': tick, 'ticks': 1, 'warmup_ms': 0, 'schedule': [], 'columns': list(columns),
                        'hashes': {}}
            return metadata, bytes(2 * len(columns))

        def result(old, new):
            tolerances = {('signal', column['name']): 0 for column in new[0]['columns']}
            return compare('x.silbase', old, *new, tolerances)

        inputs, output = column('a', 'input'), column('y', 'output')
        self.assertEqual(result(side(inputs, output), side(inputs, output))[0], 'UNCHANGED')
        for new, reason in ((side(inputs, column('b', 'input'), output), 'only in this run: b'),
                            (side(output), 'only in the baseline: a'),
                            (side(column('a', 'input', 'sint16'), output), 'type or scaling of input a'),
                            (side(inputs, output, tick=5), 'the tick differs')):
            verdict, lines, _ = result(side(inputs, output), new)
            self.assertEqual(verdict, 'ERROR')
            self.assertIn(reason, lines[0])
        verdict, lines, _ = result(side(inputs, output), side(inputs, column('y', 'output', 'sint16')))
        self.assertEqual(verdict, 'CHANGED')
        self.assertIn('  changed type: y: type changed from uint16 to sint16', lines)
        # Without a compared column nothing is unchanged.
        self.assertEqual(result(side(inputs), side(inputs))[0], 'NOT CHECKED')


if __name__ == '__main__':
    unittest.main()
