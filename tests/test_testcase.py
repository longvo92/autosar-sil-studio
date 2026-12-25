"""Test cases: steps, expected values judged on the record, problems of a file, and what a result keeps of them."""
import json
import re
from pathlib import Path
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET

from sil_codegen import generate_code
from sil_result import dataset_columns, unpack
from sil_scenarios import prepare_replay
from sil_testcase import Quantity, Reader, judge
from tests.test_result import read, run


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / 'examples' / 'mapping'
CODE = '''#include "Rte.h"

void Step(void)
{
    uint16 level;
    uint8 cold;
    float32 ratio;
    boolean on;
    uint16 answer = 0;
    (void)Rte_Read_In_Level(&level);
    (void)Rte_Read_In_Cold(&cold);
    (void)Rte_Read_In_Ratio(&ratio);
    (void)Rte_Read_In_On(&on);
    if (on) {
        (void)Rte_Call_Nv_Get(&answer);
    }
    (void)Rte_Write_Out_Level((uint16)(level + answer));
    (void)Rte_Write_Out_Cold(cold);
    (void)Rte_Write_Out_Ratio(ratio);
}
'''
START = {'time_ms': 0, 'set': {'status.Nv': 0, 'out.Nv.Value': 1}}


def port(direction, name, type_name):
    return {'direction': direction, 'api': f'Rte_{direction.title()}_{name.replace(".", "_")}', 'type': type_name}


def write_project(folder):
    """Out_* repeat In_*; Cold falls by half a degree per bit, and Nv has no default answer."""
    (folder / 'copy.c').write_text(CODE, encoding='utf-8')
    types = {'Level': 'uint16', 'Cold': 'uint8', 'Ratio': 'float32', 'On': 'boolean'}
    scaling = {'Level': {'numerator': ['0', '1'], 'denominator': '10'},
               'Cold': {'numerator': ['100', '-0.5'], 'denominator': '1'}}
    signals = {}
    for name in types:
        extra = {'scaling': scaling[name]} if name in scaling else {}
        signals[f'In_{name}'] = {'readers': [f'copy.In.{name}'], **extra}
        if name != 'On':
            signals[f'Out_{name}'] = {'writer': f'copy.Out.{name}', 'readers': [], **extra}
    path = folder / 'project.json'
    path.write_text(json.dumps({
        'components': {'copy': {
            'sources': ['copy.c'],
            'sr': {**{f'In.{name}': port('read', f'In.{name}', kind) for name, kind in types.items()},
                   **{f'Out.{name}': port('write', f'Out.{name}', kind) for name, kind in types.items()
                      if name != 'On'}},
            'cs': {'Nv.Get': {'api': 'Rte_Call_Nv_Get', 'arguments': [['Value', 'out', 'uint16']]}}}},
        'signals': signals, 'services': {'Nv': {'clients': ['copy.Nv.Get']}},
        'schedule': [{'instance': 'copy', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}]}),
        encoding='utf-8')
    return path


class TestReading(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        project, _, cls.tick = generate_code(write_project(cls.folder), cls.folder / 'out')[:3]
        cls.fields, cls.model = project.fields, project.model
        entry = next(item for item in cls.model['description']['signals'] if item['name'] == 'In_On')
        entry['enum'] = [[0, 'Off'], [1, 'On']]

    def encode(self, *steps, start=START, **more):
        path = self.folder / 'case.json'
        path.write_text(json.dumps({'steps': [*([start] if start else []), *steps], **more}), encoding='utf-8')
        out = self.folder / 'data'
        data, = prepare_replay([path], out, self.fields, 10, model=self.model, require_expected=False)
        columns = {name: unpack(values, 'float32' if 'Ratio' in name else 'uint16')
                   for name, (values, _) in dataset_columns(out / 'scenario-1.bin', self.fields).items()}
        return data, columns

    def problems(self, *steps, **options):
        with self.assertRaises(ValueError) as caught:
            self.encode(*steps, **options)
        return str(caught.exception)

    def test_an_input_keeps_its_value_until_it_is_set_again(self):
        data, columns = self.encode({'time_ms': 20, 'set': {'In_Level': 12.5, 'In_Cold': 80, 'In_On': 'On'}},
                                    {'time_ms': 40, 'set': {'In_Level': 0.1, 'In_Ratio': 0.1}}, duration_ms=60)
        self.assertEqual(columns['set.In_Level'], (0, 0, 125, 125, 1, 1))
        self.assertEqual(columns['set.In_Cold'], (0, 0, 40, 40, 40, 40))
        self.assertEqual(columns['set.In_On'], (0, 0, 1, 1, 1, 1))
        self.assertAlmostEqual(columns['set.In_Ratio'][5], 0.1, 6)
        self.assertEqual(columns['out.Nv.Value'], (1,) * 6)
        # What was held before it was set is an assumption, in the units of the test case.
        self.assertIn('input In_Cold is held at 100 until it is first set at 20 ms', data.notes)
        self.assertEqual(data.checks, [])
        self.assertFalse(data.judged(10))

    def test_the_run_ends_with_the_last_step_or_check(self):
        for spec, ticks in (({'equals': 1}, 3), ({'equals': 1, 'until_ms': 50}, 6), ({'min': 1, 'within_ms': 40}, 7)):
            data, _ = self.encode({'time_ms': 20, 'expect': {'Out_Level': spec}})
            self.assertEqual(data.ticks, ticks, spec)
        self.assertIn('must last 70 ms at least',
                      self.problems({'time_ms': 20, 'expect': {'Out_Level': {'min': 1, 'within_ms': 40}}},
                                    duration_ms=60))

    def test_limits_in_raw_values(self):
        def limits(name, spec):
            data, _ = self.encode({'time_ms': 10, 'expect': {name: spec}})
            return data.checks[0].low, data.checks[0].high

        self.assertEqual(limits('Out_Level', {'max': 50}), (None, 500))
        # Between two raw values the inner one counts, never one outside the limit.
        self.assertEqual(limits('Out_Level', {'min': 1.01, 'max': 1.99}), (11, 19))
        self.assertEqual(limits('Out_Level', {'equals': 5, 'tolerance': 0.25}), (48, 52))
        # Half a degree less per bit: the upper limit is the lower raw value.
        self.assertEqual(limits('Out_Cold', {'max': 80}), (40, None))
        self.assertEqual(limits('Out_Cold', {'min': 79.9, 'max': 81}), (38, 40))
        # 0.1 is the binary32 value that the code writes for 0.1, although that is larger.
        low, high = limits('Out_Ratio', {'max': 0.1})
        self.assertIsNone(low)
        self.assertGreater(high, 0.1)

    def test_a_falling_scaling_and_large_numbers(self):
        # Physical = -raw: a negative denominator turns the limits around as well.
        quantity = Quantity({'type': 'sint16', 'scaling': ['0', '1', '-1']}, {})
        self.assertEqual(Reader.between(quantity, 1, 5), [-5, -1])
        self.assertEqual(Reader.between(quantity, None, 5), [-5, None])
        self.assertEqual(Quantity({'type': 'uint32', 'scaling': None}, {}).show(4294967295), '4294967295')
        text = self.problems({'time_ms': 10, 'set': {'In_Ratio': 10**400},
                              'expect': {'Out_Ratio': {'max': 10**400}, 'Out_Level': {'equals': 1, 'tolerance': -1}}})
        self.assertIn('3 problems in the test case', text)

    def test_raw_values(self):
        data, columns = self.encode({'time_ms': 10, 'set': {'In_Level': {'raw': 7}, 'In_Cold': {'raw': 40}},
                                     'expect': {'Out_Level': {'equals': 7, 'raw': True},
                                                'Out_Cold': {'max': 40, 'raw': True}}})
        self.assertEqual((columns['set.In_Level'][1], columns['set.In_Cold'][1]), (7, 40))
        level, cold = data.checks
        self.assertEqual((level.low, level.high, level.text), (7, 7, '7 (raw)'))
        # A raw value of 40 at most is a temperature of 80 at least, which is what the scope draws.
        self.assertEqual((cold.low, cold.high, cold.limits), (None, 40, (80.0, None)))
        text = self.problems({'time_ms': 10, 'set': {'In_Level': {'raw': 7.5}, 'In_Cold': {'physical': 1}},
                              'expect': {'Out_Level': {'max': 1, 'raw': 1}}})
        for part in ('7.5 cannot be represented', 'unknown physical; allowed are raw', 'raw must be true or false'):
            self.assertIn(part, text)

    def test_every_problem_is_named(self):
        text = self.problems(
            {'time_ms': 10, 'set': {'In_Levle': 1, 'Out_Level': 1, 'In_Level': 0.05, 'In_Cold': 101, 'In_On': 2}},
            {'time_ms': 15, 'set': {}}, {'time_ms': 10, 'set': {}},
            {'time_ms': 20, 'set': {'In_On': 'Maybe', 'In_Level': 'On', 'In_Ratio': True, 'status.Nv': 1.5},
             'expect': {'Nothing': 1, 'Out_Level': {'equals': 1, 'max': 2}, 'Out_Cold': {'max': 1, 'min': 2},
                        'Out_Ratio': {'max': 1, 'tolerance': 1}}},
            {'time_ms': 30, 'expect': {'Out_Level': {'min': 1.01, 'max': 1.02}, 'Out_Cold': {},
                                       'Out_Ratio': {'max': 1, 'until_ms': 20}}},
            {'time_ms': 40, 'expects': {}}, start=None)
        self.assertIn('case.json: 21 problems in the test case\n', text)
        for part in ('step 1 (10 ms), set In_Levle: unknown signal In_Levle',
                     'set Out_Level: Out_Level is written by a component',
                     'set In_Level: 0.05 cannot be represented; the nearest values are 0 and 0.1',
                     'set In_Cold: 101 is outside the range -27.5 to 100', 'set In_On: 2 is outside the range 0 to 1',
                     'step 2: time_ms 15 is not a multiple of the base tick of 10 ms',
                     'step 3: time_ms 10 is not after the step before',
                     'set In_On: "Maybe" is not one of its texts (Off, On)',
                     'set In_Level: "On" is not one of its texts, it has none',
                     'set In_Ratio: true needs a boolean signal', 'set status.Nv: a status must be a whole number',
                     'expect Nothing: unknown signal Nothing', 'expect Out_Level: give either equals, or min and max',
                     'expect Out_Cold: min is above max', 'expect Out_Ratio: tolerance belongs to equals',
                     'the signal has no value between these limits', 'expect Out_Ratio: until_ms is before the step',
                     'step 6: unknown expects; allowed are time_ms, set, expect, comment',
                     'out.Nv.Value needs a value at 0 ms', 'status.Nv needs a value at 0 ms'):
            self.assertIn(part, text)
        for steps in ([], {}, 'x'):
            path = self.folder / 'case.json'
            path.write_text(json.dumps({'steps': steps}), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'steps must be a list'):
                prepare_replay([path], self.folder / 'data', self.fields, 10, model=self.model, require_expected=False)

    def test_a_test_case_needs_a_composition(self):
        path = self.folder / 'case.json'
        path.write_text(json.dumps({'steps': [START]}), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'needs a composition project'):
            prepare_replay([path], self.folder / 'data', self.fields, 10, require_expected=False)

    def test_point_span_and_reached(self):
        import struct

        columns = [column for column in self.model['columns'] if column['name'] == 'Out_Level']
        rows = struct.pack('<8H', 10, 10, 20, 30, 20, 10, 10, 10)

        def failed(spec, start=0):
            data, _ = self.encode(*([{'time_ms': start, 'expect': {'Out_Level': spec}}] if start else []),
                                  start=START if start else {**START, 'expect': {'Out_Level': spec}}, duration_ms=80)
            for item in data.checks:
                item.index = 0
            return judge(data.checks, rows, 8, columns, 10)

        self.assertEqual(failed(1), ({}, []))
        ticks, lines = failed(2)
        self.assertEqual((ticks, lines), ({0: [0]}, ['FAIL 0 ms Out_Level is 1, expected 2 (step 1)']))
        self.assertEqual(failed({'max': 2.5, 'until_ms': 70})[0], {0: [3]})
        ticks, lines = failed({'max': 1, 'until_ms': 70})
        self.assertEqual(ticks, {0: [2, 3, 4]})
        self.assertIn('expected at most 1; 3 ticks fail up to 40 ms', lines[0])
        self.assertEqual(failed({'equals': 3, 'within_ms': 30})[0], {})
        ticks, lines = failed({'equals': 3, 'within_ms': 20})
        self.assertEqual(ticks, {0: [2]})
        self.assertIn('expected 3 within 20 ms, never reached', lines[0])
        # Reached is judged from its own step on, not from an earlier time.
        self.assertEqual(failed({'equals': 3, 'within_ms': 30}, start=40)[0], {0: [7]})


class TestUnknownScaling(unittest.TestCase):
    """A number is never taken as physical where the import does not record how it relates to the raw value."""

    def problems(self, folder, *steps):
        project, _, tick = generate_code(folder / 'project.json', folder / 'out')[:3]
        path = folder / 'case.json'
        path.write_text(json.dumps({'steps': steps}), encoding='utf-8')
        try:
            data, = prepare_replay([path], folder / 'data', project.fields, 5, model=project.model,
                                   require_expected=False)
        except ValueError as exc:
            return str(exc)
        return data.checks

    def test_members_and_arguments_of_an_arxml_project(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp) / 'arxml'
            shutil.copytree(ROOT / 'examples' / 'arxml', folder)
            types = folder / 'types.arxml'
            text = types.read_text(encoding='utf-8')
            start = text.index('<SW-BASE-TYPE-REF', text.index('<SHORT-NAME>Small<')) if '<SW-BASE-TYPE-REF' in text \
                else text.index('<BASE-TYPE-REF', text.index('<SHORT-NAME>Small<'))
            method = ('<COMPU-METHOD><SHORT-NAME>Tens</SHORT-NAME><CATEGORY>LINEAR</CATEGORY><COMPU-INTERNAL-TO-PHYS>'
                      '<COMPU-SCALES><COMPU-SCALE><COMPU-RATIONAL-COEFFS><COMPU-NUMERATOR><V>0</V><V>10</V>'
                      '</COMPU-NUMERATOR><COMPU-DENOMINATOR><V>1</V></COMPU-DENOMINATOR></COMPU-RATIONAL-COEFFS>'
                      '</COMPU-SCALE></COMPU-SCALES></COMPU-INTERNAL-TO-PHYS></COMPU-METHOD>')
            text = text[:start] + '<COMPU-METHOD-REF DEST="COMPU-METHOD">/Types/Tens</COMPU-METHOD-REF>' + text[start:]
            types.write_text(text.replace('<ELEMENTS>', '<ELEMENTS>' + method, 1), encoding='utf-8')
            whole = {'Input_Data.code': 7, 'Input_Data.readings[0]': 1, 'Input_Data.readings[1]': 1}
            expected = {'cluster__source_Link_Data.code': {'max': 7},
                        'in.cluster__consumer.Remote.Adjust.sample.code': {'max': 10},
                        'out.cluster__consumer.Local.Adjust.state': {'max': 10}}
            answers = {'status.Remote_Adjust': 0, 'out.Remote_Adjust.state': 20,
                       'out.Remote_Adjust.result[0]': {'raw': 1}, 'out.Remote_Adjust.result[1]': {'raw': 1}}
            found = self.problems(folder, {'time_ms': 0, 'set': {**whole, **answers}, 'expect': expected})
            for name in [*whole, *expected]:
                self.assertRegex(found, rf'{re.escape(name)}: its physical scaling is not recorded; write the raw')
            self.assertIn('6 problems', found)
            checks = self.problems(folder, {
                'time_ms': 0, 'set': {**{name: {'raw': value} for name, value in whole.items()}, **answers},
                'expect': {name: {**spec, 'raw': True} for name, spec in expected.items()}})
            self.assertEqual([item.high for item in checks], [7, 10, 10], checks)


class TestRuns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name) / 'mapping'
        shutil.copytree(EXAMPLE, cls.folder)
        cls.work = Path(temp.name) / 'work', Path(temp.name) / 'cache'

    def run_cases(self, *names, options=()):
        return run(self.folder / 'project.json', '--work-dir', self.work[0], '--cache-dir', self.work[1], '--quiet',
                   *(item for name in names for item in ('--scenario', self.folder / name)), *options)

    def variant(self, name, change):
        spec = json.loads((self.folder / 'plug.json').read_text(encoding='utf-8'))
        change(spec)
        (self.folder / name).write_text(json.dumps(spec), encoding='utf-8')

    def test_pass_fail_and_nothing_expected(self):
        self.variant('bad.json', lambda spec: spec['steps'][2]['expect']['PP_Control_SpeedLimit'].update(max=70))
        self.variant('silent.json', lambda spec: [step.pop('expect', None) for step in spec['steps']])
        good = self.run_cases('plug.json')
        self.assertEqual(good.returncode, 0, good.stdout)
        self.assertIn('PASS 4 checks', good.stdout)
        self.assertNotIn('NOT CHECKED', good.stdout)
        silent = self.run_cases('silent.json')
        self.assertEqual(silent.returncode, 3, silent.stdout)
        self.assertIn('NOT CHECKED: the test case expects nothing', silent.stdout)

        junit = self.folder / 'junit.xml'
        batch = self.run_cases('bad.json', 'plug.json', 'silent.json', options=('--junit', junit))
        self.assertEqual(batch.returncode, 1, batch.stdout)
        failure = 'FAIL 200 ms PP_Control_SpeedLimit is 80, expected at most 70; 30 ticks fail up to 490 ms (step 3)'
        self.assertIn(f'1: {failure}', batch.stdout)
        self.assertIn('2: PASS 4 checks', batch.stdout)
        cases = ET.parse(junit).getroot().findall('testcase')
        self.assertEqual([[child.tag for child in case if child.tag in ('failure', 'skipped', 'error')]
                          for case in cases], [['failure'], [], ['skipped']])
        self.assertEqual(cases[0].find('failure').get('message'), failure)

    def test_result_and_baseline(self):
        self.variant('two.json', lambda spec: spec['steps'][3]['expect'].update(
            PP_Control_SpeedLimit={'equals': 5, 'within_ms': 20}))
        result = self.run_cases('two.json', options=('--save-result', self.folder / 'two.silrun'))
        self.assertEqual(result.returncode, 1, result.stdout)
        metadata, entries, _ = read(self.folder / 'two.silrun')
        self.assertEqual((metadata['verdict'], len(metadata['expected'])), ('FAIL', 1))
        item, = metadata['expected']
        self.assertEqual(unpack(entries[item['judged']], 'uint32'), (10, 52, 70))
        high = unpack(entries[item['high']], 'float64')
        self.assertEqual([tick for tick in range(100) if high[tick] == 80], list(range(20, 50)))
        self.assertEqual(unpack(entries[metadata['mismatches'][0]['data']], 'uint32'), (52,))

        saved = self.run_cases('plug.json', options=('--save-baseline', self.folder / 'base'))
        self.assertEqual(saved.returncode, 0, saved.stdout)
        same = self.run_cases('plug.json', options=('--baseline', self.folder / 'base'))
        self.assertIn('UNCHANGED', same.stdout)

    def test_junit_names_the_reason_of_the_comparison(self):
        """The test case passes and says so first; what decides is the comparison after it."""
        base = self.folder.parent / 'reasons'
        saved = self.run_cases('plug.json', options=('--save-baseline', base))
        self.assertEqual(saved.returncode, 0, saved.stdout)
        for name, tag, reason in (('slower', 'error', 'ERROR: cannot compare with the baseline'),
                                  ('lower', 'failure', 'CHANGED: first difference')):
            folder, junit = self.folder.parent / name, self.folder.parent / f'{name}.xml'
            shutil.copytree(EXAMPLE, folder)
            if name == 'slower':
                # Another input value, which the maximum of 80 allows as well.
                spec = json.loads((folder / 'plug.json').read_text(encoding='utf-8'))
                spec['steps'][2]['set']['RP_Vehicle_Speed'] = 90
                (folder / 'plug.json').write_text(json.dumps(spec), encoding='utf-8')
            else:
                # One bit less, which the tolerance allows but the baseline does not.
                code = (folder / 'control.c').read_text(encoding='utf-8')
                self.assertIn('? speed : limit)', code)
                (folder / 'control.c').write_text(code.replace('? speed : limit)', '? speed : limit - 1u)'),
                                                  encoding='utf-8')
            result = run(folder / 'project.json', '--quiet', '--scenario', folder / 'plug.json', '--baseline', base,
                         '--junit', junit)
            self.assertEqual(result.returncode, 1, result.stdout)
            self.assertIn('PASS 4 checks', result.stdout)
            message = ET.parse(junit).getroot().find(f'.//{tag}').get('message')
            self.assertTrue(message.startswith(reason), message)

    def test_the_warm_up_of_csv_scenarios_does_not_apply(self):
        result = self.run_cases('plug.json', options=('--warmup-ms', '100'))
        self.assertEqual(result.returncode, 1)
        self.assertIn('a test case says when it expects a value', result.stdout)


if __name__ == '__main__':
    unittest.main()
