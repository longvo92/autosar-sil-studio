import csv
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate


ROOT = Path(__file__).resolve().parents[1]


class TestComposition(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'examples/composition', self.root / 'composition')
        self.path = self.root / 'composition/project.json'
        self.csv = self.path.with_name('normal.csv')

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def first_tick(self, **updates):
        with self.csv.open(newline='') as stream:
            row = next(csv.DictReader(stream))
        row.update(updates)
        with self.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(row))
            writer.writeheader()
            writer.writerow(row)

    def test_native_composition(self):
        generated = self.root / 'generated'
        generate(self.path, generated)
        alpha = (generated / 'components/1/Rte.h').read_text()
        beta = (generated / 'components/2/Rte.h').read_text()
        for api in ('Rte_Read_Link_Value', 'Rte_Write_Result_Value', 'Rte_Call_Local_Compute', 'Step'):
            prefix = f'#define {api} '
            alpha_alias = next(line for line in alpha.splitlines() if line.startswith(prefix))
            beta_alias = next(line for line in beta.splitlines() if line.startswith(prefix))
            self.assertNotEqual(alpha_alias, beta_alias)
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms call alpha.Local.Compute return status=0 result.out=10 state.out=12', result.stdout)
        self.assertIn('5 ms call beta.Local.Compute begin count=1 sample.in=5 state.in=10', result.stdout)
        self.assertIn('5 ms call beta.Remote.Compute return status=7\n', result.stdout)
        self.assertIn('10 ms call alpha.Local.Compute return status=1\n', result.stdout)
        self.assertIn('10 ms call alpha.Remote.Compute return status=9\n', result.stdout)
        self.assertIn('0 ms call alpha.Report.Send begin count=2 value.in=5', result.stdout)
        self.assertNotIn('0 ms call beta.', result.stdout)
        self.assertIn('20 ms expect.alphaResult=91 expected 91', result.stdout)

    def test_recorded_call_expectations(self):
        self.first_tick(**{
            'expect.in.alpha.Local.Compute.sample': 5,
            'expect.in.alpha.Local.Compute.state': 10,
            'expect.out.alpha.Local.Compute.result': 10,
            'expect.out.alpha.Local.Compute.state': 12,
            'expect.status.alpha.Local.Compute': 0,
            'expect.in.alpha.Remote.Compute.sample': 10,
            'expect.in.alpha.Remote.Compute.state': 20,
            'expect.out.alpha.Remote.Compute.result': 100,
            'expect.out.alpha.Remote.Compute.state': 30,
            'expect.status.alpha.Remote.Compute': 0,
            'expect.in.alpha.Report.Send.value': 5,
            'expect.status.alpha.Report.Send': 0,
        })
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('expect.in.alpha.Report.Send.value=5 expected 5', result.stdout)

    def test_unavailable_call_observation_fails(self):
        self.first_tick(**{'expect.in.beta.Local.Compute.sample': 0})
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL expect.in.beta.Local.Compute.sample unavailable\n', result.stdout)

    def test_failed_external_output_unavailable(self):
        self.first_tick(**{'status.alphaRemote': 7, 'expect.alphaResult': 272,
                           'expect.status.alpha.Remote.Compute': 7,
                           'expect.out.alpha.Remote.Compute.result': 222})
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expect.status.alpha.Remote.Compute=7 expected 7', result.stdout)
        self.assertIn('FAIL expect.out.alpha.Remote.Compute.result unavailable', result.stdout)

    def test_wrong_recorded_input_fails(self):
        self.first_tick(**{'expect.in.alpha.Remote.Compute.state': 99})
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expect.in.alpha.Remote.Compute.state=20 expected 99', result.stdout)

    def test_repeat_scenario_resets_instances(self):
        result = self.run_case('--scenario', str(self.csv), '--scenario', str(self.csv))
        self.assertEqual(result.returncode, 0, result.stdout)
        traces = [[line.partition(': ')[2] for line in result.stdout.splitlines()
                   if line.startswith(f'{index}: ') and ' ms ' in line]
                  for index in (1, 2)]
        self.assertGreater(len(traces[0]), 50)
        self.assertEqual(traces[0], traces[1])

    def test_invalid_connections_and_schedule(self):
        original = self.path.read_text()
        cases = [
            ('Ambiguous connector', lambda c: c['signals']['shared']['readers'].append('alpha.Link.Value')),
            ('Unresolved endpoint', lambda c: c['signals']['shared']['readers'].append('unknown.Link.Value')),
            ('Unresolved endpoints', lambda c: c['signals']['shared']['readers'].pop()),
            ('Connector direction mismatch', lambda c: c['signals']['shared'].update(writer='alpha.Link.Value')),
            ('Ambiguous symbol', lambda c: c['components']['alpha']['cs']['Report.Send'].update(api='Rte_Call_Local_Compute')),
            ('Operation signature mismatch', lambda c: c['components']['alpha']['cs']['Local.Compute']['arguments'].pop()),
            ('Ambiguous connector', lambda c: c['services']['local']['clients'].append('alpha.Local.Compute')),
            ('Duplicate schedule order', lambda c: c['schedule'][0].update(order=20)),
            ('Init events must precede', lambda c: c['schedule'][2].update(order=40)),
            ('Invalid period', lambda c: c['schedule'][0].update(period_ms=0)),
            ('Invalid value', lambda c: c['schedule'][0].update(offset_ms=-1)),
            ('Invalid manifest object', lambda c: c['components']['source'].update(pim={})),
        ]
        for error, mutate in cases:
            with self.subTest(error=error):
                cfg = json.loads(original)
                mutate(cfg)
                self.path.write_text(json.dumps(cfg))
                with self.assertRaisesRegex(ValueError, error):
                    generate(self.path, self.root / 'out')

    def test_missing_external_response(self):
        self.csv.write_text(self.csv.read_text().replace(',out.betaRemote.state', ''))
        with self.assertRaisesRegex(ValueError, 'Missing service response: out.betaRemote.state'):
            generate(self.path, self.root / 'out')

    def test_unknown_columns_are_named_with_similar_fields(self):
        self.csv.write_text(self.csv.read_text().replace(',out.betaRemote.state', ',set.betaRemote_state,expect.zzz'))
        with self.assertRaises(ValueError) as caught:
            generate(self.path, self.root / 'out')
        self.assertRegex(str(caught.exception), r'unknown fields\n  set\.betaRemote_state \(similar: out\.betaRemote\.state')
        self.assertTrue(str(caught.exception).endswith('\n  expect.zzz'))

    def test_duplicate_json_key(self):
        source = self.path.read_text().replace('"components": {', '"components": {}, "components": {')
        self.path.write_text(source)
        with self.assertRaisesRegex(ValueError, 'Duplicate manifest key components'):
            generate(self.path, self.root / 'out')

    @unittest.skipUnless(shutil.which('gcc'), 'Optional GCC toolchain is unavailable')
    def test_gcc_composition(self):
        result = self.run_case('--backend', 'gcc')
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('20 ms expect.alphaResult=91 expected 91', result.stdout)
