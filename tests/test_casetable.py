"""A test case as a table to read: its lines in words, the CSV file and the command line option."""
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sil_casetable import case_csv, case_lines, head_lines, read_case


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'mapping' / 'plug.json'
SPEC = {'description': 'Plug', 'draft': True, 'duration_ms': 900, 'tolerances': {'Out': {'value': 0.5, 'time_ms': 20}},
        'steps': [{'time_ms': 0, 'comment': '=1+1', 'set': {'In': 1.5, 'Mode': 'Off'}, 'expect': {'Out': {'max': 80, 'until_ms': 490}}},
                  {'time_ms': 200},
                  {'time_ms': 500, 'set': {'In': {'raw': 7}},
                   'expect': {'Out': {'equals': 0, 'within_ms': 20}, 'Other': {'equals': 5, 'tolerance': 0.5},
                              'Late': {'equals': True, 'time_tolerance_ms': 10}}}]}


class TestCaseTable(unittest.TestCase):
    def test_lines_in_words(self):
        self.assertEqual(case_lines(SPEC), [
            (1, 0, 'set', 'In', '1.5', '', '=1+1'), (1, 0, 'set', 'Mode', 'Off', '', '=1+1'),
            (1, 0, 'expect', 'Out', '<= 80', 'in every tick until 490 ms', '=1+1'),
            (2, 200, '', '', '', '', ''),
            (3, 500, 'set', 'In', 'raw 7', 'was 1.5', ''),
            (3, 500, 'expect', 'Out', '0', 'once within 20 ms, by 520 ms', ''),
            (3, 500, 'expect', 'Other', '5 \u00b1 0.5', 'in the tick of the step', ''),
            (3, 500, 'expect', 'Late', 'true', 'may come 10 ms early or late', '')])
        self.assertEqual(head_lines(SPEC), ['Description: Plug', 'Draft: nobody has approved yet what it expects',
                                            'Duration: 900 ms', 'Tolerance of Out: \u00b1 0.5, \u00b1 20 ms'])

    def test_csv_has_a_row_per_step(self):
        from sil_suite import find_tests

        data = case_csv(SPEC)
        rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig'), newline='')))
        self.assertEqual(rows[0], ['Step', 'Time (ms)', 'Comment', 'set In', 'set Mode', 'expect Out', 'expect Other',
                                   'expect Late'])
        # A spreadsheet must not calculate a comment.
        self.assertEqual(rows[1], ['1', '0', "'=1+1", '1.5', 'Off', '<= 80, until 490 ms', '', ''])
        self.assertEqual(rows[2], ['2', '200', '', '', '', '', '', ''])
        self.assertEqual(rows[3][3:], ['raw 7', '', '0, within 20 ms', '5 \u00b1 0.5', 'true, \u00b1 10 ms'])
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / 'table.csv').write_bytes(data)
            (Path(folder) / 'case.json').write_bytes(EXAMPLE.read_bytes())
            tests, others = find_tests(Path(folder), Path(folder) / 'project.json')[:2]
            self.assertNotIn('table.csv', str(tests))
            self.assertIn('table.csv', str(others))

    def test_command_line_needs_no_project_and_replaces_nothing(self):
        def call(*arguments):
            done = subprocess.run([sys.executable, str(ROOT / 'sil.py'), *map(str, arguments)], capture_output=True,
                                  text=True, encoding='utf-8', errors='replace')
            return done.returncode, done.stdout + done.stderr

        with tempfile.TemporaryDirectory() as folder:
            target, broken = Path(folder) / 'plug.csv', Path(folder) / 'broken.json'
            code, output = call('--test-to-csv', EXAMPLE, '--output', target)
            self.assertEqual(code, 0, output)
            spec = json.loads(EXAMPLE.read_text(encoding='utf-8'))
            self.assertEqual(target.read_bytes(), case_csv(spec))
            self.assertIn(f'{len(spec["steps"])} steps', output)
            code, output = call('--test-to-csv', EXAMPLE, '--output', target)
            self.assertEqual((code, 'never replaced' in output), (1, True), output)
            broken.write_text('{"steps": [{"time_ms": 5}, {"time_ms": 5}]}', encoding='utf-8')
            code, output = call('--test-to-csv', broken, '--output', Path(folder) / 'broken.csv')
            self.assertEqual((code, 'not after' in output), (1, True), output)
            self.assertFalse((Path(folder) / 'broken.csv').exists())
            for wrong in (('--test-to-csv', EXAMPLE), ('--test-to-csv', EXAMPLE, '--output', target, '--quiet')):
                self.assertEqual(call(*wrong)[0], 2)

    def test_a_name_given_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'A'):
            read_case(b'{"steps": [{"time_ms": 0, "set": {"A": 1, "A": 2}}]}')


if __name__ == '__main__':
    unittest.main()
