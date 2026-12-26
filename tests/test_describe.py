"""The catalog for whoever writes test cases without the project, and the check of what was written."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from sil_codegen import generate_code
from sil_describe import catalog, catalog_text, check_test
from sil_testcase import DRAFT
from tests.test_result import run
from tests.test_testcase import write_project


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT / 'examples' / 'mapping' / 'project.json'


class TestDescribe(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.path = write_project(cls.root)
        project, cls.tick, _, _ = generate_code(cls.path, cls.root / 'generated')
        cls.fields, cls.model = project.fields, copy.deepcopy(project.model)
        signals = {entry['name']: entry for entry in cls.model['description']['signals']}
        signals['In_On']['enum'] = [[0, 'Off'], [1, 'On']]
        signals['In_Level']['unit'] = 'km/h'
        signals['In_Ratio']['raw_only'] = True

    def described(self):
        return catalog(self.path, self.fields, self.model, self.tick)

    def check(self, spec):
        path = self.root / 'case.json'
        path.write_text(spec if isinstance(spec, str) else json.dumps(spec), encoding='utf-8')
        valid, lines = check_test(path, self.fields, self.model, self.tick)
        return valid, '\n'.join(lines)

    def test_every_signal_with_its_range(self):
        data = self.described()
        inputs, expectable = ({entry['name']: entry for entry in data[key]} for key in ('inputs', 'expectable'))
        self.assertEqual(inputs['In_Level'], {'name': 'In_Level', 'type': 'uint16', 'unit': 'km/h', 'min': 0, 'max': 6553.5,
                                              'resolution': 0.1, 'initial': 0, 'read_by': ['copy']})
        # Half a degree less per bit.
        self.assertEqual([inputs['In_Cold'][key] for key in ('min', 'max', 'resolution', 'initial')], [-27.5, 100, 0.5, 100])
        self.assertEqual((inputs['In_On']['texts'], inputs['In_On']['initial']), (['Off', 'On'], 'Off'))
        self.assertTrue(inputs['In_Ratio']['raw_only'])
        self.assertTrue(inputs['out.Nv.Value']['required'] and inputs['status.Nv']['required'])
        self.assertEqual(inputs['status.Nv']['max'], 255)
        self.assertEqual(expectable['Out_Level']['written_by'], 'copy')
        self.assertIn('count.copy.Nv.Get', expectable)
        # An input is no output, so to expect it says nothing about the code.
        self.assertNotIn('In_Level', expectable)

    def test_names_and_ranges_are_those_of_a_run(self):
        data = self.described()
        for entry in data['inputs']:
            values = entry.get('texts') or [entry[key] for key in ('min', 'max') if key in entry] or [0]
            for value in values:
                value = {'raw': value} if entry.get('raw_only') else value
                valid, text = self.check({'steps': [{'time_ms': 0, 'set': {'out.Nv.Value': 0, 'status.Nv': 0,
                                                                          entry['name']: value}}]})
                self.assertTrue(valid, text)
            if entry['type'] not in ('boolean', 'float32'):
                self.assertFalse(self.check({'steps': [{'time_ms': 0, 'set': {'out.Nv.Value': 0, 'status.Nv': 0,
                                                                              entry['name']: entry['max'] + 1}}]})[0], entry)
        steps = [{'time_ms': 0, 'set': {'out.Nv.Value': 0, 'status.Nv': 0},
                  'expect': {entry['name']: 0 for entry in data['expectable']}}]
        self.assertTrue(self.check({'steps': steps})[0])
        # The example can be copied as it is, and the file is JSON with a line per signal.
        valid, text = self.check(data['example'])
        self.assertTrue(valid, text)
        self.assertIn(DRAFT, text)
        self.assertEqual(json.loads(catalog_text(data)), data)
        self.assertEqual(sum('"name": "In_Level"' in line for line in catalog_text(data).splitlines()), 1)

    def test_everything_that_is_wrong_is_said(self):
        valid, text = self.check({'steps': [{'time_ms': 0, 'set': {'In_Levl': 1}}, {'time_ms': 5, 'expect': {'Out_Cold': 1}}]})
        self.assertFalse(valid)
        for part in ('WRONG', 'unknown signal In_Levl', '5 is not a multiple', 'out.Nv.Value needs a value at 0 ms'):
            self.assertIn(part, text)
        for spec, part in (('{', 'Expecting'), ({'step': []}, 'no "steps"'), ([], 'no "steps"'),
                           ({'steps': [{'time_ms': 0}], 'draft': 'yes'}, 'draft must be true or false')):
            valid, text = self.check(spec)
            self.assertFalse(valid)
            self.assertIn(part, text)
        self.assertIn('NOT CHECKED', self.check({'steps': [{'time_ms': 0, 'set': {'out.Nv.Value': 0, 'status.Nv': 0}}]})[1])

    def test_command_line(self):
        target = self.root / 'catalog.json'
        done = run(PROJECT, '--describe', target)
        self.assertEqual(done.returncode, 0, done.stdout)
        data = json.loads(target.read_text(encoding='utf-8'))
        self.assertIn('RP_Vehicle_Speed', [entry['name'] for entry in data['inputs']])
        self.assertIn('exists already', run(PROJECT, '--describe', target).stdout)
        plug, bad = PROJECT.with_name('plug.json'), self.root / 'bad.json'
        bad.write_text('{"steps": [{"time_ms": 3}]}', encoding='utf-8')
        done = run(PROJECT, '--check-test', bad, '--check-test', plug)
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('WRONG', done.stdout)
        self.assertIn('4 checks', done.stdout)
        self.assertEqual(run(PROJECT, '--check-test', plug).returncode, 0)
        self.assertEqual(run(PROJECT, '--check-test', plug, '--quiet').returncode, 2)
        self.assertEqual(run(PROJECT, '--describe', self.root / 'x.json', '--check-test', plug).returncode, 2)
