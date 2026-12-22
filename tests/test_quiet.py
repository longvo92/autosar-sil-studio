"""--quiet prints failing lines, the verdict and the assumptions only; the verdict stays the same."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
MISMATCH = '10 ms expect.shared=10 expected 11'


class TestQuietReplay(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        shutil.copytree(ROOT / 'examples/composition', self.root / 'composition')
        self.path = self.root / 'composition/project.json'
        self.work = self.root / 'work'
        # A default response without its column, so that the run has an assumption to list.
        cfg = json.loads(self.path.read_text())
        cfg['services']['report']['default'] = {'status': 0}
        self.path.write_text(json.dumps(cfg))
        self.csv = self.path.with_name('normal.csv')
        rows = [line.split(',') for line in self.csv.read_text().splitlines()]
        column = rows[0].index('status.report')
        self.csv.write_text(''.join(','.join(row[:column] + row[column + 1:]) + '\n' for row in rows))
        self.wrong = self.path.with_name('wrong.csv')
        self.wrong.write_text(self.csv.read_text().replace('10,8,9,100,30,0,200,40,10,', '10,8,9,100,30,0,200,40,11,'))
        self.assertNotEqual(self.wrong.read_text(), self.csv.read_text())

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')

    def replay(self, *args):
        return self.run_case('--stage', 'replay', '--work-dir', self.work, *args)

    def assert_passes(self, result):
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_pass_and_fail(self):
        self.assert_passes(self.run_case('--stage', 'generate', '--work-dir', self.work))
        self.assert_passes(self.run_case('--stage', 'build', '--work-dir', self.work))

        loud = self.replay()
        self.assert_passes(loud)
        self.assertIn('ms call alpha.Local.Compute begin', loud.stdout)
        self.assertIn('10 ms expect.shared=10 expected 10', loud.stdout)

        quiet = self.replay('--quiet')
        self.assert_passes(quiet)
        self.assertEqual(quiet.stdout.splitlines(),
                         [f'Assumptions for {self.csv.resolve()}', '  operation report answers status=0', 'PASS'])

        loud, quiet = self.replay('--scenario', self.wrong), self.replay('--scenario', self.wrong, '--quiet')
        self.assertIn(MISMATCH, loud.stdout)
        self.assertEqual((loud.returncode, quiet.returncode), (1, 1))
        self.assertEqual(quiet.stdout.splitlines()[2:4], [MISMATCH, 'FAIL'])
        self.assertNotIn(' ms call ', quiet.stdout)
        self.assertEqual(quiet.stdout.count(' ms '), 1)

        report = self.root / 'report.xml'
        result = self.replay('--quiet', '--scenario', self.csv, '--scenario', self.wrong, '--junit', report)
        self.assertNotEqual(result.returncode, 0)
        for line in ('1: PASS', f'2: {MISMATCH}', '2: FAIL'):
            self.assertIn(line, result.stdout.splitlines())
        suite = ET.parse(report).getroot()
        self.assertEqual((suite.get('tests'), suite.get('failures'), suite.get('errors')), ('2', '1', '0'))
        self.assertIn(MISMATCH, suite.findall('testcase')[1].find('failure').text)

        # An observation that does not exist is a failing line too.
        idle = self.path.with_name('idle.csv')
        lines = self.csv.read_text().splitlines()
        values = ['expect.out.beta.Local.Compute.result'] + ['0'] * (len(lines) - 1)
        idle.write_text(''.join(f'{line},{value}\n' for line, value in zip(lines, values)))
        result = self.replay('--quiet', '--scenario', idle)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('0 ms FAIL expect.out.beta.Local.Compute.result unavailable\nFAIL\n', result.stdout)

    def test_work_directory_of_an_older_version(self):
        from sil_build import atomic_json, hash_data

        self.assert_passes(self.run_case('--stage', 'generate', '--work-dir', self.work))
        # Such a directory has no marker, and its identity covers the metadata.
        state = json.loads((self.work / 'generation.json').read_text())
        generated = self.work / f'g-{state.pop("id")[:24]}'
        state.pop('quiet', None)
        identity = hash_data(state)
        generated.rename(self.work / f'g-{identity[:24]}')
        atomic_json(self.work / 'generation.json', {**state, 'id': identity})

        self.assert_passes(self.run_case('--stage', 'build', '--work-dir', self.work))
        result = self.replay('--quiet')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('FAIL This work directory was generated by an older version that cannot replay quietly; '
                      'regenerate it', result.stdout)
        self.assertNotIn('invalid replay dataset', result.stdout)
        self.assert_passes(self.replay())

    def test_large_replay_streams_the_trace_without_ctest(self):
        import sil
        import sil_replay

        self.assert_passes(self.run_case('--stage', 'generate', '--work-dir', self.work))
        self.assert_passes(self.run_case('--stage', 'build', '--work-dir', self.work))
        args = ['sil.py', str(self.path), '--stage', 'replay', '--work-dir', str(self.work),
                '--scenario', str(self.csv), '--scenario', str(self.wrong)]
        output = io.StringIO()
        with (patch.object(sil_replay, 'LARGE_REPLAY', 0), patch.object(sys, 'argv', args),
              patch.object(sil_replay, 'find_ctest', side_effect=AssertionError('CTest was used')),
              contextlib.redirect_stdout(output), self.assertRaises(subprocess.CalledProcessError)):
            sil.main()
        lines = output.getvalue().splitlines()
        for line in ('1: 10 ms expect.shared=10 expected 10', '1: PASS', f'2: {MISMATCH}'):
            self.assertIn(line, lines)
        self.assertNotIn('2: PASS', lines)

        # The JUnit report of a large replay keeps only the end of the trace, where a failure is.
        junit = self.root / 'large.xml'
        with (patch.object(sil_replay, 'LARGE_REPLAY', 0), patch.object(sil_replay, 'REPORTED_LINES', 2),
              patch.object(sys, 'argv', [*args, '--junit', str(junit)]),
              patch.object(sil_replay, 'find_ctest', side_effect=AssertionError('CTest was used')),
              contextlib.redirect_stdout(io.StringIO()), self.assertRaises(subprocess.CalledProcessError)):
            sil.main()
        passed, failed = ET.parse(junit).getroot().iter('testcase')
        self.assertIsNone(passed.find('failure'))
        self.assertIn('earlier lines omitted', passed.findtext('system-out'))
        self.assertIn(MISMATCH, failed.findtext('failure'))

    def test_quiet_belongs_to_the_replay_stage(self):
        for stage in ('generate', 'build'):
            result = self.run_case('--stage', stage, '--work-dir', self.work, '--quiet')
            self.assertEqual(result.returncode, 2, result.stdout)
            self.assertIn('belong to the replay stage', result.stdout)


if __name__ == '__main__':
    unittest.main()
