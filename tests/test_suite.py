"""A suite: every file of a folder is accounted for, one bad test stops no other, and the report says what changed."""
import copy
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET

from sil_report import read_report, report_text
from sil_result import read_result
from sil_suite import change_lines, compare_reports, find_tests
from tests.test_result import run


ROOT = Path(__file__).resolve().parents[1]
LIMIT = 'PP_Control_SpeedLimit'
CRASH = '    Rte_Read_RP_Vehicle_Speed(&speed);\n'


class TestFolder(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_every_file_is_a_test_a_known_other_one_or_an_error(self):
        files = {'b.json': '{"steps": []}', 'A.json': '{"log": "x.blf"}', 'sub/c.csv': 'time_ms,set.X\n',
                 'project.json': '{"components": {}}', 'other project.json': '{"arxml": []}', 'map.csv': 'Side,Data\n',
                 'policy.json': '{"expect.X": {"mode": "exact"}}', 'batch.json': '["b.json"]', 'notes.txt': 'x',
                 '.git/d.json': '{"steps": []}',
                 # A slip in the name of the key must not make a test disappear.
                 'slip.json': '{"step": []}', 'broken.json': '{', 'twice.json': '{"steps": [], "steps": []}',
                 'empty.json': '{}', 'number.json': '1', 'semi.csv': 'time_ms;set.X\n0;1\n', 'void.csv': ''}
        for name, text in files.items():
            (self.root / name).parent.mkdir(exist_ok=True)
            (self.root / name).write_text(text, encoding='utf-8')
        tests, others = find_tests(self.root, self.root / 'project.json')
        self.assertEqual({name: kind for name, _, kind, problem in tests if not problem},
                         {'A.json': 'log scenario', 'b.json': 'test case', 'sub/c.csv': 'CSV scenario'})
        self.assertEqual([name for name, _, _, problem in tests if problem],
                         ['broken.json', 'empty.json', 'number.json', 'semi.csv', 'slip.json', 'twice.json', 'void.csv'])
        self.assertEqual(dict(others), {'project.json': 'the project', 'other project.json': 'a project',
                                        'map.csv': 'a table without time_ms', 'policy.json': 'a comparison policy',
                                        'batch.json': 'a batch list'})
        self.assertEqual([name for name, *_ in tests], sorted((name for name, *_ in tests), key=str.casefold))
        # A folder that cannot be read is no empty folder.
        from unittest.mock import patch
        walk = os.walk

        def denied(folder, onerror):
            for root, folders, names in walk(folder):
                if Path(root).name == 'sub':
                    onerror(PermissionError(13, 'Access is denied', root))
                else:
                    yield root, folders, names

        with patch('sil_suite.os.walk', denied):
            tests, _ = find_tests(self.root, self.root / 'project.json')
        self.assertIn(('sub', 'folder', 'the folder cannot be read: Access is denied'),
                      [(name, kind, problem) for name, _, kind, problem in tests])
        for folder, part in ((self.root / 'none', 'is not a folder'), (self.root / 'void', 'has no test case')):
            (self.root / 'void').mkdir(exist_ok=True)
            with self.assertRaisesRegex(ValueError, part):
                find_tests(folder, self.root / 'project.json')


def result(name, verdict, **more):
    return {'name': name, 'kind': 'test case', 'description': '', 'requirement': '', 'verdict': verdict,
            'expected': verdict, 'baseline': None, 'lines': [], 'notes': [], 'sha256': name, 'duration_ms': 10,
            'checks': 1, 'failed_checks': 0, 'seconds': 0.1, **more}


def results(*tests, **more):
    return {'format': 1, 'project': 'p.json', 'id': 'x', 'suite': 's', 'created': '2026-01-01T00:00:00+07:00',
            'tick_ms': 10, 'settings': {'backend': 'cmake', 'compiler': None, 'cflags': []}, 'baseline': None,
            'sources': {'a/b.c': '1'}, 'others': [], 'error': '', 'tests': list(tests), **more}


class TestReport(unittest.TestCase):
    def test_what_changed_since_the_last_report(self):
        old = results(result('a', 'PASS'), result('b', 'FAIL'), result('c', 'ERROR'), result('gone', 'PASS'),
                      result('d', 'UNCHANGED'), result('same', 'PASS'))
        new = results(result('a', 'NOT CHECKED'), result('b', 'PASS', sha256='edited'), result('c', 'FAIL'),
                      result('d', 'PASS'), result('same', 'PASS'), result('fresh', 'FAIL'), sources={'a/b.c': '2'})
        self.assertEqual(compare_reports(old, new), {
            'broken': ['a'], 'fixed': ['b'], 'still bad': ['c'], 'new': ['fresh'], 'removed': ['gone'],
            'edited': ['b'], 'sources': ['a/b.c'], 'verdicts': {
                'a': ['PASS', 'NOT CHECKED'], 'b': ['FAIL', 'PASS'], 'c': ['ERROR', 'FAIL'], 'd': ['UNCHANGED', 'PASS']}})
        lines = '\n'.join(change_lines(compare_reports(old, new), 'old.html'))
        self.assertIn('2 with another verdict: c (ERROR -> FAIL), d (UNCHANGED -> PASS)', lines)
        self.assertNotIn('every test has', lines)
        self.assertIn('every test has', '\n'.join(change_lines(compare_reports(old, old), 'old.html')))
        # The same scenario file with another DBC is another test; one that failed early does not know its files.
        first, second = (results(result('log', 'PASS', files={'v.dbc': digest})) for digest in '12')
        self.assertEqual(compare_reports(first, second)['edited'], ['log'])
        self.assertEqual(compare_reports(first, results(result('log', 'ERROR', files={})))['edited'], [])
        text = report_text(new, {'name': 'old.html', 'created': old['created'], **compare_reports(old, new)})
        for part in ('No longer good', 'Good again', 'No longer in the suite', 'a/b.c', 'old.html'):
            self.assertIn(part, text)

    def test_texts_cannot_break_the_file(self):
        evil = '</script><script>alert("x")</script> <b>&amp;</b> \ud800 \u1ed1'
        data = results(result(evil, 'FAIL', description=evil, requirement=evil, lines=[evil], notes=[evil]),
                       result('b', 'PASS', notes=[evil, 'tolerance of X: value +/- 1 (step 1)']), others=[[evil, evil]])
        with tempfile.TemporaryDirectory() as folder:
            from sil_report import write_report

            path = Path(folder) / 'r.html'
            write_report(path, data, {'name': evil, 'created': evil, **compare_reports(data, data)})
            text = path.read_text(encoding='utf-8')
            self.assertNotIn('<b>', text)
            self.assertNotIn('alert("x")</script>', text)
            self.assertEqual(text.count('<script'), 2)
            self.assertNotIn('http', text)
            back = read_report(path)
            self.assertEqual(back['tests'][0]['name'], evil.replace('\ud800', '?'))
            self.assertEqual([item.name for item in Path(folder).iterdir()], ['r.html'])

    def test_requirements_shared_assumptions_and_tolerances(self):
        data = results(result('a', 'PASS', requirement='REQ-1, REQ-2', notes=['input X held at 0', 'tolerance of Y: 1']),
                       result('b', 'FAIL', requirement='REQ-2', notes=['input X held at 0']), result('c', 'PASS',
                       notes=['input X held at 0']))
        text = report_text(data)
        rows = text.split('<h2>Requirements</h2>')[1].split('</table>')[0]
        first, second = rows.split('REQ-1')[1].split('REQ-2')
        self.assertIn('PASS', first)
        # One failed test is enough for the requirement.
        self.assertIn('FAIL', second.split('</span>')[0])
        self.assertIn('Without a requirement: <a href="#test-c">c</a>', text)
        self.assertEqual(text.split('<script type')[0].count('input X held at 0'), 1)
        self.assertIn('Tolerances</p><ul><li>tolerance of Y: 1', text)
        # Also a tolerance that every test used stays with the tests.
        both = report_text(results(*(result(name, 'PASS', notes=['tolerance of Y: 1']) for name in 'ab')))
        self.assertEqual(both.split('<script type')[0].count('tolerance of Y: 1'), 2)
        self.assertIn('1 of 3 tests are not good', text)
        self.assertNotIn('drafts', text)
        data['tests'][0]['draft'] = True
        text = report_text(data)
        self.assertIn('1 of the tests are drafts', text)
        # A requirement that only a draft covers must not look covered.
        self.assertIn('a</a> <span class="warn">(draft)</span>', text.split('<h2>Requirements</h2>')[1].split('</table>')[0])

    def test_only_a_whole_report_is_read(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'old.html'
            with self.assertRaisesRegex(ValueError, 'does not exist'):
                read_report(path)
            good = report_text(results(result('a', 'PASS')))
            for text, part in (('<html></html>', 'is not a report'), (good.replace('"format": 1', '"format": 2'), 'format 2'),
                               (good.replace('"sha256"', '"sha"'), 'Damaged'), (good.replace('"PASS"', '"OK"'), 'Damaged'),
                               (good.replace('"tests": [', '"tests": '), 'Damaged')):
                path.write_text(text, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, part):
                    read_report(path)


class TestSuite(unittest.TestCase):
    """The command line on the example, whose component crashes above 200 km/h here."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name).resolve()
        cls.folder, cls.source = cls.root / 'mapping', cls.root / 'mapping' / 'control.c'
        shutil.copytree(ROOT / 'examples' / 'mapping', cls.folder)
        cls.code = cls.source.read_text(encoding='utf-8').replace('#include "Rte.h"\n', '#include "Rte.h"\n#include <stdlib.h>\n') \
            .replace(CRASH, CRASH + '    if (speed > 2000u) { _Exit(7); }\n')
        cls.source.write_text(cls.code, encoding='utf-8')
        cls.spec = json.loads((cls.folder / 'plug.json').read_text(encoding='utf-8'))

    def write(self, name, change=lambda spec: None):
        spec = copy.deepcopy(self.spec)
        change(spec)
        path = self.tests / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(spec), encoding='utf-8')
        return path

    def setUp(self):
        self.tests = self.root / self._testMethodName
        self.tests.mkdir()
        self.addCleanup(self.source.write_text, self.code, encoding='utf-8')

    def suite(self, *options):
        return run(self.folder / 'project.json', '--work-dir', self.root / 'work', '--cache-dir', self.root / 'cache',
                   '--suite', self.tests, *options)

    def test_bad_tests_stop_no_other_and_the_next_release_is_compared(self):
        self.write('a good.json', lambda spec: spec.update(requirement='REQ-1'))
        self.write('sub/bad.json', lambda spec: spec['steps'][1]['expect'].update({LIMIT: 60}))
        crash = self.write('crash.json', lambda spec: spec['steps'][0]['set'].update(RP_Vehicle_Speed=250))
        self.write('typo.json', lambda spec: spec['steps'][0]['set'].update(RP_Vehicle_Sped=1))
        self.write('silent.json', lambda spec: [step.pop('expect', None) for step in spec['steps']])
        (self.tests / 'broken.json').write_text('{"steps": [', encoding='utf-8')
        (self.tests / 'z.csv').write_text('time_ms,status.RP_Nv_ReadLimit,out.RP_Nv_ReadLimit.Limit,expect.' + LIMIT
                                          + '\n0,0,800,0\n10,0,800,1\n', encoding='utf-8')
        (self.tests / 'crash.csv').write_text((self.tests / 'z.csv').read_text(encoding='utf-8').replace(
            'time_ms', 'time_ms,set.RP_Vehicle_Speed').replace('\n0,', '\n0,2500,').replace('\n10,', '\n10,2500,'),
            encoding='utf-8')
        first, junit = self.root / 'r1.html', self.root / 'r1.xml'
        done = self.suite('--html', first, '--junit', junit)
        self.assertEqual(done.returncode, 1, done.stdout)
        found = {test['name']: test for test in read_report(first)['tests']}
        self.assertEqual({name: test['verdict'] for name, test in found.items()},
                         {'a good.json': 'PASS', 'broken.json': 'ERROR', 'crash.json': 'FAIL', 'crash.csv': 'FAIL', 'silent.json': 'NOT CHECKED',
                          'sub/bad.json': 'FAIL', 'typo.json': 'ERROR', 'z.csv': 'FAIL'})
        self.assertIn(f'FAIL 100 ms {LIMIT} is 50, expected 60', found['sub/bad.json']['lines'][0])
        self.assertIn('RP_Vehicle_Sped', '\n'.join(found['typo.json']['lines']))
        self.assertIn('code 7', '\n'.join(found['crash.json']['lines']))
        self.assertIn('code 7', '\n'.join(found['crash.csv']['lines']))
        self.assertTrue(all(test['lines'] for test in found.values() if test['verdict'] != 'PASS'), found)
        self.assertIn('8 tests: 1 PASS, 1 NOT CHECKED, 4 FAIL, 2 ERROR', done.stdout)
        suite = ET.parse(junit).getroot()
        self.assertEqual([suite.get(name) for name in ('tests', 'failures', 'errors', 'skipped')], ['8', '4', '2', '1'])
        self.assertEqual(suite.find('testcase[@name="a good.json"]/properties/property[@name="requirement"]').get('value'),
                         'REQ-1')

        # The next release: other code, one test repaired, one removed, one new.
        for name in ('typo.json', 'broken.json', 'silent.json', 'z.csv', 'crash.csv'):
            (self.tests / name).unlink()
        crash.unlink()
        self.write('sub/bad.json')
        self.write('new.json')
        self.source.write_text(self.code.replace('speed < limit ? speed : limit', 'limit'), encoding='utf-8')
        second = self.root / 'r2.html'
        done = self.suite('--html', second, '--previous', first)
        self.assertEqual(done.returncode, 1, done.stdout)
        text = done.stdout.split('Since r1.html:')[1]
        for part in ('1 no longer good: a good.json (PASS -> FAIL)', '1 new: new.json', '6 no longer there: ',
                     '1 with another content: sub/bad.json'):
            self.assertIn(part, text)
        self.assertIn('mapping/control.c', second.read_text(encoding='utf-8').split('Source files that differ')[1][:80])
        # The earlier report is never written over by the one that is compared with it.
        before = first.read_bytes()
        self.assertEqual(self.suite('--html', first, '--previous', first).returncode, 1)
        self.assertEqual(first.read_bytes(), before)

    def test_values_are_compared_with_a_baseline(self):
        self.write('a.json')
        self.write('sub/a.json', lambda spec: [step.pop('expect', None) for step in spec['steps']])
        folder, report = self.root / 'base', self.root / 'b.html'
        done = self.suite('--save-baseline', folder)
        self.assertEqual(done.returncode, 3, done.stdout)
        self.assertEqual(sorted(path.relative_to(folder).as_posix() for path in folder.rglob('*') if path.is_file()),
                         ['a.silbase', 'sub/a.silbase'])
        self.assertIn('already exists', self.suite('--save-baseline', folder).stdout)
        self.assertIn('no baseline of any test', self.suite('--baseline', self.folder).stdout)
        self.write('new.json')
        self.source.write_text(self.code.replace('speed < limit ? speed : limit', 'speed < limit ? speed : limit - 1u'),
                               encoding='utf-8')
        done = self.suite('--baseline', folder, '--html', report)
        self.assertEqual(done.returncode, 1, done.stdout)
        found = {test['name']: test for test in read_report(report)['tests']}
        # 79.9 is within the expected limits, but not what it was.
        self.assertEqual({name: (test['expected'], test['baseline'], test['verdict']) for name, test in found.items()},
                         {'a.json': ('PASS', 'CHANGED', 'CHANGED'), 'sub/a.json': ('NOT CHECKED', 'CHANGED', 'CHANGED'),
                          'new.json': ('PASS', None, 'PASS')})
        self.assertIn('no baseline of this test', found['new.json']['lines'][0])
        self.assertEqual(len(json.loads((self.root / 'work' / 'changes.json').read_text(encoding='utf-8'))), 2)
        # A crash after it does not take the list of changes away.
        crash = self.write('z.json', lambda spec: spec['steps'][0]['set'].update(RP_Vehicle_Speed=250))
        shutil.copy(folder / 'a.silbase', folder / 'z.silbase')
        self.suite('--baseline', folder)
        self.assertEqual(len(json.loads((self.root / 'work' / 'changes.json').read_text(encoding='utf-8'))), 2)
        crash.unlink()
        # One damaged baseline is the problem of its test.
        (folder / 'a.silbase').write_bytes(b'PK')
        done = self.suite('--baseline', folder)
        self.assertIn('ERROR       a.json', done.stdout)
        self.assertIn('CHANGED     sub/a.json', done.stdout)
        (self.tests / 'a.csv').write_text('time_ms,set.RP_Vehicle_Gear\n0,1\n', encoding='utf-8')
        self.assertIn('would share one baseline', self.suite('--baseline', folder).stdout)

    def test_a_release_that_does_not_build_has_a_report(self):
        self.write('a.json')
        self.source.write_text(self.code + '\nint broken(\n', encoding='utf-8')
        report = self.root / 'n.html'
        done = self.suite('--html', report)
        self.assertEqual(done.returncode, 1, done.stdout)
        data = read_report(report)
        self.assertEqual([test['verdict'] for test in data['tests']], ['ERROR'])
        self.assertIn('could not be built', data['error'])
        self.assertIn('1 of 1 tests are not good', report.read_text(encoding='utf-8'))

    def test_tolerances_and_options(self):
        self.write('close.json', lambda spec: spec['steps'][1]['expect'].update({LIMIT: 50.4}))
        self.assertEqual(self.suite().returncode, 1)
        report = self.root / 't.html'
        done = self.suite('--tolerance', f'{LIMIT}=0.5', '--html', report)
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('value +/- 0.5 (command line)', report.read_text(encoding='utf-8').split('<script type')[0])
        # What cannot be written is said before the build, and an option without any use is a slip.
        done = self.suite('--html', self.tests)
        self.assertIn('is a folder', done.stdout)
        self.assertNotIn('close.json', done.stdout)
        done = self.suite('--html', report, '--junit', self.tests)
        self.assertEqual((done.returncode, 'close.json' in done.stdout), (1, False), done.stdout)
        self.assertIn('the suite has none', self.suite('--warmup-ms', '10').stdout)
        for options in (('--scenario', 'x.json'), ('--save-result', 'x.silrun'), ('--previous', report),
                        ('--stage', 'build')):
            self.assertEqual(self.suite(*options).returncode, 2, options)
        self.assertEqual(run(self.folder / 'project.json', '--html', report).returncode, 2)

    def test_values_of_every_test_for_the_studio(self):
        self.write('good.json')
        self.write('bad.json', lambda spec: spec['steps'][1]['expect'].update({LIMIT: 60}))
        self.write('crash.json', lambda spec: spec['steps'][0]['set'].update(RP_Vehicle_Speed=250))
        (self.tests / 'broken.json').write_text('{', encoding='utf-8')
        results = self.root / 'results'
        done = self.suite('--save-results', results)
        self.assertEqual(done.returncode, 1, done.stdout)
        first, *items, last = map(json.loads, (results / 'tests.jsonl').read_text(encoding='utf-8').splitlines())
        self.assertIn('control.c', [item['path'] for item in first['inputs']])
        self.assertEqual(last, {'end': True})
        found = {item['name']: item for item in items}
        self.assertEqual({name: (item['verdict'], bool(item['result'])) for name, item in found.items()},
                         {'good.json': ('PASS', True), 'bad.json': ('FAIL', True), 'crash.json': ('FAIL', False),
                          'broken.json': ('ERROR', False)})
        self.assertEqual([(mark['what'], mark['name'], mark['first_ms']) for mark in found['bad.json']['marks']],
                         [('mismatch', LIMIT, 100)])
        metadata, _ = read_result(results / found['bad.json']['result'])
        self.assertEqual((metadata['verdict'], metadata['scenario']['name']), ('FAIL', 'bad.json'))
        # Results of two runs in one folder could be taken for each other.
        self.assertIn('is not empty', self.suite('--save-results', results).stdout)
        # A part of the suite, which must not look like the report of all of it.
        done = self.suite('--test', 'good.json')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('1 test: 1 PASS', done.stdout)
        self.assertIn('no test gone.json', self.suite('--test', 'gone.json').stdout)
        self.assertEqual(self.suite('--test', 'good.json', '--html', self.root / 'part.html').returncode, 2)

    def test_the_tolerances_of_a_policy_are_named(self):
        (self.tests / 'c.csv').write_text('time_ms,set.RP_Vehicle_Gear,expect.' + LIMIT + '\n0,1,3\n', encoding='utf-8')
        self.write('steps.json')
        policy, report = self.root / 'policy.json', self.root / 'p.html'
        policy.write_text(json.dumps({f'expect.{LIMIT}': {'mode': 'absolute', 'tolerance': 60000}}), encoding='utf-8')
        done = self.suite('--policy', policy, '--html', report)
        self.assertEqual(done.returncode, 0, done.stdout)
        notes = {test['name']: '\n'.join(test['notes']) for test in read_report(report)['tests']}
        self.assertIn(f'tolerance of {LIMIT}: raw value +/- 60000 (comparison policy)', notes['c.csv'])
        self.assertNotIn('policy', notes['steps.json'])
