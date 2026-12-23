import contextlib
import csv
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from sil_codegen import generate
from sil_build import hash_data
from sil_replay import JunitReport, replay_direct


ROOT = Path(__file__).resolve().parents[1]
BODY = '''#include "Rte.h"

void Step(void)
{
    uint16 speed = 0, result = 100;
    Pair cfg = {0}, data = {50, 60};
    Rte_Read_In_Value(&speed);
    Rte_Read_Cfg_Pair(&cfg);
    (void)Rte_Call_Dem_Set(speed, &result);
    (void)Rte_Call_NvM_Read(&data);
    Rte_Write_Out_Sum((uint16)(speed + cfg[0] + cfg[1] + result + data[0]));
}
'''
# 7 + 3 + 4 + 5 + 8 = 27
HELD = {'expect.sum': 27}
PARTLY = {'set.cfg[1]': 4, 'status.dem': 0, 'out.nvm.data[1]': 9, 'expect.sum': 27}
FULL = {'set.speed': 7, 'set.cfg[0]': 3, 'set.cfg[1]': 4, 'status.dem': 0, 'out.dem.result': 5, 'status.nvm': 0,
        'out.nvm.data[0]': 8, 'out.nvm.data[1]': 9, 'expect.sum': 27}
HELD_LINES = ['unconnected input speed', 'input speed held at 7', 'input cfg held at [3, 4]',
              'unconnected operation dem', 'operation dem answers status=0 out.result=5',
              'operation nvm answers status=0 out.data[0]=8 out.data[1]=9']
PARTLY_LINES = ['unconnected input speed', 'input speed held at 7', 'input cfg[0] held at 3',
                'unconnected operation dem', 'operation dem answers out.result=5',
                'operation nvm answers status=0 out.data[0]=8']
FULL_LINES = ['unconnected input speed', 'unconnected operation dem']


def block(scenario, lines):
    return '\n'.join([f'Assumptions for {scenario.resolve()}', *(f'  {line}' for line in lines)]) + '\n'


def assumption_properties(testcase):
    return [item.get('value') for item in testcase.findall('properties/property') if item.get('name') == 'assumption']


class TestAssumptions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / 'project.json'
        self.source = self.root / 'worker.c'
        self.source.write_text(BODY)
        self.cfg = {
            'types': {'Pair': {'kind': 'array', 'element': 'uint16', 'length': 2}},
            'components': {'worker': {
                'sources': ['worker.c'],
                'sr': {'In.Value': {'direction': 'read', 'api': 'Rte_Read_In_Value'},
                       'Cfg.Pair': {'direction': 'read', 'api': 'Rte_Read_Cfg_Pair', 'type': 'Pair'},
                       'Out.Sum': {'direction': 'write', 'api': 'Rte_Write_Out_Sum'}},
                'cs': {'Dem.Set': {'api': 'Rte_Call_Dem_Set', 'arguments': [['event', 'in'], ['result', 'out']]},
                       'NvM.Read': {'api': 'Rte_Call_NvM_Read', 'arguments': [['data', 'out', 'Pair']]}}}},
            'signals': {'speed': {'readers': ['worker.In.Value'], 'initial': 7, 'unconnected': True},
                        'cfg': {'readers': ['worker.Cfg.Pair'], 'initial': [3, 4]},
                        'sum': {'writer': 'worker.Out.Sum', 'readers': []}},
            'services': {'dem': {'clients': ['worker.Dem.Set'], 'unconnected': True,
                                 'default': {'status': 0, 'out': {'result': 5}}},
                         'nvm': {'clients': ['worker.NvM.Read'],
                                 'default': {'status': 0, 'out': {'data': [8, 9]}}}},
            'schedule': [{'instance': 'worker', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}],
        }
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.cfg))

    def scenario(self, name, *rows):
        path = self.root / f'{name}.csv'
        with path.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=['time_ms', *rows[0]])
            writer.writeheader()
            writer.writerows({'time_ms': index * 10, **row} for index, row in enumerate(rows))
        return path

    def run_case(self, *args, project=None):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project or self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def run_scenario(self, row, *args):
        return self.run_case('--scenario', self.scenario('normal', row), *args)

    def test_default_response_replaces_service_columns(self):
        # A failing NvM read keeps the caller's 50; a column overrides only its own field.
        for columns, total in (({}, 27), ({'status.nvm': 1}, 69), ({'out.dem.result': 6}, 28),
                               ({'out.nvm.data[0]': 10}, 29)):
            with self.subTest(columns=columns):
                result = self.run_scenario({**columns, 'expect.sum': total})
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn(f'0 ms expect.sum={total} expected {total}', result.stdout)

    def test_service_without_default_needs_its_columns(self):
        del self.cfg['services']['dem']['default']
        self.save()
        for row in (HELD, {'status.dem': 0, 'expect.sum': 27}):
            with self.subTest(row=row):
                result = self.run_scenario(row)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Missing service response', result.stdout)
        result = self.run_scenario({'status.dem': 0, 'out.dem.result': 5, 'expect.sum': 27})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('  unconnected operation dem\n  operation nvm answers', result.stdout)

    def test_invalid_default_response(self):
        scenario = self.scenario('normal', HELD)
        for default, error in (
                ({'status': 256, 'out': {'result': 5}}, 'Invalid value 256'),
                ({'out': {'result': 5}}, 'Invalid manifest object'),
                ({'status': 0}, 'every OUT and INOUT argument'),
                ({'status': 0, 'out': {'result': 5, 'event': 1}}, 'every OUT and INOUT argument'),
                ({'status': 0, 'out': {'result': 65536}}, 'Invalid value 65536')):
            with self.subTest(default=default):
                self.cfg['services']['dem']['default'] = default
                self.save()
                with self.assertRaisesRegex(ValueError, error):
                    generate(self.path, self.root / 'generated', [scenario])
        self.cfg['services']['dem']['default'] = {'status': 0, 'out': {'result': 5}}
        self.cfg['services']['nvm']['default']['out']['data'] = [8]
        self.save()
        with self.assertRaisesRegex(ValueError, 'Invalid initializer for Pair'):
            generate(self.path, self.root / 'generated', [scenario])

    def test_typed_default_response_and_partly_set_record(self):
        self.source.write_text('#include "Rte.h"\n\nvoid Step(void)\n{\n    Mix in, out;\n    Rte_Read_In_Value(&in);\n'
                               '    (void)Rte_Call_Cal_Get(&out);\n    out.low += in.low;\n'
                               '    Rte_Write_Out_Value(&out);\n}\n')
        self.cfg.update({
            'types': {'Mix': {'kind': 'record', 'fields': [['ratio', 'float32'], ['low', 'sint32'], ['on', 'boolean']]}},
            'components': {'worker': {
                'sources': ['worker.c'],
                'sr': {'In.Value': {'direction': 'read', 'api': 'Rte_Read_In_Value', 'type': 'Mix'},
                       'Out.Value': {'direction': 'write', 'api': 'Rte_Write_Out_Value', 'type': 'Mix'}},
                'cs': {'Cal.Get': {'api': 'Rte_Call_Cal_Get', 'arguments': [['data', 'out', 'Mix']]}}}},
            'signals': {'mix': {'readers': ['worker.In.Value'], 'initial': {'ratio': 0, 'low': 1, 'on': 0}},
                        'result': {'writer': 'worker.Out.Value', 'readers': []}},
            'services': {'cal': {'clients': ['worker.Cal.Get'], 'default': {
                'status': 0, 'out': {'data': {'ratio': 0.1, 'low': -2147483648, 'on': 1}}}}}})
        self.save()
        result = self.run_scenario({'set.mix.low': 2, 'expect.result.ratio': 0.1,
                                    'expect.result.low': -2147483646, 'expect.result.on': 1})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotRegex(result.stdout, r'warning C\d+')
        self.assertIn('  input mix.ratio held at 0\n  input mix.on held at 0\n'
                      '  operation cal answers status=0 out.data.ratio=0.100000001 '
                      'out.data.low=-2147483648 out.data.on=1\n', result.stdout)

    def test_metadata_only_for_open_ends(self):
        composition = self.root / 'composition'
        shutil.copytree(ROOT / 'examples/composition', composition)
        path = composition / 'project.json'
        original = path.read_text()
        for section, name, update, error in (
                ('services', 'local', {'default': {'status': 0}}, 'service with a server'),
                ('services', 'local', {'unconnected': True}, 'Unconnected entry local has a server'),
                ('signals', 'shared', {'unconnected': False}, 'Unconnected entry shared has a writer'),
                ('signals', 'sample', {'unconnected': 'yes'}, 'Invalid unconnected flag for sample')):
            with self.subTest(error=error):
                cfg = json.loads(original)
                cfg[section][name].update(update)
                path.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError, error):
                    generate(path, self.root / 'generated')

    def test_assumptions_in_output_and_junit(self):
        cases = [('held', HELD, HELD_LINES), ('partly', PARTLY, PARTLY_LINES), ('full', FULL, FULL_LINES)]
        args, scenarios = [], []
        for name, row, lines in cases:
            scenarios.append(self.scenario(name, row))
            args += ['--scenario', scenarios[-1]]
        report = self.root / 'results.xml'
        result = self.run_case(*args, '--junit', report)
        self.assertEqual(result.returncode, 0, result.stdout)
        for scenario, (_, _, lines) in zip(scenarios, cases):
            self.assertIn(block(scenario, lines), result.stdout)
        testcases = ET.parse(report).getroot().findall('.//testcase')
        self.assertEqual([assumption_properties(case) for case in testcases], [lines for _, _, lines in cases])

    def test_assumptions_do_not_change_the_verdict(self):
        report = self.root / 'results.xml'
        result = self.run_scenario({'expect.sum': 1}, '--junit', report)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('input speed held at 7', result.stdout)
        testcase = ET.parse(report).getroot().find('.//testcase')
        self.assertEqual(assumption_properties(testcase), HELD_LINES)

    def test_no_block_without_assumptions(self):
        del self.cfg['signals']['speed']['unconnected'], self.cfg['services']['dem']['unconnected']
        self.save()
        report = self.root / 'results.xml'
        result = self.run_scenario(FULL, '--junit', report)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('Assumptions', result.stdout)
        self.assertEqual(assumption_properties(ET.parse(report).getroot().find('.//testcase')), [])
        result = self.run_case(project=ROOT / 'examples/demo/project.json')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('Assumptions', result.stdout)

    def test_direct_replay_reports_assumptions(self):
        # The dataset name is the only argument, so Python can stand in for a native executable.
        (self.root / 'scenario-1.bin').write_text("print('native trace')\n")
        report = JunitReport(self.root / 'results.xml')
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            failure = replay_direct(sys.executable, self.root, [Path('normal.csv')], report,
                                    assumptions=[HELD_LINES])
        self.assertIsNone(failure)
        expected = '\n'.join(['Assumptions for normal.csv', *(f'  {line}' for line in HELD_LINES), 'native trace'])
        self.assertIn(expected, output.getvalue())
        testcase = ET.parse(report.path).getroot().find('testcase')
        self.assertEqual(assumption_properties(testcase), HELD_LINES)

    @unittest.skipUnless(shutil.which('gcc'), 'Optional GCC compiler is unavailable')
    def test_gcc_default_responses_and_assumptions(self):
        report = self.root / 'results.xml'
        result = self.run_scenario(HELD, '--backend', 'gcc', '--junit', report)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('input cfg held at [3, 4]', result.stdout)
        self.assertEqual(assumption_properties(ET.parse(report).getroot().find('testcase')), HELD_LINES)

    def test_work_directory_without_metadata_replays(self):
        work = self.root / 'work'
        scenario = self.scenario('normal', HELD)
        result = self.run_case('--stage', 'generate', '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)
        # Rewrite the state as an earlier version stored it, with the identifier over the fields it had.
        state = json.loads((work / 'generation.json').read_text())
        current = state.pop('id')
        self.assertTrue(state.pop('assumptions'))
        state['id'] = hash_data(state)
        (work / f'g-{current[:24]}').rename(work / f'g-{state["id"][:24]}')
        (work / 'generation.json').write_text(json.dumps(state))
        for args in (('--stage', 'build'), ('--stage', 'replay', '--scenario', scenario)):
            result = self.run_case(*args, '--work-dir', work)
            self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms expect.sum=27 expected 27', result.stdout)
        self.assertNotIn('Assumptions', result.stdout)


if __name__ == '__main__':
    unittest.main()
