import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate, load_manifest
from sil_arxml import ArxmlError


ROOT = Path(__file__).resolve().parents[1]
# One source for two instances: only the runnables are global, and each instance renames them.
WORKER = '''#include "Rte.h"

void Init(void)
{
    Rte_IrvWrite_Init_Count((Counter)(Rte_IrvRead_Init_Count() + 1u));
}

void Fast(void)
{
    uint16 step = 0;
    (void)Rte_Read_In_Step(&step);
    Rte_IrvWrite_Fast_Count((Counter)(Rte_IrvRead_Fast_Count() + step));
    (void)Rte_Write_Out_Latched(Rte_IrvRead_Fast_Latch());
    (void)Rte_Write_Out_Gain(Rte_IrvRead_Fast_Gain());
}

void Slow(void)
{
    Rte_IrvWrite_Slow_Latch(Rte_IrvRead_Slow_Count());
}
'''
COLUMNS = ('set.a_step', 'set.b_step', 'expect.irv.a.Count', 'expect.irv.a.Latch', 'expect.a_latched',
           'expect.irv.b.Count', 'expect.irv.b.Latch', 'expect.b_latched', 'expect.irv.a.Gain', 'expect.a_gain')
# Init raises both counts from 5 to 6. Instance a runs Fast before Slow, instance b runs Slow before Fast.
ROWS = ((1, 10, 7, 7, 0, 16, 6, 6, 1.5, 1.5),
        (1, 10, 8, 7, 7, 26, 6, 6, 1.5, 1.5),
        (1, 10, 9, 7, 7, 36, 6, 6, 1.5, 1.5),
        (1, 10, 10, 10, 7, 46, 36, 36, 1.5, 1.5))


def instance_spec():
    return {'sources': ['worker.c'],
            'sr': {'In.Step': {'direction': 'read', 'api': 'Rte_Read_In_Step'},
                   'Out.Latched': {'direction': 'write', 'api': 'Rte_Write_Out_Latched', 'type': 'Counter'},
                   'Out.Gain': {'direction': 'write', 'api': 'Rte_Write_Out_Gain', 'type': 'float32'}},
            'irv': {'Count': {'type': 'Counter', 'initial': 5,
                              'access': [['Init', 'read'], ['Init', 'write'], ['Fast', 'read'], ['Fast', 'write'],
                                         ['Slow', 'read']]},
                    'Latch': {'type': 'Counter', 'access': [['Slow', 'write'], ['Fast', 'read']]},
                    'Gain': {'type': 'float32', 'initial': 1.5, 'access': [['Fast', 'read']]}}}


def manifest():
    signals = {}
    for name in 'ab':
        signals[f'{name}_step'] = {'readers': [f'{name}.In.Step']}
        signals[f'{name}_latched'] = {'writer': f'{name}.Out.Latched', 'readers': []}
        signals[f'{name}_gain'] = {'writer': f'{name}.Out.Gain', 'readers': []}
    events = (('a', 'Init', 0, None), ('b', 'Init', 1, None), ('a', 'Fast', 10, 10), ('a', 'Slow', 11, 30),
              ('b', 'Slow', 20, 30), ('b', 'Fast', 21, 10))
    return {'types': {'Counter': {'kind': 'alias', 'target': 'uint8'},
                      'Pair': {'kind': 'array', 'element': 'uint8', 'length': 2}},
            'components': {name: instance_spec() for name in 'ab'},
            'signals': signals, 'services': {},
            'schedule': [{'instance': instance, 'runnable': runnable, 'order': order,
                          **({'event': 'init'} if period is None else {'event': 'periodic', 'period_ms': period})}
                         for instance, runnable, order, period in events],
            'scenario': 'normal.csv'}


def write_csv(path, columns, rows):
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['time_ms', *columns])
        writer.writerows([index * 10, *row] for index, row in enumerate(rows))


def run_case(project, *args):
    return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project), *map(str, args)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)


class TestIrvManifest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'project.json'
        self.csv = self.root / 'normal.csv'
        self.cfg = manifest()
        self.save()
        (self.root / 'worker.c').write_text(WORKER)
        write_csv(self.csv, COLUMNS, ROWS)

    def save(self):
        self.path.write_text(json.dumps(self.cfg))

    def test_replay_with_init_fast_and_slow_runnables(self):
        wrong = self.root / 'wrong.csv'
        write_csv(wrong, ('expect.irv.a.Count',), [(8,)])
        result = run_case(self.path, '--scenario', self.csv, '--scenario', wrong)
        self.assertNotEqual(result.returncode, 0)
        for line in ('0 ms expect.irv.a.Count=7 expected 7', '0 ms expect.irv.b.Latch=6 expected 6',
                     '30 ms expect.irv.b.Count=46 expected 46', '30 ms expect.a_latched=7 expected 7',
                     '30 ms expect.b_latched=36 expected 36', '0 ms expect.irv.a.Gain=1.5 expected 1.5',
                     # The failing scenario sets no step, so the count stays where init left it.
                     '0 ms expect.irv.a.Count=6 expected 8'):
            self.assertIn(line, result.stdout)
        # The first scenario passes and the second one fails on the cell value.
        self.assertEqual(result.stdout.count(': PASS'), 1, result.stdout)
        self.assertIn('  inter-runnable variable a.Gain is never written, held at 1.5\n'
                      '  inter-runnable variable b.Gain is never written, held at 1.5\n', result.stdout)
        self.assertNotIn('inter-runnable variable a.Count', result.stdout)

    def test_there_is_no_set_column(self):
        write_csv(self.csv, ('set.irv.a.Count', 'expect.irv.a.Count'), [(1, 1)])
        with self.assertRaisesRegex(ValueError, 'Unknown field'):
            generate(self.path, self.root / 'generated')

    def test_rejected_variables(self):
        cases = (
            ('Aggregate inter-runnable variable a.Count', {'type': 'Pair', 'access': []}),
            ('Duplicate read access of a.Count by Fast', {'access': [['Fast', 'read'], ['Fast', 'read']]}),
            ('Invalid access', {'access': [['Fast', 'modify']]}),
            ('Invalid access', {'access': ['Fast']}),
            ('Invalid identifier', {'access': [['Fa st', 'read']]}),
            ('Invalid access list of a.Count', {'access': 'Fast'}),
            ('Invalid value 256', {'type': 'uint8', 'initial': 256, 'access': []}),
            ('Invalid manifest object', {'type': 'uint8'}),
            ('Unresolved implementation type', {'type': 'Missing', 'access': []}))
        for error, spec in cases:
            with self.subTest(error=error, spec=spec):
                self.cfg = manifest()
                self.cfg['components']['a']['irv']['Count'] = spec
                self.save()
                with self.assertRaisesRegex(ValueError, error):
                    generate(self.path, self.root / 'generated')


def named(tag, name, body=''):
    return f'<{tag}><SHORT-NAME>{name}</SHORT-NAME>{body}</{tag}>'


def ref(tag, dest, name):
    return f'<{tag} DEST="{dest}">/P/{name}</{tag}>'


def data_props(body):
    return ('<SW-DATA-DEF-PROPS><SW-DATA-DEF-PROPS-VARIANTS><SW-DATA-DEF-PROPS-CONDITIONAL>'
            f'{body}</SW-DATA-DEF-PROPS-CONDITIONAL></SW-DATA-DEF-PROPS-VARIANTS></SW-DATA-DEF-PROPS>')


def numerical(value):
    return f'<NUMERICAL-VALUE-SPECIFICATION><VALUE>{value}</VALUE></NUMERICAL-VALUE-SPECIFICATION>'


def physical(value):
    return ('<APPLICATION-VALUE-SPECIFICATION><CATEGORY>VALUE</CATEGORY><SW-VALUE-CONT><SW-VALUES-PHYS>'
            f'<V>{value}</V></SW-VALUES-PHYS></SW-VALUE-CONT></APPLICATION-VALUE-SPECIFICATION>')


def variable(name, type_ref, value):
    initial = '' if value is None else f'<INIT-VALUE>{value}</INIT-VALUE>'
    return named('VARIABLE-DATA-PROTOTYPE', name, type_ref + initial)


def access(name, target):
    return named('VARIABLE-ACCESS', name, '<ACCESSED-VARIABLE>'
                 + ref('LOCAL-VARIABLE-REF', 'VARIABLE-DATA-PROTOTYPE', target) + '</ACCESSED-VARIABLE>')


IMPLEMENTATION = ('TYPE-TREF', 'IMPLEMENTATION-DATA-TYPE')
LIMIT_TYPE = ref('TYPE-TREF', 'APPLICATION-PRIMITIVE-DATA-TYPE', 'Temperature')
COUNT_TYPE = ref(*IMPLEMENTATION, 'Small')
WRITE_INIT = access('InitWrite', 'Ctl/B/Count')
READ_COUNT = access('StepRead', 'Ctl/B/Count')


def arxml_model(limit=physical('25'), count=numerical('3')):
    """A controller whose runnable short names differ from their symbols."""
    def implementation(name, size):
        base = named('SW-BASE-TYPE', f'Base{size}',
                     f'<BASE-TYPE-SIZE>{size}</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>NONE</BASE-TYPE-ENCODING>')
        return base + named('IMPLEMENTATION-DATA-TYPE', name, '<CATEGORY>VALUE</CATEGORY>' + data_props(
            ref('BASE-TYPE-REF', 'SW-BASE-TYPE', f'Base{size}')))

    record = named('IMPLEMENTATION-DATA-TYPE', 'Record', '<CATEGORY>STRUCTURE</CATEGORY><SUB-ELEMENTS>'
                   + named('IMPLEMENTATION-DATA-TYPE-ELEMENT', 'low', '<CATEGORY>TYPE_REFERENCE</CATEGORY>'
                           + data_props(ref('IMPLEMENTATION-DATA-TYPE-REF', 'IMPLEMENTATION-DATA-TYPE', 'Value')))
                   + '</SUB-ELEMENTS>')
    # phys = -40 + 0.1 * raw
    scale = named('COMPU-METHOD', 'Scale', '<CATEGORY>LINEAR</CATEGORY><COMPU-INTERNAL-TO-PHYS><COMPU-SCALES>'
                  '<COMPU-SCALE><COMPU-RATIONAL-COEFFS><COMPU-NUMERATOR><V>-40</V><V>0.1</V></COMPU-NUMERATOR>'
                  '<COMPU-DENOMINATOR><V>1</V></COMPU-DENOMINATOR></COMPU-RATIONAL-COEFFS></COMPU-SCALE>'
                  '</COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>')
    application = named('APPLICATION-PRIMITIVE-DATA-TYPE', 'Temperature',
                        data_props(ref('COMPU-METHOD-REF', 'COMPU-METHOD', 'Scale')))
    mapping = named('DATA-TYPE-MAPPING-SET', 'Maps', '<DATA-TYPE-MAPS><DATA-TYPE-MAP>'
                    + ref('APPLICATION-DATA-TYPE-REF', 'APPLICATION-PRIMITIVE-DATA-TYPE', 'Temperature')
                    + ref('IMPLEMENTATION-DATA-TYPE-REF', 'IMPLEMENTATION-DATA-TYPE', 'Value')
                    + '</DATA-TYPE-MAP></DATA-TYPE-MAPS>')
    interface = named('SENDER-RECEIVER-INTERFACE', 'If', '<DATA-ELEMENTS>'
                      + variable('Value', ref(*IMPLEMENTATION, 'Value'), None) + '</DATA-ELEMENTS>')
    port = named('P-PORT-PROTOTYPE', 'Out', ref('PROVIDED-INTERFACE-TREF', 'SENDER-RECEIVER-INTERFACE', 'If'))
    events = ('<EVENTS>'
              + named('INIT-EVENT', 'Init', ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', 'Ctl/B/RunInit'))
              + named('TIMING-EVENT', 'Tick', ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', 'Ctl/B/RunStep')
                      + '<PERIOD>0.01</PERIOD>') + '</EVENTS>')
    variables = ('<EXPLICIT-INTER-RUNNABLE-VARIABLES>' + variable('Limit', LIMIT_TYPE, limit)
                 + variable('Count', COUNT_TYPE, count) + '</EXPLICIT-INTER-RUNNABLE-VARIABLES>')
    send = named('VARIABLE-ACCESS', 'Send', '<ACCESSED-VARIABLE><AUTOSAR-VARIABLE-IREF>'
                 + ref('PORT-PROTOTYPE-REF', 'P-PORT-PROTOTYPE', 'Ctl/Out')
                 + ref('TARGET-DATA-PROTOTYPE-REF', 'VARIABLE-DATA-PROTOTYPE', 'If/Value')
                 + '</AUTOSAR-VARIABLE-IREF></ACCESSED-VARIABLE>')
    runnables = ('<RUNNABLES>'
                 + named('RUNNABLE-ENTITY', 'RunInit', '<SYMBOL>Ctl_Init</SYMBOL>'
                         f'<WRITTEN-LOCAL-VARIABLES>{WRITE_INIT}</WRITTEN-LOCAL-VARIABLES>')
                 + named('RUNNABLE-ENTITY', 'RunStep', f'<DATA-SEND-POINTS>{send}</DATA-SEND-POINTS>'
                         f'<READ-LOCAL-VARIABLES>{READ_COUNT}{access("LimitRead", "Ctl/B/Limit")}'
                         '</READ-LOCAL-VARIABLES><SYMBOL>Ctl_Step</SYMBOL><WRITTEN-LOCAL-VARIABLES>'
                         + access('StepWrite', 'Ctl/B/Count') + '</WRITTEN-LOCAL-VARIABLES>')
                 + '</RUNNABLES>')
    component = named('APPLICATION-SW-COMPONENT-TYPE', 'Ctl', f'<PORTS>{port}</PORTS><INTERNAL-BEHAVIORS>'
                      + named('SWC-INTERNAL-BEHAVIOR', 'B', events + variables + runnables) + '</INTERNAL-BEHAVIORS>')
    # Never instantiated: only its variable exists, to be referenced from the wrong component.
    other = named('APPLICATION-SW-COMPONENT-TYPE', 'Other', '<INTERNAL-BEHAVIORS>' + named(
        'SWC-INTERNAL-BEHAVIOR', 'B', '<EXPLICIT-INTER-RUNNABLE-VARIABLES>' + variable('Foreign', COUNT_TYPE, None)
        + '</EXPLICIT-INTER-RUNNABLE-VARIABLES>') + '</INTERNAL-BEHAVIORS>')
    root_port = named('P-PORT-PROTOTYPE', 'Result',
                      ref('PROVIDED-INTERFACE-TREF', 'SENDER-RECEIVER-INTERFACE', 'If'))
    delegation = named('DELEGATION-SW-CONNECTOR', 'Delegate', '<INNER-PORT-IREF><P-PORT-IN-COMPOSITION-INSTANCE-REF>'
                       + ref('CONTEXT-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', 'Top/ctl')
                       + ref('TARGET-P-PORT-REF', 'P-PORT-PROTOTYPE', 'Ctl/Out')
                       + '</P-PORT-IN-COMPOSITION-INSTANCE-REF></INNER-PORT-IREF>'
                       + ref('OUTER-PORT-REF', 'P-PORT-PROTOTYPE', 'Top/Result'))
    top = named('COMPOSITION-SW-COMPONENT-TYPE', 'Top', f'<PORTS>{root_port}</PORTS><COMPONENTS>'
                + named('SW-COMPONENT-PROTOTYPE', 'ctl', ref('TYPE-TREF', 'APPLICATION-SW-COMPONENT-TYPE', 'Ctl'))
                + f'</COMPONENTS><CONNECTORS>{delegation}</CONNECTORS>')
    elements = (implementation('Value', 16) + implementation('Small', 8) + record + scale + application + mapping
                + interface + component + other + top)
    return ('<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>'
            + named('AR-PACKAGE', 'P', f'<ELEMENTS>{elements}</ELEMENTS>') + '</AR-PACKAGES></AUTOSAR>')


CONTROLLER = '''#include "Rte.h"

void Ctl_Init(void)
{
    Rte_IrvWrite_RunInit_Count(10u);
}

void Ctl_Step(void)
{
    Small count = Rte_IrvRead_RunStep_Count();
    Rte_IrvWrite_RunStep_Count((Small)(count + 1u));
    (void)Rte_Write_Out_Value((Value)(Rte_IrvRead_RunStep_Limit() + count));
}
'''


class TestIrvArxml(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'project.json'
        self.model = self.root / 'model.arxml'
        self.model.write_text(arxml_model())
        self.cfg = {'arxml': ['model.arxml'], 'composition': '/P/Top',
                    'instances': {'ctl': {'sources': ['ctl.c']}},
                    'schedule': [{'instance': 'ctl', 'event': 'Init', 'order': 0},
                                 {'instance': 'ctl', 'event': 'Tick', 'order': 1}],
                    'scenario': 'normal.csv'}
        self.save()
        (self.root / 'ctl.c').write_text(CONTROLLER)

    def save(self):
        self.path.write_text(json.dumps(self.cfg))

    def variables(self):
        return load_manifest(self.path)['components']['ctl']['irv']

    def problems(self, *patterns):
        with self.assertRaises(ArxmlError) as raised:
            load_manifest(self.path)
        errors = getattr(raised.exception, 'errors', [raised.exception])
        self.assertEqual(len(errors), len(patterns), str(raised.exception))
        for error, pattern in zip(errors, patterns):
            self.assertRegex(str(error), pattern)

    def mutate(self, old, new):
        text = arxml_model()
        self.assertIn(old, text)
        self.model.write_text(text.replace(old, new, 1))

    def test_import_and_replay(self):
        # (25 + 40) / 0.1 = 650, and the access lists use the short names of the runnables.
        self.assertEqual(self.variables(), {
            'Limit': {'type': 'Value', 'initial': 650, 'access': [['RunStep', 'read']]},
            'Count': {'type': 'Small', 'initial': 3,
                      'access': [['RunInit', 'write'], ['RunStep', 'read'], ['RunStep', 'write']]}})
        write_csv(self.root / 'normal.csv', ('expect.Result_Value', 'expect.irv.ctl.Count'), [(660, 11), (661, 12)])
        exported = self.root / 'resolved.json'
        result = run_case(self.path, '--export-manifest', exported)
        self.assertEqual(result.returncode, 0, result.stdout)
        result = run_case(exported)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('10 ms expect.Result_Value=661 expected 661', result.stdout)
        self.assertIn('  inter-runnable variable ctl.Limit is never written, held at 650\n', result.stdout)

    def test_rejected_accesses(self):
        cases = (
            ('/P/Ctl/B/Count</LOCAL-VARIABLE-REF>', '/P/Ctl/B/Missing</LOCAL-VARIABLE-REF>',
             r'Unresolved reference /P/Ctl/B/Missing'),
            ('/P/Ctl/B/Count</LOCAL-VARIABLE-REF>', '/P/Other/B/Foreign</LOCAL-VARIABLE-REF>',
             r'/P/Other/B/Foreign is not an explicit inter-runnable variable of this component'),
            (READ_COUNT, READ_COUNT + access('Again', 'Ctl/B/Count'),
             r'Duplicate read access of /P/Ctl/B/Count'),
            (COUNT_TYPE, ref(*IMPLEMENTATION, 'Record'), r'aggregate inter-runnable variable type Record'))
        for old, new, pattern in cases:
            with self.subTest(pattern=pattern):
                self.mutate(old, new)
                self.problems(rf'model\.arxml:\d+: .*{pattern}')

    def test_implicit_variables_are_rejected(self):
        text = arxml_model().replace('EXPLICIT-INTER-RUNNABLE-VARIABLES', 'IMPLICIT-INTER-RUNNABLE-VARIABLES')
        self.model.write_text(text)
        self.problems(r'model\.arxml:\d+: Unsupported feature IMPLICIT-INTER-RUNNABLE-VARIABLES')

    def test_initial_values_and_sidecar(self):
        self.model.write_text(arxml_model(count=None))
        self.assertNotIn('initial', self.variables()['Count'])
        self.model.write_text(arxml_model())
        self.cfg['initials'] = {'ctl_Limit': 650, 'ctl_Count': 3}
        self.save()
        self.assertEqual(self.variables()['Limit']['initial'], 650)
        self.cfg['initials'] = {'ctl_Limit': 1}
        self.save()
        self.problems(r'model\.arxml:\d+: Sidecar conflicts with ARXML initial value')
        self.cfg['initials'] = {'ctl_Nope': 1}
        self.save()
        self.problems(r"Unknown initial signals \['ctl_Nope'\]")

        self.model.write_text(arxml_model(limit='<ARRAY-VALUE-SPECIFICATION/>'))
        del self.cfg['initials']
        self.save()
        self.problems(r'model\.arxml:\d+: Unsupported ARXML initial value')
        self.cfg['initials'] = {'ctl_Limit': 7}
        self.save()
        self.assertEqual(self.variables()['Limit']['initial'], 7)


if __name__ == '__main__':
    unittest.main()
