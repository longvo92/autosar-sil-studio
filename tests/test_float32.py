import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate, load_manifest


ROOT = Path(__file__).resolve().parents[1]


class TestFloat32(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'project.json'
        self.csv = self.root / 'normal.csv'
        self.source = self.root / 'worker.c'
        self.path.write_text(json.dumps({
            'types': {'Value': {'kind': 'alias', 'target': 'float32'}},
            'components': {'worker': {'sources': ['worker.c'], 'sr': {
                'Input.Value': {'direction': 'read', 'api': 'Rte_Read_Input_Value', 'type': 'Value'},
                'Output.Value': {'direction': 'write', 'api': 'Rte_Write_Output_Value', 'type': 'Value'},
                'Output.Status': {'direction': 'write', 'api': 'Rte_Write_Output_Status', 'type': 'uint8'}},
                'cs': {'External.Transform': {'api': 'Rte_Call_External_Transform',
                                              'arguments': [['value', 'in', 'Value'], ['response', 'out', 'Value']]}}}},
            'signals': {'input': {'readers': ['worker.Input.Value']},
                        'output': {'writer': 'worker.Output.Value', 'readers': []},
                        'status': {'writer': 'worker.Output.Status', 'readers': []}},
            'services': {'external': {'clients': ['worker.External.Transform']}},
            'schedule': [{'instance': 'worker', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}],
            'scenario': self.csv.name,
        }))
        self.source.write_text('''#include "Rte.h"
#include <math.h>

void Step(void)
{
    Value input, response = -3.25f;
    Rte_Read_Input_Value(&input);
    Std_ReturnType status = Rte_Call_External_Transform(input, &response);
    Rte_Write_Output_Value(response);
    Rte_Write_Output_Status(status);
}
''')
        self.csv.write_text('time_ms,set.input,status.external,out.external.response,expect.output,expect.status,'
                            'expect.in.worker.External.Transform.value,expect.status.worker.External.Transform\n'
                            '0,-1.25,0,0.1,0.1,0,-1.25,0\n'
                            '10,123.456,9,99.5,-3.25,9,123.456,9\n')

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_mixed_float_replay(self):
        generate(self.path, self.root / 'generated')
        # Seven columns per row: four float32 values and three uint16-encoded integers.
        self.assertEqual((self.root / 'generated/scenario-1.bin').stat().st_size, 8 + 4 * 7 + 2 * (4 * 4 + 3 * 2))
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('value.in=-1.25', result.stdout)
        self.assertIn('response.out=0.100000001', result.stdout)
        self.assertIn('10 ms expect.output=-3.25 expected -3.25', result.stdout)

    def test_float_tolerance(self):
        self.csv.write_text(self.csv.read_text().replace('0,0.1,0.1,0', '0,0.1,0.11,0'))
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expect.output=0.100000001 expected 0.109999999', result.stdout)
        policy = self.root / 'policy.json'
        policy.write_text(json.dumps({'expect.output': {'mode': 'absolute', 'tolerance': 0.02}}))
        result = self.run_case('--policy', policy)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('tolerance 0.02', result.stdout)

    def test_invalid_float_values(self):
        original = self.csv.read_text()
        for value in ('nan', 'inf', '1e40', ''):
            with self.subTest(value=value):
                self.csv.write_text(original.replace('0,-1.25,', f'0,{value},'))
                with self.assertRaisesRegex(ValueError, 'floating value|float32 value'):
                    generate(self.path, self.root / 'generated')

    def test_nonfinite_output_fails(self):
        self.source.write_text(self.source.read_text().replace('Rte_Write_Output_Value(response)', 'Rte_Write_Output_Value(INFINITY)'))
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expect.output=inf expected', result.stdout)

    def test_arxml_float_type_and_initial_value(self):
        fixture = self.root / 'arxml'
        shutil.copytree(ROOT / 'examples/arxml', fixture)
        types = fixture / 'types.arxml'
        types.write_text(types.read_text().replace('<BASE-TYPE-SIZE>16</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE',
                                                   '<BASE-TYPE-SIZE>32</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>IEEE754'))
        composition = fixture / 'compositions.arxml'
        composition.write_text(composition.read_text().replace('<VALUE>0</VALUE>', '<VALUE>-0.5</VALUE>'))
        manifest = load_manifest(fixture / 'project.json')
        self.assertEqual(manifest['types']['WordValue'], {'kind': 'alias', 'target': 'float32'})
        self.assertEqual(manifest['signals']['Output_Value']['initial'], -0.5)
