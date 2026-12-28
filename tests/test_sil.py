import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sil import main
from sil_build import find_cmake, find_ctest
from sil_codegen import generate

ROOT = Path(__file__).resolve().parents[1]


class TestSil(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'examples/demo', self.root / 'demo')
        self.path = self.root / 'demo/project.json'
        self.csv = self.path.with_name('normal.csv')

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *args],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def test_replay(self):
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('20 ms expect.result=18', result.stdout)

    def test_mismatch(self):
        self.csv.write_text(self.csv.read_text().replace(',17', ',99'))
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expected 99', result.stdout)

    def test_bad_connection(self):
        cfg = json.loads(self.path.read_text())
        cfg['bindings']['Rte_Read_Input_Value'][1] = 'missing'
        self.path.write_text(json.dumps(cfg))
        with self.assertRaisesRegex(ValueError, 'Unresolved'):
            generate(self.path, self.root / 'out')

    def test_missing_tick(self):
        self.csv.write_text(self.csv.read_text().replace('10,7', '11,7'))
        with self.assertRaisesRegex(ValueError, 'full tick'):
            generate(self.path, self.root / 'out')

    def test_project_path_that_is_not_resolved(self):
        # The same happens with a junction, or a Windows short name such as RUNNER~1.
        generate(self.path.parent / '..' / 'demo' / self.path.name, self.root / 'out')

    def test_missing_stub(self):
        self.csv.write_text(self.csv.read_text().replace(',status.bias', ''))
        with self.assertRaisesRegex(ValueError, 'Missing service'):
            generate(self.path, self.root / 'out')

    def test_missing_expected_column(self):
        self.csv.write_text(self.csv.read_text().replace(',expect.result', ''))
        with self.assertRaisesRegex(ValueError, 'Missing expected output'):
            generate(self.path, self.root / 'out')

    def test_missing_expected_value(self):
        self.csv.write_text(self.csv.read_text().replace(',17\n', ',\n'))
        with self.assertRaisesRegex(ValueError, 'Invalid value'):
            generate(self.path, self.root / 'out')

    def test_missing_service_value(self):
        self.csv.write_text(self.csv.read_text().replace('20,9,2,1,18', '20,9,,1,18'))
        with self.assertRaisesRegex(ValueError, 'Invalid value'):
            generate(self.path, self.root / 'out')

    def make_batch_fixture(self):
        # Modify only the temporary copy of the synthetic demo.
        cfg = json.loads(self.path.read_text())
        cfg['cells'].update(counter=0, observed_bias=0)
        cfg['bindings']['Rte_Write_Counter_Value'] = ['write', 'counter']
        cfg['bindings']['Rte_Write_ObservedBias_Value'] = ['write', 'observed_bias']
        self.path.write_text(json.dumps(cfg))
        consumer = self.path.with_name('consumer.c')
        source = consumer.read_text().replace('bias = 0;', 'bias = 1234;')
        source = source.replace('    Rte_Read_Link_Value',
                                '    static uint16 counter = 0;\n'
                                '    Rte_Write_Counter_Value(++counter);\n'
                                '    Rte_Read_Link_Value')
        source = source.replace('    Rte_Write_Output_Value',
                                '    Rte_Write_ObservedBias_Value(bias);\n'
                                '    Rte_Write_Output_Value')
        consumer.write_text(source)
        self.csv.write_text(
            'time_ms,set.sample,out.bias,status.bias,expect.result,expect.counter,expect.observed_bias\n'
            '0,5,3,0,13,1,3\n'
            '10,7,2,0,13,1,3\n'
            '20,9,2,1,18,2,1234\n'
            '30,8,1,0,18,2,1234\n'
            '40,8,1,0,17,3,1\n')
        alternate = self.path.with_name('alternate.csv')
        alternate.write_text(
            'time_ms,expect.counter,status.bias,expect.result,out.bias,expect.observed_bias\n'
            '0,1,1,0,450,1234\n'
            '10,1,0,0,455,1234\n'
            '20,2,0,65535,65535,65535\n')
        return alternate

    def test_generated_source_independent_of_scenario(self):
        alternate = self.make_batch_fixture()
        first, second = self.root / 'first', self.root / 'second'
        generate(self.path, first, [self.csv])
        generate(self.path, second, [alternate])
        for filename in ('main.c', 'Rte.h', 'CMakeLists.txt'):
            self.assertEqual((first / filename).read_bytes(), (second / filename).read_bytes())
        # Header, column IDs, and two-byte field values (no repeated timestamps).
        self.assertEqual((first / 'scenario-1.bin').stat().st_size, 8 + 4 * 6 + 2 * 6 * 5)
        self.assertEqual((second / 'scenario-1.bin').stat().st_size, 8 + 4 * 5 + 2 * 5 * 3)

    def test_runtime_names_do_not_collide_with_runnables(self):
        cfg = json.loads(self.path.read_text())
        for task, source_name, new_name in ((0, 'producer.c', 'sil_replay_dispatch'),
                                             (1, 'consumer.c', 'sil_replay__time_ms')):
            source = self.path.with_name(source_name)
            source.write_text(source.read_text().replace(cfg['schedule'][task][0], new_name))
            cfg['schedule'][task][0] = new_name
        self.path.write_text(json.dumps(cfg))
        result = self.run_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('40 ms expect.result=17 expected 17', result.stdout)

    def test_batch_rejects_invalid_later_scenario_before_build(self):
        alternate = self.make_batch_fixture()
        alternate.write_text(alternate.read_text().replace('status.bias', 'unknown'))
        with patch('sys.argv', ['sil.py', str(self.path), '--scenario', str(self.csv),
                                '--scenario', str(alternate)]), patch('sil.subprocess.run') as run:
            with self.assertRaisesRegex(ValueError, 'alternate.csv: Unknown field'):
                main()
            run.assert_not_called()

    def test_truncated_dataset_fails_native_replay(self):
        generated = self.root / 'generated'
        generate(self.path, generated)
        for command in ([find_cmake(), '-S', '.', '-B', 'build'],
                        [find_cmake(), '--build', 'build', '--config', 'Debug']):
            result = subprocess.run(command, cwd=generated, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            self.assertEqual(result.returncode, 0, result.stdout)
        dataset = generated / 'scenario-1.bin'
        dataset.write_bytes(dataset.read_bytes()[:-1])
        result = subprocess.run([find_ctest(), '--test-dir', 'build', '-C', 'Debug', '-V'],
                                cwd=generated, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn('FAIL invalid replay dataset', result.stdout)

    def run_batch(self, scenarios, should_pass=True):
        commands = []
        outputs = []
        real_run = subprocess.run
        # Resolve before patching subprocess.run, which the Visual Studio lookup also uses.
        cmake, ctest = find_cmake(), find_ctest()
        # The same for the name of the system, which Python asks a command for when Windows does not answer; it is kept.
        platform.uname()

        def capture(command, **kwargs):
            commands.append(command)
            # Collect output even when CTest returns a nonzero exit code.
            should_check = kwargs.pop('check', False)
            result = real_run(command, **kwargs, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
            outputs.append(result.stdout)
            if should_check:
                result.check_returncode()
            return result

        args = ['sil.py', str(self.path)]
        for scenario in scenarios:
            args.extend(['--scenario', str(scenario)])
        with patch('sys.argv', args), patch('sil.subprocess.run', side_effect=capture):
            if should_pass:
                try:
                    main()
                except subprocess.CalledProcessError as exc:
                    self.fail(f'{exc}\n{"".join(outputs)}')
            else:
                with self.assertRaises(subprocess.CalledProcessError) as raised:
                    main()
                self.assertEqual(raised.exception.cmd[0], ctest, ''.join(outputs))
        self.assertEqual(sum(cmd[:2] == [cmake, '--build'] for cmd in commands), 1)
        self.assertEqual(sum(cmd[0] == ctest for cmd in commands), 1)
        return outputs[-1]

    def test_batch_replay_a_b_a(self):
        alternate = self.make_batch_fixture()
        output = self.run_batch([self.csv, alternate, self.csv])
        traces = [[line.partition(': ')[2] for line in output.splitlines()
                   if line.startswith(f'{index}: ') and ' ms expect.' in line]
                  for index in (1, 2, 3)]
        self.assertEqual([len(trace) for trace in traces], [15, 9, 15], output)
        self.assertEqual(traces[0], traces[2])
        self.assertIn('20 ms expect.observed_bias=1234 expected 1234', traces[0])
        self.assertIn('0 ms expect.counter=1 expected 1', traces[1])
        self.assertIn('0 ms expect.observed_bias=1234 expected 1234', traces[1])
        self.assertIn('20 ms expect.result=65535 expected 65535', traces[1])

    def test_batch_mismatch_continues_and_fails(self):
        alternate = self.make_batch_fixture()
        alternate.write_text(alternate.read_text().replace('20,2,0,65535,', '20,2,0,99,'))
        output = self.run_batch([self.csv, alternate, self.csv], should_pass=False)
        self.assertIn('2: 20 ms expect.result=65535 expected 99', output)
        self.assertIn('1: PASS', output)
        self.assertIn('3: PASS', output)

    @unittest.skipUnless(shutil.which('gcc'), 'Optional GCC toolchain is unavailable')
    def test_gcc_batch_replay(self):
        alternate = self.make_batch_fixture()
        result = self.run_case('--backend', 'gcc', '--scenario', str(self.csv),
                               '--scenario', str(alternate), '--scenario', str(self.csv))
        self.assertEqual(result.returncode, 0, result.stdout)
        first, second, third, remainder = result.stdout.split('PASS\n')
        self.assertEqual(first.strip(), third.strip())
        self.assertIn('0 ms expect.observed_bias=1234 expected 1234', second)
        self.assertEqual(remainder.strip(), '')
