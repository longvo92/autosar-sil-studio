"""A test case as a table to read: its lines in words, the CSV file and the command line option."""
import csv
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sil_casetable import case_csv, case_lines, head_lines, is_case_csv, load_case, read_case, written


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

    def test_the_csv_form_names_what_stands_beside_the_steps(self):
        rows = list(csv.reader(io.StringIO(case_csv({**SPEC, 'requirement': '-007', 'time_tolerance_ms': 10})
                                           .decode('utf-8-sig'), newline='')))
        self.assertEqual(rows[:8], [['Description', 'Plug'], ['Requirement', '-007'], ['Draft', 'true'],
                                    ['Duration (ms)', '900'], ['Time tolerance (ms)', '10'], ['Tolerance of Out', '0.5'],
                                    ['Time tolerance of Out (ms)', '20'], []])
        self.assertEqual(rows[8], ['Step', 'Time (ms)', 'Comment', 'set In', 'set Mode', 'expect Out', 'expect Other',
                                   'expect Late'])
        # A spreadsheet must not calculate a comment.
        self.assertEqual(rows[9], ['1', '0', "'=1+1", '1.5', 'Off', '<= 80, until 490 ms', '', ''])
        self.assertEqual(rows[10], ['2', '200', '', '', '', '', '', ''])
        self.assertEqual(rows[11][3:], ['raw 7', '', '0, within 20 ms', '5 \u00b1 0.5', 'true, \u00b1 10 ms'])

    def test_both_forms_hold_the_same(self):
        values = [5, 5.0, -1.5, -0.0, 1e30, True, False, '5', 'true', 'TRUE', 'raw 5', 'a .. b', 'x, until 5 ms', ' a', '',
                  '>= 3', '=1+1', "'quoted'", '-x', '+', '@a', '\u00e4 "b"; c, d\te', 'two\nlines', {'raw': 3}, {'raw': -3.5}]
        checks = [*values, {'equals': 'Off', 'within_ms': 5}, {'min': -1, 'max': 2}, {'equals': 1, 'raw': False},
                  {'equals': -5, 'tolerance': 0.5, 'until_ms': 90}, {'max': 2, 'raw': True, 'time_tolerance_ms': 10}]
        for texts in (('Plug', 'REQ-1'), ("'=x", '-1'), ('a, b; "c"\r\nd', '=2')):
            spec = {'description': texts[0], 'requirement': texts[1], 'draft': False, 'tolerances': {'V1': {'time_ms': 5}},
                    'steps': [{'time_ms': 0, 'comment': texts[0], 'set': {f'V{n}': value for n, value in enumerate(values)}},
                              {'time_ms': 10, 'expect': {f'V{n}': value for n, value in enumerate(checks)}}, {'time_ms': 20}]}
            self.assertEqual(written(read_case(case_csv(spec))), written(spec))
        self.assertEqual(written(read_case(case_csv(SPEC))), written(SPEC))
        # Nothing is left out without a word.
        for wrong in ({**SPEC, 'owner': 'me'}, {'steps': [{'time_ms': 0, 'note': 'x'}]}, {'steps': [{'time_ms': 0, 'comment': 5}]},
                      {**SPEC, 'tolerances': {'Out': {'percent': 5}}}):
            with self.assertRaisesRegex(ValueError, 'cannot'):
                case_csv(wrong)

    def test_what_a_spreadsheet_makes_of_the_file(self):
        rows = list(csv.reader(io.StringIO(case_csv(SPEC).decode('utf-8-sig'), newline='')))
        # Every line as long as the longest, capitals for booleans, an empty line at the end, another separator.
        width = max(map(len, rows))
        rows = [[{'true': 'TRUE'}.get(cell, cell) for cell in row] + [''] * (width - len(row)) for row in rows]
        for separator in ',;\t':
            stream = io.StringIO(newline='')
            csv.writer(stream, delimiter=separator).writerows([*rows, [''] * width])
            self.assertEqual(written(read_case(stream.getvalue().encode())), written(SPEC), repr(separator))
        # A line that was put in needs no new numbers.
        text = 'Step,Time (ms),set A\n1,0,5\n,50,6\n2,100,7\n'
        self.assertEqual([step['set']['A'] for step in read_case(text.encode())['steps']], [5, 6, 7])

    def test_csv_files_that_are_wrong(self):
        for text, message in (('Description,x\nStep,Time\n1,0\n', 'no line begins'), ('a,b\n1,2\n', 'no line begins'),
                              ('Step,Time (ms),A\n1,0,5\n', 'none of Comment'), ('Step,Time (ms),set A,set A\n1,0,5,6\n', 'twice'),
                              ('Draft,true\nDraft,false\nStep,Time (ms)\n1,0\n', 'twice'),
                              ('Step,Time (ms),set A\n1,0,5,6\n', 'line 2 has a value'), ('Step,Time (ms)\n', 'not a test case'),
                              ('Step,Time (ms)\n1,0\n2,0\n', 'not after'), ('Step,Time (ms)\n1,soon\n', 'no time_ms')):
            with self.assertRaisesRegex(ValueError, message):
                read_case(text.encode())
        with self.assertRaisesRegex(ValueError, 'CSV UTF-8'):
            read_case('Step,Time (ms),expect A\n1,0,5 \u00b1 1\n'.encode('cp1252'))

    def test_a_run_and_a_folder_of_tests_take_both_forms(self):
        from sil_codegen import generate_code
        from sil_describe import check_test
        from sil_scenarios import write_dataset
        from sil_suite import find_tests, head_of

        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            project, tick, *_ = generate_code(EXAMPLE.with_name('project.json'), folder / 'out')
            tests = folder / 'tests'
            tests.mkdir()
            (tests / 'a.json').write_bytes(EXAMPLE.read_bytes())
            (tests / 'b.csv').write_bytes(case_csv(load_case(EXAMPLE)))
            (tests / 'broken.csv').write_text('Requirement,REQ-1\nStep;Time\n', encoding='utf-8')
            (tests / 'other.csv').write_text('name,size\nx,1\n', encoding='utf-8')
            found, others = find_tests(tests, EXAMPLE)
            self.assertEqual([(name, kind) for name, _, kind, _ in found],
                             [('a.json', 'test case'), ('b.csv', 'test case'), ('broken.csv', 'unknown')])
            self.assertEqual([name for name, _ in others], ['other.csv'])
            self.assertEqual(head_of(tests / 'b.csv', 'test case'), head_of(tests / 'a.json', 'test case'))
            self.assertFalse(is_case_csv(EXAMPLE.parents[1] / 'demo' / 'normal.csv'))
            results = []
            for name in ('a.json', 'b.csv'):
                target = folder / f'{name}.bin'
                data = write_dataset(tests / name, target, project.fields, tick, model=project.model,
                                     require_expected=False)
                results.append((target.read_bytes(), data.ticks, data.notes,
                                [(item.field, item.step, item.first, item.last, item.low, item.high) for item in data.checks]))
                self.assertTrue(check_test(tests / name, project.fields, project.model, tick)[0])
            self.assertEqual(*results)
            (tests / 'b.csv').write_text('Step,Time (ms),set Nothing,expect None\n1,0,5,6\n', encoding='utf-8')
            valid, lines = check_test(tests / 'b.csv', project.fields, project.model, tick)
            self.assertFalse(valid)
            self.assertTrue('Nothing' in str(lines) and 'None' in str(lines), lines)

    def test_command_line_converts_both_ways_and_replaces_nothing(self):
        def call(*arguments):
            done = subprocess.run([sys.executable, str(ROOT / 'sil.py'), *map(str, arguments)], capture_output=True,
                                  text=True, encoding='utf-8', errors='replace')
            return done.returncode, done.stdout + done.stderr

        with tempfile.TemporaryDirectory() as folder:
            table, back, broken = (Path(folder) / name for name in ('plug.csv', 'plug.json', 'broken.json'))
            for source, target in ((EXAMPLE, table), (table, back)):
                code, output = call('--convert-test', source, '--output', target)
                self.assertEqual(code, 0, output)
            self.assertEqual(json.loads(back.read_text(encoding='utf-8')), json.loads(EXAMPLE.read_text(encoding='utf-8')))
            code, output = call('--convert-test', EXAMPLE, '--output', table)
            self.assertEqual((code, 'never replaced' in output), (1, True), output)
            broken.write_text('{"steps": [{"time_ms": 5}, {"time_ms": 5}]}', encoding='utf-8')
            code, output = call('--convert-test', broken, '--output', Path(folder) / 'broken.csv')
            self.assertEqual((code, 'not after' in output), (1, True), output)
            self.assertFalse((Path(folder) / 'broken.csv').exists())
            for wrong in (('--convert-test', EXAMPLE), ('--convert-test', EXAMPLE, '--output', table, '--quiet')):
                self.assertEqual(call(*wrong)[0], 2)

    def test_a_name_given_twice_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'A'):
            read_case(b'{"steps": [{"time_ms": 0, "set": {"A": 1, "A": 2}}]}')


if __name__ == '__main__':
    unittest.main()
