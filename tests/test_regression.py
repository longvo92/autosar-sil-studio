import csv
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

from sil_codegen import generate
from sil_build import cache_key


ROOT = Path(__file__).resolve().parents[1]
HAVE_CAN = importlib.util.find_spec('can') is not None
HAVE_LLVM = all(shutil.which(tool) for tool in ('clang', 'llvm-profdata', 'llvm-cov'))


class TestRegression(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'examples/demo', self.root / 'demo')
        self.path = self.root / 'demo/project.json'
        self.csv = self.path.with_name('normal.csv')

    def run_case(self, *args, project=True):
        command = [sys.executable, str(ROOT / 'sil.py')]
        if project:
            command.append(str(self.path))
        return subprocess.run([*command, *map(str, args)], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)

    def assert_pass(self, result):
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_separate_stages_and_stale_inputs(self):
        work = self.root / 'work'
        scenario = self.csv.read_text()
        self.csv.unlink()
        self.assert_pass(self.run_case('--stage', 'generate', '--work-dir', work))
        self.assertFalse((work / 'build.json').exists())
        result = self.run_case('--stage', 'build', '--work-dir', work, project=False)
        self.assert_pass(result)
        self.assertNotIn(' ms expect.', result.stdout)
        self.csv.write_text(scenario)
        report = self.root / 'report.xml'
        result = self.run_case('--stage', 'replay', '--work-dir', work, '--junit', report, project=False)
        self.assert_pass(result)
        self.assertNotIn('Building for:', result.stdout)
        suite = ET.parse(report).getroot()
        self.assertEqual(suite.get('tests'), '1')
        self.assertEqual(suite.get('failures'), '0')
        self.assertEqual(suite.find('.//property[@name="scenario"]').get('value'), str(self.csv.resolve()))
        self.path.with_name('producer.c').write_text(self.path.with_name('producer.c').read_text() + '\n/* change */\n')
        result = self.run_case('--stage', 'replay', '--work-dir', work, '--junit', report, project=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Project inputs changed', result.stdout)
        self.assertEqual(ET.parse(report).getroot().get('errors'), '1')

    def test_cache_reuses_binary_and_invalidates_inputs(self):
        cache = self.root / 'cache'
        header = self.root / 'config.h'
        header.write_text('#define MULTIPLIER 2u\n')
        producer = self.path.with_name('producer.c')
        producer.write_text(producer.read_text().replace('#include "Rte.h"', '#include "Rte.h"\n#include "../config.h"')
                            .replace('* 2u', '* MULTIPLIER'))
        result = self.run_case('--cache-dir', cache)
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)
        alternate = self.path.with_name('alternate.csv')
        alternate.write_text(self.csv.read_text().replace('40,8,1,0,17', '40,9,1,0,19'))
        result = self.run_case('--cache-dir', cache, '--scenario', alternate)
        self.assert_pass(result)
        self.assertIn('Build cache hit', result.stdout)
        self.assertIn('40 ms expect.result=19 expected 19', result.stdout)
        self.assertNotIn('Generating Code...', result.stdout)
        header.write_text(header.read_text() + '/* header changed */\n')
        result = self.run_case('--cache-dir', cache)
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)
        producer.write_text(producer.read_text() + '/* source changed */\n')
        result = self.run_case('--cache-dir', cache)
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)
        cfg = json.loads(self.path.read_text())
        cfg['cells']['result'] = 1
        self.path.write_text(json.dumps(cfg))
        result = self.run_case('--cache-dir', cache)
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)
        result = self.run_case('--cache-dir', cache, '--cflag=-DSIL_TEST_FLAG=1')
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)
        self.assertEqual(len(list(cache.glob('*.zip'))), 5)
        result = self.run_case('--cache-dir', cache, '--cflag=-DSIL_TEST_FLAG=1')
        self.assert_pass(result)
        self.assertIn('Build cache hit', result.stdout)
        key = next(line.split()[-1] for line in result.stdout.splitlines() if line.startswith('Build cache hit'))
        next(cache.glob(f'{key}*.zip')).write_bytes(b'invalid cache entry')
        result = self.run_case('--cache-dir', cache, '--cflag=-DSIL_TEST_FLAG=1')
        self.assert_pass(result)
        self.assertIn('Build cache miss', result.stdout)

    def test_compiler_identity_changes_cache_key(self):
        state = {'id': 'generation', 'settings': {'coverage': False}}
        self.assertNotEqual(cache_key(state, {'compiler': 'compiler A'}, self.root),
                            cache_key(state, {'compiler': 'compiler B'}, self.root))

    def test_batch_junit_records_mismatch(self):
        wrong = self.path.with_name('wrong.csv')
        wrong.write_text(self.csv.read_text().replace(',17', ',99'))
        batch = self.path.with_name('batch.json')
        batch.write_text(json.dumps([self.csv.name, wrong.name, self.csv.name]))
        report = self.root / 'batch.xml'
        result = self.run_case('--batch', batch, '--junit', report)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('2: 40 ms expect.result=17 expected 99', result.stdout)
        self.assertIn('3: PASS', result.stdout)
        suite = ET.parse(report).getroot()
        self.assertEqual(suite.get('tests'), '3')
        self.assertEqual(suite.get('failures'), '1')
        cases = suite.findall('.//testcase')
        self.assertEqual([case.get('name') for case in cases], ['replay_1', 'replay_2', 'replay_3'])
        self.assertIsNotNone(cases[1].find('failure'))
        self.assertEqual(cases[1].find('.//property[@name="scenario"]').get('value'), str(wrong.resolve()))

    def test_comparison_policy(self):
        self.csv.write_text(self.csv.read_text().replace(',17', ',18'))
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        policy = self.root / 'policy.json'
        policy.write_text(json.dumps({'expect.result': {'mode': 'absolute', 'tolerance': 1}}))
        result = self.run_case('--policy', policy)
        self.assert_pass(result)
        self.assertIn('40 ms expect.result=17 expected 18 tolerance 1', result.stdout)
        self.csv.write_text(self.csv.read_text().replace(',18\n', ',\n'))
        result = self.run_case('--policy', policy)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid value', result.stdout)

    def make_blf(self, drop_tick=None, duplicate_tick=None):
        import can
        log = self.path.with_name('synthetic.blf')
        with self.csv.open(newline='') as stream, can.BLFWriter(str(log)) as writer:
            for row in csv.DictReader(stream):
                tick = int(row['time_ms'])
                if tick == drop_tick:
                    continue
                data = (int(row['set.sample']).to_bytes(2, 'little') + int(row['out.bias']).to_bytes(2, 'little')
                        + int(row['status.bias']).to_bytes(1, 'little') + int(row['expect.result']).to_bytes(2, 'little'))
                message = can.Message(timestamp=1700000000 + tick / 1000, arbitration_id=0x123,
                                      data=data, is_extended_id=False, channel=0)
                writer.on_message_received(message)
                if tick == duplicate_tick:
                    writer.on_message_received(message)
        mapping = self.path.with_name('blf.json')
        columns = {name: {'id': 0x123, 'start_bit': start, 'length': length, 'channel': 0}
                   for name, start, length in (('set.sample', 0, 16), ('out.bias', 16, 16),
                                                ('status.bias', 32, 8), ('expect.result', 40, 16))}
        mapping.write_text(json.dumps({'blf': log.name, 'rows': 5, 'columns': columns}))
        return mapping

    @unittest.skipUnless(HAVE_CAN, 'Optional python-can package is unavailable')
    def test_native_blf_replay(self):
        mapping = self.make_blf()
        generate(self.path, self.root / 'csv', [self.csv])
        generate(self.path, self.root / 'blf', [mapping])
        self.assertEqual((self.root / 'csv/scenario-1.bin').read_bytes(), (self.root / 'blf/scenario-1.bin').read_bytes())
        result = self.run_case('--scenario', mapping)
        self.assert_pass(result)
        self.assertIn('40 ms expect.result=17 expected 17', result.stdout)

    @unittest.skipUnless(HAVE_CAN, 'Optional python-can package is unavailable')
    def test_blf_missing_and_duplicate_samples_fail(self):
        for kwargs, expected in (({'drop_tick': 20}, 'Missing BLF samples at 20 ms'),
                                 ({'duplicate_tick': 10}, 'Duplicate BLF sample')):
            with self.subTest(expected=expected):
                mapping = self.make_blf(**kwargs)
                with self.assertRaisesRegex(ValueError, expected):
                    generate(self.path, self.root / 'out', [mapping])

    @unittest.skipUnless(HAVE_LLVM, 'Optional LLVM compiler and coverage tools are unavailable')
    def test_llvm_coverage(self):
        output = self.root / 'coverage'
        report = self.root / 'coverage-junit.xml'
        result = self.run_case('--backend', 'gcc', '--compiler', 'clang', '--coverage', '--coverage-dir', output,
                               '--scenario', self.csv, '--scenario', self.csv, '--junit', report)
        self.assert_pass(result)
        data = json.loads((output / 'coverage.json').read_text())
        files = [Path(file['filename']).name for entry in data['data'] for file in entry['files']]
        self.assertIn('producer.c', files)
        self.assertIn('consumer.c', files)
        self.assertTrue((output / 'coverage.profdata').stat().st_size)
        functions = {function['name']: function['count'] for entry in data['data'] for function in entry['functions']}
        self.assertEqual(functions['Produce'], 10)
        self.assertEqual(functions['Consume'], 6)
        self.assertEqual(ET.parse(report).getroot().get('tests'), '2')
