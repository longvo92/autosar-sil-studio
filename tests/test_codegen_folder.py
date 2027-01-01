"""A synthetic codegen tree: own C code that imitates the include structure of generated code."""
import csv
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from sil_codegen import generate, load_manifest
from sil_arxml import ArxmlError
from sil_build import direct_commands, generate_workspace, git_notes, input_hash, source_directory
from sil_sources import follow


ROOT = Path(__file__).resolve().parents[1]


def named(tag, name, body='', uuid=''):
    attribute = f' UUID="{uuid}"' if uuid else ''
    return f'<{tag}{attribute}><SHORT-NAME>{name}</SHORT-NAME>{body}</{tag}>'


def ref(tag, dest, path):
    return f'<{tag} DEST="{dest}">{path}</{tag}>'


def data_props(body):
    return ('<SW-DATA-DEF-PROPS><SW-DATA-DEF-PROPS-VARIANTS><SW-DATA-DEF-PROPS-CONDITIONAL>'
            f'{body}</SW-DATA-DEF-PROPS-CONDITIONAL></SW-DATA-DEF-PROPS-VARIANTS></SW-DATA-DEF-PROPS>')


def document(package, elements, comment='composition export'):
    return (f'<!-- {comment} -->\n<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>\n'
            + named('AR-PACKAGE', package, '<ELEMENTS>\n' + '\n'.join(elements) + '\n</ELEMENTS>')
            + '\n</AR-PACKAGES></AUTOSAR>\n')


def scale(low, high=None, vt=None, symbol=None, label=None):
    high = low if high is None else high
    return ('<COMPU-SCALE>' + (f'<SHORT-LABEL>{label}</SHORT-LABEL>' if label else '')
            + (f'<SYMBOL>{symbol}</SYMBOL>' if symbol else '')
            + f'<LOWER-LIMIT INTERVAL-TYPE="CLOSED">{low}</LOWER-LIMIT>'
            f'<UPPER-LIMIT INTERVAL-TYPE="CLOSED">{high}</UPPER-LIMIT>'
            + (f'<COMPU-CONST><VT>{vt}</VT></COMPU-CONST>' if vt else '') + '</COMPU-SCALE>')


def texttable(name, scales):
    return named('COMPU-METHOD', name, '<CATEGORY>TEXTTABLE</CATEGORY><COMPU-INTERNAL-TO-PHYS><COMPU-SCALES>'
                 + ''.join(scales) + '</COMPU-SCALES></COMPU-INTERNAL-TO-PHYS>')


EVENT_SCALES = (scale(0, vt='DEM_EVENT_STATUS_PASSED'), scale(1, vt='DEM_EVENT_STATUS_FAILED'),
                scale(2, vt='pre passed', symbol='DEM_SYMBOL_PREPASSED'),
                scale(3, vt='pre failed', label='DEM_LABEL_PREFAILED'), scale(4, vt='no usable name'),
                scale(5, 7, vt='DEM_RANGE'), scale(8, vt='default'), scale(9, vt='FALSE'))
BASES = {'uint8': ('8', 'NONE'), 'uint16': ('16', 'NONE'), 'sint16': ('16', '2C'), 'float32': ('32', 'IEEE754'),
         'boolean': ('8', 'BOOLEAN')}


def implementation(name, base, method=None, extra=''):
    body = ref('BASE-TYPE-REF', 'SW-BASE-TYPE', f'/Types/{base}Base')
    if method:
        body += ref('COMPU-METHOD-REF', 'COMPU-METHOD', f'/Types/{method}')
    return named('IMPLEMENTATION-DATA-TYPE', name, '<CATEGORY>VALUE</CATEGORY>' + data_props(body + extra))


def types_document(event_scales=EVENT_SCALES):
    qualifier = '<ADDITIONAL-NATIVE-TYPE-QUALIFIER>const volatile</ADDITIONAL-NATIVE-TYPE-QUALIFIER>'
    elements = [named('SW-BASE-TYPE', f'{name}Base',
                      f'<BASE-TYPE-SIZE>{size}</BASE-TYPE-SIZE><BASE-TYPE-ENCODING>{encoding}</BASE-TYPE-ENCODING>')
                for name, (size, encoding) in BASES.items()]
    elements += [implementation(name, name) for name in BASES]
    elements += [implementation('Command_T', 'sint16'), implementation('Event_T', 'uint8', 'Events'),
                 implementation('Cal_T_volatile_const', 'uint16', extra=qualifier),
                 implementation('Mode_T', 'uint8'), implementation('Offset_T', 'sint16'),
                 texttable('Events', event_scales),
                 named('APPLICATION-PRIMITIVE-DATA-TYPE', 'AppGain'),
                 named('DATA-TYPE-MAPPING-SET', 'Maps', '<DATA-TYPE-MAPS><DATA-TYPE-MAP>'
                       + ref('APPLICATION-DATA-TYPE-REF', 'APPLICATION-PRIMITIVE-DATA-TYPE', '/Types/AppGain')
                       + ref('IMPLEMENTATION-DATA-TYPE-REF', 'IMPLEMENTATION-DATA-TYPE',
                             '/Types/Cal_T_volatile_const') + '</DATA-TYPE-MAP></DATA-TYPE-MAPS>')]
    return document('Types', elements)


def implementation_ref(tag, name):
    return ref(tag, 'IMPLEMENTATION-DATA-TYPE', f'/Types/{name}')


def interfaces_document():
    def sender_receiver(name, type_name):
        return named('SENDER-RECEIVER-INTERFACE', name, '<DATA-ELEMENTS>' + named(
            'VARIABLE-DATA-PROTOTYPE', 'Value', implementation_ref('TYPE-TREF', type_name)) + '</DATA-ELEMENTS>')

    argument = named('ARGUMENT-DATA-PROTOTYPE', 'EventStatus',
                     implementation_ref('TYPE-TREF', 'Event_T') + '<DIRECTION>IN</DIRECTION>')
    operations = (named('CLIENT-SERVER-OPERATION', 'SetEventStatus', f'<ARGUMENTS>{argument}</ARGUMENTS>')
                  + named('CLIENT-SERVER-OPERATION', 'ResetEventStatus'))
    return document('If', [sender_receiver('Speed', 'float32'), sender_receiver('Command', 'Command_T'),
                           named('CLIENT-SERVER-INTERFACE', 'Dem', f'<OPERATIONS>{operations}</OPERATIONS>')])


def port(tag, name, interface):
    kind = 'CLIENT-SERVER-INTERFACE' if interface == 'Dem' else 'SENDER-RECEIVER-INTERFACE'
    side = 'PROVIDED' if tag.startswith('P') else 'REQUIRED'
    return named(tag, name, ref(f'{side}-INTERFACE-TREF', kind, f'/If/{interface}'))


def variable_access(component, port_tag, port_name, interface):
    return named('VARIABLE-ACCESS', f'Access_{port_name}', '<ACCESSED-VARIABLE><AUTOSAR-VARIABLE-IREF>'
                 + ref('PORT-PROTOTYPE-REF', port_tag, f'/Swc/{component}/{port_name}')
                 + ref('TARGET-DATA-PROTOTYPE-REF', 'VARIABLE-DATA-PROTOTYPE', f'/If/{interface}/Value')
                 + '</AUTOSAR-VARIABLE-IREF></ACCESSED-VARIABLE>')


def local_access(component, name):
    return named('VARIABLE-ACCESS', f'Local_{name}', '<ACCESSED-VARIABLE>'
                 + ref('LOCAL-VARIABLE-REF', 'VARIABLE-DATA-PROTOTYPE', f'/Swc/{component}/B/{name}')
                 + '</ACCESSED-VARIABLE>')


def events(component):
    def start(runnable):
        return ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', f'/Swc/{component}/B/{runnable}')

    return ('<EVENTS>' + named('INIT-EVENT', f'Init{component}', start(f'{component}_Init'))
            + named('TIMING-EVENT', f'Step{component}', start(f'{component}_Step') + '<PERIOD>0.01</PERIOD>')
            + '</EVENTS>')


def runnable(name, body=''):
    return named('RUNNABLE-ENTITY', name, f'{body}<SYMBOL>{name}</SYMBOL>')


def component(name, ports, behavior):
    return named('APPLICATION-SW-COMPONENT-TYPE', name, f'<PORTS>{ports}</PORTS><INTERNAL-BEHAVIORS>'
                 + named('SWC-INTERNAL-BEHAVIOR', 'B', behavior) + '</INTERNAL-BEHAVIORS>', uuid=f'{name}-uuid')


def sensor_component():
    step = (f'<DATA-RECEIVE-POINT-BY-ARGUMENTS>{variable_access("Sensor", "R-PORT-PROTOTYPE", "In", "Speed")}'
            '</DATA-RECEIVE-POINT-BY-ARGUMENTS><DATA-SEND-POINTS>'
            f'{variable_access("Sensor", "P-PORT-PROTOTYPE", "Speed", "Speed")}</DATA-SEND-POINTS>')
    behavior = events('Sensor') + '<RUNNABLES>' + runnable('Sensor_Init') + runnable('Sensor_Step', step) + '</RUNNABLES>'
    return component('Sensor', port('R-PORT-PROTOTYPE', 'In', 'Speed') + port('P-PORT-PROTOTYPE', 'Speed', 'Speed'),
                     behavior)


def control_component(variables=True):
    """variables=False leaves the inter-runnable variable out, for tests of other features."""
    memories = ('<CONSTANT-MEMORYS>' + named(
        'PARAMETER-DATA-PROTOTYPE', 'GAIN_C',
        ref('TYPE-TREF', 'APPLICATION-PRIMITIVE-DATA-TYPE', '/Types/AppGain')) + '</CONSTANT-MEMORYS>'
        + '<STATIC-MEMORYS>' + named('VARIABLE-DATA-PROTOTYPE', 'Control_Offset',
                                     implementation_ref('TYPE-TREF', 'Offset_T')) + '</STATIC-MEMORYS>'
        + '<INCLUDED-DATA-TYPE-SETS><INCLUDED-DATA-TYPE-SET><DATA-TYPE-REFS>'
        + implementation_ref('DATA-TYPE-REF', 'Mode_T')
        + '</DATA-TYPE-REFS></INCLUDED-DATA-TYPE-SET></INCLUDED-DATA-TYPE-SETS>')
    irv = ('<EXPLICIT-INTER-RUNNABLE-VARIABLES>' + named('VARIABLE-DATA-PROTOTYPE', 'Factor',
                                                         implementation_ref('TYPE-TREF', 'float32'))
           + '</EXPLICIT-INTER-RUNNABLE-VARIABLES>') if variables else ''
    call = ('<SERVER-CALL-POINTS>' + named(
        'SYNCHRONOUS-SERVER-CALL-POINT', 'Report', '<OPERATION-IREF>'
        + ref('CONTEXT-R-PORT-REF', 'R-PORT-PROTOTYPE', '/Swc/Control/Dem')
        + ref('TARGET-REQUIRED-OPERATION-REF', 'CLIENT-SERVER-OPERATION', '/If/Dem/SetEventStatus')
        + '</OPERATION-IREF>') + '</SERVER-CALL-POINTS>')
    init = (f'<WRITTEN-LOCAL-VARIABLES>{local_access("Control", "Factor")}</WRITTEN-LOCAL-VARIABLES>'
            if variables else '')
    step = (f'<DATA-RECEIVE-POINT-BY-ARGUMENTS>{variable_access("Control", "R-PORT-PROTOTYPE", "Speed", "Speed")}'
            '</DATA-RECEIVE-POINT-BY-ARGUMENTS><DATA-SEND-POINTS>'
            f'{variable_access("Control", "P-PORT-PROTOTYPE", "Command", "Command")}</DATA-SEND-POINTS>'
            + (f'<READ-LOCAL-VARIABLES>{local_access("Control", "Factor")}</READ-LOCAL-VARIABLES>' if variables
               else '') + call)
    behavior = (memories + irv + events('Control') + '<RUNNABLES>' + runnable('Control_Init', init)
                + runnable('Control_Step', step) + '</RUNNABLES>')
    ports = (port('R-PORT-PROTOTYPE', 'Speed', 'Speed') + port('P-PORT-PROTOTYPE', 'Command', 'Command')
             + port('R-PORT-PROTOTYPE', 'Dem', 'Dem'))
    return component('Control', ports, behavior)


def composition_document():
    types = {'sensor': 'Sensor', 'control': 'Control'}

    def inner(tag, instance, port_tag, port_name):
        return (ref('CONTEXT-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', f'/Swc/Top/{instance}')
                + ref(tag, port_tag, f'/Swc/{types[instance]}/{port_name}'))

    def delegation(name, instance, port_tag, port_name, outer):
        side = port_tag[0]
        return named('DELEGATION-SW-CONNECTOR', name, f'<INNER-PORT-IREF><{side}-PORT-IN-COMPOSITION-INSTANCE-REF>'
                     + inner(f'TARGET-{side}-PORT-REF', instance, port_tag, port_name)
                     + f'</{side}-PORT-IN-COMPOSITION-INSTANCE-REF></INNER-PORT-IREF>'
                     + ref('OUTER-PORT-REF', port_tag, f'/Swc/Top/{outer}'))

    assembly = named('ASSEMBLY-SW-CONNECTOR', 'SpeedLink', '<PROVIDER-IREF>'
                     + inner('TARGET-P-PORT-REF', 'sensor', 'P-PORT-PROTOTYPE', 'Speed') + '</PROVIDER-IREF>'
                     '<REQUESTER-IREF>' + inner('TARGET-R-PORT-REF', 'control', 'R-PORT-PROTOTYPE', 'Speed')
                     + '</REQUESTER-IREF>')
    prototypes = ''.join(named('SW-COMPONENT-PROTOTYPE', instance,
                               ref('TYPE-TREF', 'APPLICATION-SW-COMPONENT-TYPE', f'/Swc/{name}'))
                         for instance, name in types.items())
    top = named('COMPOSITION-SW-COMPONENT-TYPE', 'Top', '<PORTS>' + port('R-PORT-PROTOTYPE', 'Raw', 'Speed')
                + port('P-PORT-PROTOTYPE', 'Command', 'Command') + f'</PORTS><COMPONENTS>{prototypes}</COMPONENTS>'
                '<CONNECTORS>' + delegation('RawIn', 'sensor', 'R-PORT-PROTOTYPE', 'In', 'Raw') + assembly
                + delegation('CommandOut', 'control', 'P-PORT-PROTOTYPE', 'Command', 'Command') + '</CONNECTORS>')
    return document('Swc', [top])


COLUMNS = ('set.Raw_Value', 'expect.Command_Value', 'expect.irv.control.Factor',
           'expect.count.control.Dem.SetEventStatus', 'expect.in.control.Dem.SetEventStatus.EventStatus')
# Command is the looked-up factor, 1.0 at 0 down to 0.5 at 100, times the gain of 10.
ROWS = ((0, 10, 1, 1, 0), (50, 8, 1, 1, 0), (100, 5, 1, 1, 0), (200, 5, 1, 1, 1))
SCHEDULE = [{'instance': instance, 'event': f'{kind}{name}', 'order': order}
            for order, (instance, name, kind) in enumerate((
                ('sensor', 'Sensor', 'Init'), ('control', 'Control', 'Init'),
                ('sensor', 'Sensor', 'Step'), ('control', 'Control', 'Step')))]


def write_csv(path, columns, rows):
    with path.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.writer(stream)
        writer.writerow(['time_ms', *columns])
        writer.writerows([index * 10, *row] for index, row in enumerate(rows))


def write_files(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')


def run_case(project, *args):
    # Build tools print paths in their own code page.
    return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(project), *map(str, args)],
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')


def write_architecture(folder, variables=True):
    write_files(folder, {'types.arxml': types_document(), 'interfaces.arxml': interfaces_document(),
                         'composition.arxml': composition_document(),
                         'Sensor_component.arxml': document('Swc', [sensor_component()]),
                         'Control_component.arxml': document('Swc', [control_component(variables)])})


# Uses what the build has to provide: the standard headers, memory maps and enumeration constants.
HEADER_USER = '''#include "Platform_Types.h"
#include "Std_Types.h"
#include "Compiler.h"
#include "Rte.h"
#include <limits.h>

#if ( USHRT_MAX != (0xFFFFU) )
#error unexpected word size
#endif

#define Worker_START_SEC_CONST
#include "Worker_MemMap.h"
static CONST(uint16, Worker_CONST) offset = 100u;
#define Worker_STOP_SEC_CONST
#include "Worker_MemMap.h"
#include "MemMap.h"
#include "local.h"

FUNC(void, Worker_CODE) Step(void)
{
    VAR(uint16, AUTOMATIC) value = 0u;
    P2CONST(uint16, AUTOMATIC, Worker_CONST) source = &offset;
    sint64 wide = 4000000000;
    uint64 wider = 1u;
    float64 ratio = 0.5;
    boolean ready = TRUE;

    if (Rte_Read_In_Value(&value) != RTE_E_OK || ready == FALSE || source == NULL_PTR) {
        return;
    }
    (void)Rte_Write_Out_Value((uint16)(value + *source + MODE_ACTIVE + LOCAL_STEP + (uint16)(ratio * 2.0)
                                       + (uint16)(wide - 3999999999 + (sint64)wider)));
}
'''


class TestStandardHeaders(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'project.json'
        self.cfg = {
            'constants': {'MODE_ACTIVE': 7, 'MODE_NEGATIVE': -5, 'MODE_WIDE': 4294967295, 'E_OK': 0},
            'components': {'worker': {'sources': ['worker.c'], 'sr': {
                'In.Value': {'direction': 'read', 'api': 'Rte_Read_In_Value'},
                'Out.Value': {'direction': 'write', 'api': 'Rte_Write_Out_Value'}}}},
            'signals': {'input': {'readers': ['worker.In.Value']},
                        'output': {'writer': 'worker.Out.Value', 'readers': []}},
            'services': {},
            'schedule': [{'instance': 'worker', 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10, 'order': 0}],
            'scenario': 'normal.csv'}
        write_files(self.root, {'worker.c': HEADER_USER, 'local.h': '#define LOCAL_STEP 3u\n'})
        write_csv(self.root / 'normal.csv', ('set.input', 'expect.output'), [(1, 1 + 100 + 7 + 3 + 1 + 2)])
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.cfg))

    def test_standard_headers_memory_maps_and_constants(self):
        work = self.root / 'work'
        result = run_case(self.path, '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('0 ms expect.output=114 expected 114', result.stdout)
        generated, = work.glob('g-*')
        for name in ('Worker_MemMap.h', 'MemMap.h'):
            self.assertEqual((generated / 'components/0' / name).read_text().strip(), '')
        rte_types = (generated / 'Rte_Type.h').read_text()
        self.assertIn('#ifndef MODE_NEGATIVE\n#define MODE_NEGATIVE (-5)\n#endif', rte_types)
        self.assertIn('#define MODE_WIDE 4294967295u', rte_types)

    def test_own_memory_map_is_kept(self):
        del self.cfg['constants']
        self.save()
        write_files(self.root, {'Worker_MemMap.h': '#define LOCAL_MAP 1\n'})
        work = self.root / 'work'
        result = run_case(self.path, '--stage', 'generate', '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)
        generated, = work.glob('g-*')
        self.assertFalse((generated / 'components/0/Worker_MemMap.h').exists())
        self.assertTrue((generated / 'components/0/MemMap.h').is_file())

    def test_rejected_constants_and_types(self):
        for constants, types, error in (
                ({'E_OK': 1}, {}, 'Conflicting value 1 of standard constant E_OK'),
                ({'Step': 1}, {}, 'Reserved C symbol worker.Step'),
                ({'uint8': 1}, {}, 'Reserved constant name uint8'),
                ({'A': 4294967296}, {}, 'Invalid value'),
                ({}, {'float64': {'kind': 'alias', 'target': 'float32'}}, 'Reserved type name float64'),
                ({}, {'sint64': {'kind': 'alias', 'target': 'sint32'}}, 'Reserved type name sint64')):
            with self.subTest(error=error):
                self.cfg.update(constants=constants, types=types)
                self.save()
                result = run_case(self.path, '--export-manifest', self.root / 'resolved.json')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stdout)


class TreeTest(unittest.TestCase):
    """An ARXML project whose instances name their sources."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        write_architecture(self.root / 'arxml', variables=False)
        write_files(self.root, {'sensor.c': '', 'control.c': ''})
        self.path = self.root / 'project.json'
        self.cfg = {'arxml': [f'arxml/{path.name}' for path in sorted((self.root / 'arxml').iterdir())],
                    'composition': '/Swc/Top',
                    'instances': {'sensor': {'sources': ['sensor.c']}, 'control': {'sources': ['control.c']}},
                    'schedule': SCHEDULE, 'responses': {'control_Dem_SetEventStatus': {'status': 0}}}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.cfg))


class TestInternalTypesAndConstants(TreeTest):
    def test_types_that_no_port_uses(self):
        types = load_manifest(self.path)['types']
        self.assertEqual({name: types[name]['target'] for name in ('Cal_T_volatile_const', 'Mode_T', 'Offset_T')},
                         {'Cal_T_volatile_const': 'uint16', 'Mode_T': 'uint8', 'Offset_T': 'sint16'})

    def test_unsupported_internal_type_is_reported(self):
        source = self.root / 'arxml/types.arxml'
        offset = implementation('Offset_T', 'sint16')
        source.write_text(source.read_text().replace(offset, offset.replace('VALUE', 'DATA_REFERENCE')))
        with self.assertRaisesRegex(ArxmlError, r'types\.arxml:\d+: Unsupported implementation type category'):
            load_manifest(self.path)

    def test_constants_of_text_tables(self):
        self.assertEqual(load_manifest(self.path)['constants'], {
            'DEM_EVENT_STATUS_PASSED': 0, 'DEM_EVENT_STATUS_FAILED': 1, 'DEM_SYMBOL_PREPASSED': 2,
            'DEM_LABEL_PREFAILED': 3})

    def test_one_name_with_two_values(self):
        source = self.root / 'arxml/types.arxml'
        other = texttable('Other', [scale(5, vt='DEM_EVENT_STATUS_FAILED')])
        command = implementation('Command_T', 'sint16')
        source.write_text(source.read_text().replace(command, implementation('Command_T', 'sint16', 'Other') + other))
        with self.assertRaisesRegex(ArxmlError, r'types\.arxml:\d+: Enumeration constant DEM_EVENT_STATUS_FAILED is '
                                                r'\d+ here and \d+ in /Types/\w+ \(/Types/\w+\)'):
            load_manifest(self.path)


class TestArxmlFolder(TreeTest):
    def test_folder_entry_takes_its_arxml_files(self):
        expected = load_manifest(self.path)
        self.cfg['arxml'] = ['arxml']
        self.save()
        self.assertEqual(load_manifest(self.path), expected)
        settings = {'cflags': [], 'ldflags': [], 'policy': None}
        before = input_hash(self.path, self.root / 'work', settings)
        (self.root / 'arxml/more.arxml').write_text(document('More', []))
        self.assertNotEqual(input_hash(self.path, self.root / 'work', settings), before)
        (self.root / 'empty').mkdir()
        self.cfg['arxml'] = ['arxml', 'empty']
        self.save()
        with self.assertRaisesRegex(ArxmlError, 'No ARXML file in folder empty'):
            load_manifest(self.path)


STUB = '#error a header of a stub folder was used\n'
CODE = {
    'Sensor_autosar_rtw': {
        'Sensor.h': '''#ifndef Sensor_h_
#define Sensor_h_
#include "Platform_Types.h"
#include "Rte_Sensor.h"
#include "Rte_Type.h"
#define Sensor_START_SEC_CODE
#include "Sensor_MemMap.h"
#endif
''',
        'Sensor.c': '''#include "Sensor.h"

void Sensor_Init(void)
{
}

void Sensor_Step(void)
{
    float32 raw = 0.0F;
    (void)Rte_Read_In_Value(&raw);
    (void)Rte_Write_Speed_Value(raw);
}
''',
        'stub/Rte_Sensor.h': STUB, 'stub/Rte_Type.h': STUB, 'stub/Sensor_MemMap.h': STUB},
    'Control_autosar_rtw': {
        'Control.h': '''#ifndef Control_h_
#define Control_h_
#include "Platform_Types.h"
#include "Rte_Control.h"
#include "Control_types.h"
#define Control_START_SEC_CALIB_16BIT
#include "Control_MemMap.h"
extern const volatile Cal_T_volatile_const GAIN_C; /* #include "only_in_a_comment.h" */
#define Control_STOP_SEC_CALIB_16BIT
#include "Control_MemMap.h"
#endif
''',
        'Control_types.h': '#include "Rte_Type.h"\n',
        'Control_private.h': '''#ifndef Control_private_h_
#define Control_private_h_
#include "Platform_Types.h"
#ifndef UCHAR_MAX
#include <limits.h>
#endif
#if ( UCHAR_MAX != (0xFFU) ) || ( USHRT_MAX != (0xFFFFU) ) || ( UINT_MAX != (0xFFFFFFFFU) )
#error Code was generated for a compiler with different word sizes.
#endif
extern const float32 rtCP_pooled_table[2];
extern const float32 rtCP_pooled_bp[2];
#define rtCP_Map_tableData rtCP_pooled_table
#define rtCP_Map_bp01Data rtCP_pooled_bp
#endif
''',
        'Control.c': '''#include "Control.h"
#include "Control_private.h"
#include "look1.h"
#include <math.h>

Offset_T Control_Offset;

static Mode_T Control_Mode(float32 speed)
{
    return (Mode_T)(speed > 150.0F);
}

FUNC(void, Control_CODE) Control_Init(void)
{
    Rte_IrvWrite_Control_Init_Factor(1.0F);
}

FUNC(void, Control_CODE) Control_Step(void)
{
    VAR(float32, AUTOMATIC) speed = 0.0F;
    float32 scaled;

    (void)Rte_Read_Speed_Value(&speed);
    scaled = look1(speed, rtCP_Map_bp01Data, rtCP_Map_tableData, 1U) * Rte_IrvRead_Control_Step_Factor();
    (void)Rte_Call_Dem_SetEventStatus(Control_Mode(speed) ? DEM_EVENT_STATUS_FAILED : DEM_EVENT_STATUS_PASSED);
    (void)Rte_Write_Command_Value((Command_T)roundf(scaled * (float32)GAIN_C));
}
''',
        'Control_data.c': '''#include "Control.h"
#define Control_START_SEC_CALIB_16BIT
#include "Control_MemMap.h"
const volatile Cal_T_volatile_const GAIN_C = 10U;
#define Control_STOP_SEC_CALIB_16BIT
#include "Control_MemMap.h"
''',
        'ert_main.c': '#error ert_main.c must not be compiled\n',
        'stub/Rte_Control.h': STUB, 'stub/Rte_Type.h': STUB, 'stub/Control_MemMap.h': STUB},
    'slprj/autosar/_sharedutils': {
        'look1.h': '''#ifndef look1_h_
#define look1_h_
#include "Platform_Types.h"
extern float32 look1(float32 u0, const float32 bp0[], const float32 table[], uint32 maxIndex);
#endif
''',
        'look1.c': '''#include "look1.h"
#include "MemMap.h"

float32 look1(float32 u0, const float32 bp0[], const float32 table[], uint32 maxIndex)
{
    if (u0 <= bp0[0]) {
        return table[0];
    }
    if (u0 >= bp0[maxIndex]) {
        return table[maxIndex];
    }
    return (table[1] - table[0]) * ((u0 - bp0[0]) / (bp0[1] - bp0[0])) + table[0];
}
''',
        'const_params.c': '''#include "Platform_Types.h"
extern const float32 rtCP_pooled_table[2];
const float32 rtCP_pooled_table[2] = { 1.0F, 0.5F };
extern const float32 rtCP_pooled_bp[2];
const float32 rtCP_pooled_bp[2] = { 0.0F, 100.0F };
''',
        'unused.h': '#error an unused shared header was included\n',
        'unused.c': '#error an unused shared file was compiled\n'},
}
SHARED = 'slprj/autosar/_sharedutils'


def snapshot(folder):
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ''
            for path in folder.rglob('*')}


class CodegenTree(unittest.TestCase):
    """A root with architecture and codegen folders, and a project folder next to it."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name).resolve()
        self.root = self.temp / 'code gen \u00e9'
        write_architecture(self.root / 'arxml/Sys')
        for folder, files in CODE.items():
            write_files(self.root / folder, files)
        # The code generator writes the component again: other comments and UUIDs, the same content.
        for name, body in (('Sensor', sensor_component()), ('Control', control_component())):
            exported = document('Swc', [body.replace(f'{name}-uuid', 'another-uuid')], 'codegen export')
            write_files(self.root / f'{name}_autosar_rtw', {f'{name}_component.arxml': exported})
        self.write_other_folders()
        self.project = self.temp / 'project'
        self.project.mkdir()
        self.path = self.project / 'project.json'
        self.cfg = {'root': f'../{self.root.name}', 'arxml': ['arxml/Sys'], 'composition': '/Swc/Top',
                    'codegen': ['.'], 'schedule': SCHEDULE,
                    'responses': {'control_Dem_SetEventStatus': {'status': 0}}, 'scenario': 'normal.csv'}
        self.save()
        write_csv(self.project / 'normal.csv', COLUMNS, ROWS)

    def write_other_folders(self):
        other = document('Swc', [component('Other', '', '')])
        write_files(self.root / 'Other_autosar_rtw', {'Other_component.arxml': other, 'Other.c': '#error other\n'})
        # Copies in skipped folders would make the search ambiguous.
        for skipped in ('html', 'slprj', 'Sensor_autosar_rtw/stub'):
            write_files(self.root / skipped / 'Control_autosar_rtw',
                        {'Control_component.arxml': document('Swc', [control_component()])})

    def save(self):
        self.path.write_text(json.dumps(self.cfg), encoding='utf-8')

    def change(self, name, old, new):
        path = self.root / name
        text = path.read_text(encoding='utf-8')
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding='utf-8')


class TestCodegenFolder(CodegenTree):
    def test_import_export_replay_and_cache(self):
        before = snapshot(self.root)
        manifest = load_manifest(self.path)
        self.assertEqual(manifest['root'], self.cfg['root'])
        control = manifest['components']['control']
        self.assertEqual({key: value for key, value in control.items() if key not in ('sr', 'cs', 'irv')}, {
            'sources': ['Control_autosar_rtw/Control.c', 'Control_autosar_rtw/Control_data.c'],
            'header': 'Rte_Control.h', 'includes': ['Control_autosar_rtw', SHARED],
            'shared_sources': [f'{SHARED}/const_params.c', f'{SHARED}/look1.c']})
        self.assertNotIn('shared_sources', manifest['components']['sensor'])

        work, cache = self.temp / 'work', ('--cache-dir', self.temp / 'cache')
        result = run_case(self.path, '--work-dir', work, *cache)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('Build cache miss', result.stdout)
        self.assertIn('30 ms expect.in.control.Dem.SetEventStatus.EventStatus=1 expected 1', result.stdout)
        self.assertNotIn('unused', result.stdout)

        # A shared file that nothing needs is not part of the inputs; a header that is reached is.
        unused = self.root / SHARED / 'unused.c'
        original = unused.read_bytes()
        unused.write_bytes(original + b'/* changed */\n')
        result = run_case(self.path, '--stage', 'replay', '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)
        unused.write_bytes(original)
        header = self.root / SHARED / 'look1.h'
        original = header.read_bytes()
        header.write_bytes(original + b'/* changed */\n')
        result = run_case(self.path, '--stage', 'replay', '--work-dir', work)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Project inputs changed', result.stdout)
        result = run_case(self.path, '--work-dir', work, *cache)
        self.assertIn('Build cache miss', result.stdout)
        header.write_bytes(original)
        result = run_case(self.path, '--work-dir', work, *cache)
        self.assertIn('Build cache hit', result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout)

        exported = self.project / 'resolved.json'
        result = run_case(self.path, '--export-manifest', exported)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(json.loads(exported.read_text(encoding='utf-8')), manifest)
        result = run_case(exported)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn('30 ms expect.Command_Value=5 expected 5', result.stdout)
        self.assertEqual(snapshot(self.root), before)

    def test_direct_backend_keeps_errors_for_its_own_files(self):
        work = self.temp / 'work'
        settings = {'backend': 'gcc', 'compiler': None, 'cflags': ['-DEXTRA'], 'ldflags': [], 'policy': None,
                    'coverage': False}
        state = generate_workspace(self.path, work, settings)
        root = source_directory(work, state)
        commands = direct_commands(state, root, root / 'program')
        for command in commands[:-1]:
            self.assertNotIn('-Werror', command)
            self.assertIn('-Werror=implicit-function-declaration', command)
            self.assertIn('-DEXTRA', command)
        self.assertIn('-Werror', commands[-1])
        self.assertEqual(sorted(Path(command[command.index('-c') + 1]).name for command in commands[:-1]),
                         ['Control.c', 'Control_data.c', 'Sensor.c', 'const_params.c', 'look1.c'])

    def test_call_to_an_undeclared_function_fails_the_build(self):
        self.change('Control_autosar_rtw/Control.c', 'Rte_IrvWrite_Control_Init_Factor(1.0F);',
                    'Rte_IrvWrite_Control_Init_Factor(1.0F);\n    Rte_IrvWrite_Control_Init_Nothing(1.0F);')
        result = run_case(self.path)
        self.assertNotEqual(result.returncode, 0)
        # MSVC error C4013, or the GCC and Clang wording of the same error.
        self.assertRegex(result.stdout, r'(error C4013: |error: .*implicit.*).*Rte_IrvWrite_Control_Init_Nothing')
        self.assertNotIn(': PASS', result.stdout)

    def test_unknown_include_is_reported_before_the_build(self):
        self.change('Control_autosar_rtw/Control.c', '#include <math.h>',
                    '#include <math.h>\n#include "Rte_Control_Type.h"\n#include "vendor.h"')
        with self.assertRaises(ValueError) as raised:
            generate(self.path, self.temp / 'generated')
        source = self.root / 'Control_autosar_rtw/Control.c'
        self.assertEqual(str(raised.exception), f'{source}:5: Unresolved include "Rte_Control_Type.h"\n'
                                                f'{source}:6: Unresolved include "vendor.h"')
        # A folder of an extra compiler argument provides headers too.
        extra = self.temp / 'extra'
        write_files(extra, {'Rte_Control_Type.h': '', 'vendor.h': ''})
        result = run_case(self.path, '--export-manifest', self.project / 'resolved.json', f'--cflag=-I{extra}')
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_folder_that_does_not_match_the_architecture(self):
        arxml = 'Control_autosar_rtw/Control_component.arxml'
        text = (self.root / arxml).read_text()
        for old, new, section in (
                (f'<READ-LOCAL-VARIABLES>{local_access("Control", "Factor")}</READ-LOCAL-VARIABLES>', '', 'runnables'),
                ('<PERIOD>0.01</PERIOD>', '<PERIOD>0.02</PERIOD>', 'events'),
                ('/If/Command</PROVIDED-INTERFACE-TREF>', '/If/Speed</PROVIDED-INTERFACE-TREF>', 'ports'),
                ('/Types/float32</TYPE-TREF>', '/Types/uint8</TYPE-TREF>', 'inter-runnable variables')):
            with self.subTest(section=section):
                (self.root / arxml).write_text(text)
                self.change(arxml, old, new)
                with self.assertRaisesRegex(ArxmlError, rf'Control_component\.arxml:\d+: Component differs from the '
                                                        rf'composition export .*Control_component\.arxml in {section};'):
                    load_manifest(self.path)
        (self.root / arxml).write_text(text.replace('<PERIOD>0.01</PERIOD>', '<PERIOD>1.0E-2</PERIOD>'))
        load_manifest(self.path)
        (self.root / arxml).write_text('<AUTOSAR')
        with self.assertRaisesRegex(ArxmlError, r'Control_component\.arxml:\d+: '):
            load_manifest(self.path)

    def test_missing_and_ambiguous_folders(self):
        shutil.copytree(self.root / 'Control_autosar_rtw', self.root / 'copy/Control_autosar_rtw')
        with self.assertRaisesRegex(ArxmlError, 'Several codegen folders for component type /Swc/Control: '
                                                'Control_autosar_rtw, copy/Control_autosar_rtw'):
            load_manifest(self.path)
        shutil.rmtree(self.root / 'copy')
        (self.root / 'Sensor_autosar_rtw').rename(self.root / 'Sensor_code')
        with self.assertRaisesRegex(ArxmlError, r'No codegen folder for component type /Swc/Sensor; found: '
                                                r'Control_autosar_rtw \(/Swc/Control\), '
                                                r'Other_autosar_rtw \(/Swc/Other\)'):
            load_manifest(self.path)

    def test_explicit_entries_override_the_search(self):
        (self.root / 'Sensor_autosar_rtw').rename(self.root / 'Sensor_code')
        (self.root / SHARED).rename(self.root / 'utilities')
        self.cfg['instances'] = {'sensor': {'codegen': 'Sensor_code'}, 'control': {'shared_utils': 'utilities'}}
        self.save()
        components = load_manifest(self.path)['components']
        self.assertEqual(components['sensor']['sources'], ['Sensor_code/Sensor.c'])
        self.assertEqual(components['control']['includes'], ['Control_autosar_rtw', 'utilities'])
        self.assertEqual(components['control']['shared_sources'], ['utilities/const_params.c', 'utilities/look1.c'])
        for entry, error in (({'codegen': 'Control_autosar_rtw'}, 'does not contain component type /Swc/Sensor'),
                             ({'codegen': '..'}, 'Invalid codegen folder'),
                             ({'codegen': 'Sensor_code', 'sources': []}, 'Invalid manifest object')):
            with self.subTest(error=error):
                self.cfg['instances']['sensor'] = entry
                self.save()
                with self.assertRaisesRegex(ArxmlError, error):
                    load_manifest(self.path)
        self.cfg['instances'] = {'sensr': {'codegen': 'Sensor_code'}}
        self.save()
        with self.assertRaisesRegex(ArxmlError, 'Instance source mapping must match leaf instances'):
            load_manifest(self.path)

    def test_shadowing_and_bad_file_names(self):
        for name, error in (('Control_autosar_rtw/Rte_Control.h', 'Generated header shadowed'),
                            (f'{SHARED}/Rte_Type.h', 'Generated header shadowed'),
                            ('Control_autosar_rtw/Bad Name.c', 'Invalid source path Control_autosar_rtw/Bad Name.c')):
            with self.subTest(name=name):
                (self.root / name).write_text('')
                with self.assertRaisesRegex(ValueError, error):
                    generate(self.path, self.temp / 'generated')
                (self.root / name).unlink()


SETTINGS = {'backend': 'cmake', 'compiler': None, 'cflags': [], 'ldflags': [], 'policy': None, 'coverage': False}


class MacroTree(CodegenTree):
    """The calibration header is included through a macro."""

    def setUp(self):
        super().setUp()
        self.change('Control_autosar_rtw/Control_data.c', '#include "Control.h"',
                    '#include "Control.h"\n#define CAL_H "Control_cal.h"\n#include CAL_H')
        self.change('Control_autosar_rtw/Control_data.c', 'GAIN_C = 10U', 'GAIN_C = GAIN_VALUE')
        write_files(self.root / 'Control_autosar_rtw', {'Control_cal.h': '#include "sub/gain.h"\n',
                                                        'sub/gain.h': '#define GAIN_VALUE 10U\n'})


class TestMacroIncludes(MacroTree):
    def fingerprint(self):
        return input_hash(self.path, self.temp / 'work', SETTINGS)

    def test_header_behind_a_macro_is_part_of_the_inputs(self):
        for name in ('Control_cal.h', 'sub/gain.h'):
            with self.subTest(name=name):
                before = self.fingerprint()
                path = self.root / 'Control_autosar_rtw' / name
                path.write_text(path.read_text() + '/* changed */\n')
                self.assertNotEqual(self.fingerprint(), before)

    def test_macro_that_names_a_file_outside_the_folders(self):
        write_files(self.root, {'common/outer.txt': '#include "inner.h"\n', 'common/inner.h': ''})
        self.change('Control_autosar_rtw/Control_data.c', '"Control_cal.h"', '"../common/outer.txt"')
        source = self.root / 'Control_autosar_rtw/Control_data.c'
        found = follow([source], [source.parent]).candidates
        for name in ('common/outer.txt', 'common/inner.h'):
            self.assertIn((self.root / name).resolve(), found)

    def test_candidates_need_not_be_complete(self):
        # Most of them are not used, so an include that nothing provides must not stop the import.
        write_files(self.root / 'Control_autosar_rtw', {'never_used.h': '#include "nowhere.h"\n'})
        generate(self.path, self.temp / 'generated')


@unittest.skipUnless(shutil.which('git'), 'git is not installed')
class TestGitCodegen(MacroTree):
    def git(self, folder, *args):
        done = subprocess.run(['git', '-c', 'user.name=test', '-c', 'user.email=test@example.invalid',
                               '-c', 'commit.gpgsign=false', '-C', str(folder), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8', errors='replace')
        self.assertEqual(done.returncode, 0, done.stdout)

    def run_studio_case(self):
        return run_case(self.path, '--work-dir', self.temp / 'work', '--cache-dir', self.temp / 'cache')

    def test_pull_builds_the_new_code(self):
        upstream = self.temp / 'upstream'
        self.root.rename(upstream)
        self.git(upstream, 'init', '-q', '-b', 'main')
        self.git(upstream, 'add', '.')
        self.git(upstream, 'commit', '-qm', 'first')
        self.git(self.temp, 'clone', '-q', upstream, self.root.name)
        result = self.run_studio_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertNotIn('git ignores', result.stdout)

        for name, old, new, wrong in (
                ('sub/gain.h', '10U', '20U', 'expect.Command_Value=20 expected 10'),
                ('Control.c', 'speed > 150.0F', 'speed > 1.0F', 'SetEventStatus.EventStatus=1 expected 0')):
            with self.subTest(name=name):
                path = upstream / 'Control_autosar_rtw' / name
                original = path.read_text(encoding='utf-8')
                self.assertIn(old, original)
                for text, code in ((original.replace(old, new), 1), (original, 0)):
                    path.write_text(text, encoding='utf-8')
                    self.git(upstream, 'commit', '-qam', 'next')
                    self.git(self.root, 'pull', '-q')
                    result = self.run_studio_case()
                    self.assertEqual(result.returncode, code, result.stdout)
                    # Restored code may come from the cache, changed code never.
                    self.assertIn('Build cache miss' if code else 'Build cache hit', result.stdout)
                    if code:
                        self.assertIn(wrong, result.stdout)

    def test_ignored_code_is_named(self):
        state = generate_workspace(self.path, self.temp / 'work', SETTINGS)
        self.assertEqual(git_notes(state), [])
        self.git(self.temp, 'init', '-q', '-b', 'main')
        self.assertEqual(git_notes(state), [])
        (self.temp / '.gitignore').write_text('*_autosar_rtw/\n')
        note, = git_notes(state)
        self.assertRegex(note, r'^git ignores 3 of 5 generated source files in .*, so a pull does not update them; '
                               r'the newest is from \d{4}-\d\d-\d\d \d\d:\d\d$')
        result = self.run_studio_case()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(note, result.stdout)


if __name__ == '__main__':
    unittest.main()
