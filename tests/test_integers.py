import csv
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate
from sil_build import replay_fields


ROOT = Path(__file__).resolve().parents[1]
HAVE_CAN = importlib.util.find_spec('can') is not None
LIMITS = {'sint8': (-128, 127), 'sint16': (-32768, 32767), 'sint32': (-2147483648, 2147483647),
          'uint32': (0, 4294967295)}
MEMBERS = {'small': 'sint8', 'medium': 'sint16', 'large': 'sint32', 'counter': 'uint32', 'word': 'uint16'}
LOW = {'small': -128, 'medium': -32768, 'large': -2147483648, 'counter': 0, 'word': 0}
HIGH = {'small': 127, 'medium': 32767, 'large': 2147483647, 'counter': 4294967295, 'word': 65535}
CALL = 'worker.External.Transform'


class TestIntegers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'project.json'
        self.csv = self.root / 'normal.csv'
        self.source = self.root / 'worker.c'

    def write_project(self, types, sr, signals, body, cs=None, services=None):
        self.path.write_text(json.dumps({
            'types': types,
            'components': {'worker': {'sources': ['worker.c'], 'sr': sr, 'cs': cs or {}}},
            'signals': signals, 'services': services or {},
            'schedule': [{'instance': 'worker', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}],
            'scenario': self.csv.name,
        }))
        self.source.write_text('#include "Rte.h"\n\nvoid Step(void)\n{\n' + body + '}\n')

    def write_rows(self, rows):
        with self.csv.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=['time_ms', *rows[0]])
            writer.writeheader()
            writer.writerows({'time_ms': index * 10, **row} for index, row in enumerate(rows))

    def frame_project(self):
        """S/R and C/S traffic with every integer type inside a record, plus a fixed array."""
        self.write_project(
            {'Frame': {'kind': 'record', 'fields': list(map(list, MEMBERS.items()))},
             'Pair': {'kind': 'array', 'element': 'sint16', 'length': 2}},
            {'Input.Frame': {'direction': 'read', 'api': 'Rte_Read_Input_Frame', 'type': 'Frame'},
             'Output.Frame': {'direction': 'write', 'api': 'Rte_Write_Output_Frame', 'type': 'Frame'},
             'Output.Pair': {'direction': 'write', 'api': 'Rte_Write_Output_Pair', 'type': 'Pair'}},
            {'input': {'readers': ['worker.Input.Frame']},
             'output': {'writer': 'worker.Output.Frame', 'readers': []},
             'pair': {'writer': 'worker.Output.Pair', 'readers': []}},
            '    Frame input, response = {0};\n'
            '    Pair pair = {0};\n'
            '    Rte_Read_Input_Frame(&input);\n'
            '    Rte_Call_External_Transform(&input, input.large, &response, &pair);\n'
            '    Rte_Write_Output_Frame(&response);\n'
            '    Rte_Write_Output_Pair((const Pair *)&pair);\n',
            {'External.Transform': {'api': 'Rte_Call_External_Transform',
                                    'arguments': [['sample', 'in', 'Frame'], ['level', 'in', 'sint32'],
                                                  ['response', 'out', 'Frame'], ['pair', 'out', 'Pair']]}},
            {'external': {'clients': [CALL]}})

    @staticmethod
    def frame_row(sample, response):
        pair = [response['medium'], sample['medium']]
        row = {'status.external': 0, f'expect.in.{CALL}.level': sample['large']}
        for member in MEMBERS:
            row[f'set.input.{member}'] = row[f'expect.in.{CALL}.sample.{member}'] = sample[member]
            row[f'out.external.response.{member}'] = response[member]
            row[f'expect.out.{CALL}.response.{member}'] = row[f'expect.output.{member}'] = response[member]
        for index, value in enumerate(pair):
            row[f'out.external.pair[{index}]'] = row[f'expect.pair[{index}]'] = value
            row[f'expect.out.{CALL}.pair[{index}]'] = value
        return row

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_limits_through_sr_and_cs(self):
        self.frame_project()
        rows = [self.frame_row(LOW, HIGH), self.frame_row(HIGH, LOW)]
        self.write_rows(rows)
        generate(self.path, self.root / 'generated')
        # Two bytes for 8- and 16-bit columns, four for 32-bit ones.
        wide = sum(2 if any(name in column for name in ('.large', '.counter', '.level')) else 0 for column in rows[0])
        self.assertEqual((self.root / 'generated/scenario-1.bin').stat().st_size,
                         8 + 4 * len(rows[0]) + 2 * (2 * len(rows[0]) + wide))
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        for text in (f'0 ms call {CALL} begin count=1 sample.small.in=-128 sample.medium.in=-32768 '
                     'sample.large.in=-2147483648 sample.counter.in=0 sample.word.in=0 level.in=-2147483648',
                     f'0 ms call {CALL} return status=0 response.small.out=127 response.medium.out=32767 '
                     'response.large.out=2147483647 response.counter.out=4294967295 response.word.out=65535 '
                     'pair[0].out=32767 pair[1].out=-32768',
                     '0 ms expect.output.counter=4294967295 expected 4294967295',
                     '10 ms expect.output.small=-128 expected -128',
                     '10 ms expect.output.large=-2147483648 expected -2147483648',
                     '10 ms expect.pair[0]=-32768 expected -32768'):
            self.assertIn(text, result.stdout)
        self.assertNotRegex(result.stdout, r'warning C\d+')

    def test_initial_values_at_limits(self):
        sr, signals, body, row = {}, {}, '', {}
        for type_name, limits in LIMITS.items():
            for bound, value in zip(('Low', 'High'), limits):
                key = f'{type_name}{bound}'
                sr[f'In{key}.Value'] = {'direction': 'read', 'api': f'Rte_Read_In{key}_Value', 'type': type_name}
                sr[f'Out{key}.Value'] = {'direction': 'write', 'api': f'Rte_Write_Out{key}_Value', 'type': type_name}
                signals[f'in{key}'] = {'readers': [f'worker.In{key}.Value'], 'initial': value}
                signals[f'out{key}'] = {'writer': f'worker.Out{key}.Value', 'readers': []}
                body += (f'    {type_name} value{key} = 1;\n'
                         f'    Rte_Read_In{key}_Value(&value{key});\n'
                         f'    Rte_Write_Out{key}_Value(value{key});\n')
                row[f'expect.out{key}'] = value
        sr['Frame.Value'] = {'direction': 'read', 'api': 'Rte_Read_Frame_Value', 'type': 'Frame'}
        signals['frame'] = {'readers': ['worker.Frame.Value'], 'initial': LOW}
        row.update({f'expect.frame.{member}': value for member, value in LOW.items()})
        self.write_project({'Frame': {'kind': 'record', 'fields': list(map(list, MEMBERS.items()))}},
                           sr, signals, body)
        self.write_rows([row])
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms expect.outsint32Low=-2147483648 expected -2147483648', result.stdout)
        self.assertIn('0 ms expect.outuint32High=4294967295 expected 4294967295', result.stdout)
        self.assertNotRegex(result.stdout, r'warning C\d+')

    def test_wrong_negative_value_fails(self):
        self.frame_project()
        row = self.frame_row(HIGH, LOW)
        row['expect.output.small'] = -127
        self.write_rows([row])
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('0 ms expect.output.small=-128 expected -127', result.stdout)

    def test_signed_tolerance_across_zero(self):
        self.frame_project()
        row = self.frame_row(LOW, {**HIGH, 'medium': 2})
        row.update({'expect.output.medium': -3, 'expect.output.large': -2147483648})
        self.write_rows([row])
        policy = self.root / 'policy.json'
        tolerances = {'expect.output.medium': {'mode': 'absolute', 'tolerance': 5},
                      'expect.output.large': {'mode': 'absolute', 'tolerance': 4294967295}}
        policy.write_text(json.dumps(tolerances))
        result = self.run_case('--policy', policy)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms expect.output.medium=2 expected -3 tolerance 5', result.stdout)
        self.assertIn('expect.output.large=2147483647 expected -2147483648 tolerance 4294967295', result.stdout)
        row['expect.output.medium'] = -4
        self.write_rows([row])
        result = self.run_case('--policy', policy)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('0 ms expect.output.medium=2 expected -4 tolerance 5', result.stdout)
        tolerances['expect.output.medium']['tolerance'] = 65536
        policy.write_text(json.dumps(tolerances))
        result = self.run_case('--policy', policy)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid value 65536', result.stdout)

    def test_rejected_inputs(self):
        self.frame_project()
        for column, value in (('small', '-129'), ('medium', '32768'), ('counter', '4294967296'),
                              ('word', '-1'), ('large', '1.5'), ('large', '+5')):
            with self.subTest(column=column, value=value):
                row = self.frame_row(LOW, HIGH)
                row[f'set.input.{column}'] = value
                self.write_rows([row])
                with self.assertRaisesRegex(ValueError, 'Invalid value ' + value.replace('+', r'\+')):
                    generate(self.path, self.root / 'generated')

    def test_new_type_names_are_reserved(self):
        for name in LIMITS:
            with self.subTest(name=name):
                self.write_project({name: {'kind': 'alias', 'target': 'uint16'}},
                                   {'Out.Value': {'direction': 'write', 'api': 'Rte_Write_Out_Value'}},
                                   {'out': {'writer': 'worker.Out.Value', 'readers': []}}, '')
                self.write_rows([{'expect.out': 0}])
                with self.assertRaisesRegex(ValueError, f'Reserved type name {name}'):
                    generate(self.path, self.root / 'generated')

    def output_project(self, outputs):
        self.write_project(
            {}, {f'{name}.Value': {'direction': 'write', 'api': f'Rte_Write_{name}_Value', 'type': type_name}
                 for name, type_name in outputs.items()},
            {name: {'writer': f'worker.{name}.Value', 'readers': []} for name in outputs}, '')
        self.write_rows([{f'expect.{name}': 0 for name in outputs}])

    def test_uint32_needs_no_float_assertion(self):
        self.output_project({'count': 'uint32'})
        generate(self.path, self.root / 'generated')
        self.assertNotIn('float32 requires', (self.root / 'generated/main.c').read_text())

    @unittest.skipUnless(HAVE_CAN, 'Optional python-can package is unavailable')
    def test_blf_rejects_signed_and_wide_columns(self):
        self.output_project({'delta': 'sint8', 'count': 'uint32'})
        (self.root / 'synthetic.blf').write_bytes(b'')
        mapping = self.root / 'blf.json'
        for column in ('expect.delta', 'expect.count'):
            with self.subTest(column=column):
                mapping.write_text(json.dumps({'blf': 'synthetic.blf', 'rows': 1,
                                               'columns': {column: {'id': 1, 'start_bit': 0, 'length': 8}}}))
                with self.assertRaisesRegex(ValueError, f'up to 16 bits only: {column}'):
                    generate(self.path, self.root / 'generated', [mapping])

    def test_saved_field_without_minimum_loads(self):
        saved = {'storage': 'cell', 'limit': 65535, 'required': False, 'available': None, 'width': 2}
        fields = replay_fields({'fields': [['set.word', saved],
                                           ['set.real', {**saved, 'limit': None, 'width': 4}]]})
        word, real = fields['set.word'], fields['set.real']
        self.assertEqual((word.minimum, word.signed, word.is_float, word.row_code), (0, False, False, 'H'))
        self.assertEqual((real.signed, real.is_float, real.row_code), (False, True, 'f'))


if __name__ == '__main__':
    unittest.main()
