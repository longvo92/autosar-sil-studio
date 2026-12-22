"""Build and replay a synthetic composition of many connected SWCs and report the times.

    python scripts/scale_check.py --components 50 --ticks 30000 [--keep DIR]

The generated C is own code in the include style of Embedded Coder. Every component defines the same
parameter, uninitialized global, utility function and pooled constant, so the run only passes when the
build keeps them apart. The expected values come from the Python model below, not from the C code.
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
INIT_BOOST = 0.5
LIMIT = 600
PERIOD_MS, SLOW_MS = 10, 100


def scale_of(index):
    return index + 1


def gains_of(index):
    return [4 * index + offset for offset in (1, 2, 3, 4)]


def start_inputs(tick):
    return tick % 17 - 8, tick % 1000, (tick % 8) * 0.25


def root_input(tick, index):
    return (tick + 3 * index) % 17 - 8


def model(components, ticks):
    """Yield per tick the inputs, the outputs (level, total, ratio) of every component and its DEM status."""
    runs, trip, boost = [0] * components, [0] * components, [INIT_BOOST] * components
    for tick in range(ticks):
        level, total, ratio = start = start_inputs(tick)
        inputs = [root_input(tick, index) for index in range(components)]
        outputs, events = [], []
        for index, value in enumerate(inputs):
            runs[index] += 1
            level = max(-32768, min(32767, level + value))
            level = max(-32768, min(32767, level + scale_of(index)))
            total = (total + gains_of(index)[runs[index] % 4] + runs[index]) % 2 ** 32
            # Every term is a multiple of 0.25 far below 2**22, so float32 holds the sums exactly.
            ratio = ratio + boost[index] + value * 0.25
            trip[index] = total
            outputs.append((level, total, ratio))
            events.append(int(level > LIMIT))
        yield start, inputs, outputs, events
        if tick * PERIOD_MS % SLOW_MS == 0:
            boost = [(value % 8) * 0.25 for value in trip]


def named(tag, name, body=''):
    return f'<{tag}><SHORT-NAME>{name}</SHORT-NAME>{body}</{tag}>'


def ref(tag, dest, path):
    return f'<{tag} DEST="{dest}">{path}</{tag}>'


def document(package, elements):
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<AUTOSAR xmlns="http://autosar.org/schema/r4.0"><AR-PACKAGES>\n'
            + named('AR-PACKAGE', package, '<ELEMENTS>\n' + '\n'.join(elements) + '\n</ELEMENTS>')
            + '\n</AR-PACKAGES></AUTOSAR>\n')


def type_ref(name, tag='TYPE-TREF'):
    return ref(tag, 'IMPLEMENTATION-DATA-TYPE', f'/Types/{name}')


def types_document():
    elements = []
    for name, size, encoding in (('uint8', 8, 'NONE'), ('sint16', 16, '2C'), ('uint32', 32, 'NONE'),
                                 ('float32', 32, 'IEEE754')):
        elements.append(named('SW-BASE-TYPE', f'{name}Base', f'<BASE-TYPE-SIZE>{size}</BASE-TYPE-SIZE>'
                                                             f'<BASE-TYPE-ENCODING>{encoding}</BASE-TYPE-ENCODING>'))
        elements.append(named('IMPLEMENTATION-DATA-TYPE', name, '<CATEGORY>VALUE</CATEGORY><SW-DATA-DEF-PROPS>'
                              + ref('BASE-TYPE-REF', 'SW-BASE-TYPE', f'/Types/{name}Base') + '</SW-DATA-DEF-PROPS>'))
    return document('Types', elements)


CHAIN = (('Level', 'sint16'), ('Total', 'uint32'), ('Ratio', 'float32'))


def interfaces_document():
    def sender_receiver(name, members):
        elements = ''.join(named('VARIABLE-DATA-PROTOTYPE', member, type_ref(kind)) for member, kind in members)
        return named('SENDER-RECEIVER-INTERFACE', name, f'<DATA-ELEMENTS>{elements}</DATA-ELEMENTS>')

    argument = named('ARGUMENT-DATA-PROTOTYPE', 'EventStatus', type_ref('uint8') + '<DIRECTION>IN</DIRECTION>')
    operation = named('CLIENT-SERVER-OPERATION', 'SetEventStatus', f'<ARGUMENTS>{argument}</ARGUMENTS>')
    return document('If', [sender_receiver('Chain', CHAIN), sender_receiver('Ext', (('Value', 'sint16'),)),
                           named('CLIENT-SERVER-INTERFACE', 'Dem', f'<OPERATIONS>{operation}</OPERATIONS>')])


def port(tag, name, interface):
    kind = 'CLIENT-SERVER-INTERFACE' if interface == 'Dem' else 'SENDER-RECEIVER-INTERFACE'
    side = 'PROVIDED' if tag.startswith('P') else 'REQUIRED'
    return named(tag, name, ref(f'{side}-INTERFACE-TREF', kind, f'/If/{interface}'))


def component_type(name):
    def variable(port_name, port_tag, interface, member):
        return named('VARIABLE-ACCESS', f'{port_name}_{member}', '<ACCESSED-VARIABLE><AUTOSAR-VARIABLE-IREF>'
                     + ref('PORT-PROTOTYPE-REF', port_tag, f'/Swc/{name}/{port_name}')
                     + ref('TARGET-DATA-PROTOTYPE-REF', 'VARIABLE-DATA-PROTOTYPE', f'/If/{interface}/{member}')
                     + '</AUTOSAR-VARIABLE-IREF></ACCESSED-VARIABLE>')

    def local(container, irv):
        access = named('VARIABLE-ACCESS', f'{container.split("-")[0]}_{irv}', '<ACCESSED-VARIABLE>'
                       + ref('LOCAL-VARIABLE-REF', 'VARIABLE-DATA-PROTOTYPE', f'/Swc/{name}/B/{irv}')
                       + '</ACCESSED-VARIABLE>')
        return f'<{container}>{access}</{container}>'

    def runnable(suffix, body):
        return named('RUNNABLE-ENTITY', f'{name}_{suffix}', f'{body}<SYMBOL>{name}_{suffix}</SYMBOL>')

    def event(tag, suffix, seconds=''):
        body = ref('START-ON-EVENT-REF', 'RUNNABLE-ENTITY', f'/Swc/{name}/B/{name}_{suffix}')
        return named(tag, suffix, body + (f'<PERIOD>{seconds}</PERIOD>' if seconds else ''))

    reads = ''.join(variable('Prev', 'R-PORT-PROTOTYPE', 'Chain', member) for member, _ in CHAIN)
    reads += variable('Ext', 'R-PORT-PROTOTYPE', 'Ext', 'Value')
    writes = ''.join(variable('Next', 'P-PORT-PROTOTYPE', 'Chain', member) for member, _ in CHAIN)
    call = named('SYNCHRONOUS-SERVER-CALL-POINT', 'Report', '<OPERATION-IREF>'
                 + ref('CONTEXT-R-PORT-REF', 'R-PORT-PROTOTYPE', f'/Swc/{name}/Dem')
                 + ref('TARGET-REQUIRED-OPERATION-REF', 'CLIENT-SERVER-OPERATION', '/If/Dem/SetEventStatus')
                 + '</OPERATION-IREF>')
    step = (f'<DATA-RECEIVE-POINT-BY-ARGUMENTS>{reads}</DATA-RECEIVE-POINT-BY-ARGUMENTS>'
            f'<DATA-SEND-POINTS>{writes}</DATA-SEND-POINTS><SERVER-CALL-POINTS>{call}</SERVER-CALL-POINTS>'
            + local('READ-LOCAL-VARIABLES', 'Boost') + local('WRITTEN-LOCAL-VARIABLES', 'Trip'))
    irvs = ''.join(named('VARIABLE-DATA-PROTOTYPE', irv, type_ref(kind))
                   for irv, kind in (('Trip', 'uint32'), ('Boost', 'float32')))
    behavior = (f'<EXPLICIT-INTER-RUNNABLE-VARIABLES>{irvs}</EXPLICIT-INTER-RUNNABLE-VARIABLES><EVENTS>'
                + event('INIT-EVENT', 'Init') + event('TIMING-EVENT', 'Step', PERIOD_MS / 1000)
                + event('TIMING-EVENT', 'Slow', SLOW_MS / 1000) + '</EVENTS><RUNNABLES>'
                + runnable('Init', local('WRITTEN-LOCAL-VARIABLES', 'Boost')) + runnable('Step', step)
                + runnable('Slow', local('READ-LOCAL-VARIABLES', 'Trip') + local('WRITTEN-LOCAL-VARIABLES', 'Boost'))
                + '</RUNNABLES>')
    ports = (port('R-PORT-PROTOTYPE', 'Prev', 'Chain') + port('R-PORT-PROTOTYPE', 'Ext', 'Ext')
             + port('P-PORT-PROTOTYPE', 'Next', 'Chain') + port('R-PORT-PROTOTYPE', 'Dem', 'Dem'))
    return named('APPLICATION-SW-COMPONENT-TYPE', name, f'<PORTS>{ports}</PORTS><INTERNAL-BEHAVIORS>'
                 + named('SWC-INTERNAL-BEHAVIOR', 'B', behavior) + '</INTERNAL-BEHAVIORS>')


def composition_document(components):
    def inner(tag, index, port_tag, port_name):
        return (ref('CONTEXT-COMPONENT-REF', 'SW-COMPONENT-PROTOTYPE', f'/Top/System/c{index:02}')
                + ref(tag, port_tag, f'/Swc/C{index:02}/{port_name}'))

    def delegation(name, index, port_tag, port_name, outer):
        side = port_tag[0]
        return named('DELEGATION-SW-CONNECTOR', name, f'<INNER-PORT-IREF><{side}-PORT-IN-COMPOSITION-INSTANCE-REF>'
                     + inner(f'TARGET-{side}-PORT-REF', index, port_tag, port_name)
                     + f'</{side}-PORT-IN-COMPOSITION-INSTANCE-REF></INNER-PORT-IREF>'
                     + ref('OUTER-PORT-REF', port_tag, f'/Top/System/{outer}'))

    ports = [port('R-PORT-PROTOTYPE', 'Start', 'Chain'), port('P-PORT-PROTOTYPE', 'End', 'Chain')]
    connectors = [delegation('StartIn', 0, 'R-PORT-PROTOTYPE', 'Prev', 'Start'),
                  delegation('EndOut', components - 1, 'P-PORT-PROTOTYPE', 'Next', 'End')]
    for index in range(components):
        ports.append(port('R-PORT-PROTOTYPE', f'Ext{index:02}', 'Ext'))
        connectors.append(delegation(f'ExtIn{index:02}', index, 'R-PORT-PROTOTYPE', 'Ext', f'Ext{index:02}'))
        if index:
            connectors.append(named(
                'ASSEMBLY-SW-CONNECTOR', f'Chain{index:02}',
                '<PROVIDER-IREF>' + inner('TARGET-P-PORT-REF', index - 1, 'P-PORT-PROTOTYPE', 'Next')
                + '</PROVIDER-IREF><REQUESTER-IREF>' + inner('TARGET-R-PORT-REF', index, 'R-PORT-PROTOTYPE', 'Prev')
                + '</REQUESTER-IREF>'))
    prototypes = ''.join(named('SW-COMPONENT-PROTOTYPE', f'c{index:02}',
                               ref('TYPE-TREF', 'APPLICATION-SW-COMPONENT-TYPE', f'/Swc/C{index:02}'))
                         for index in range(components))
    return document('Top', [named('COMPOSITION-SW-COMPONENT-TYPE', 'System',
                                  f'<PORTS>{"".join(ports)}</PORTS><COMPONENTS>{prototypes}</COMPONENTS>'
                                  f'<CONNECTORS>{"".join(connectors)}</CONNECTORS>')])


def component_code(name, index):
    """The files of one codegen folder."""
    return {
        f'{name}.h': f'''#ifndef {name}_h_
#define {name}_h_
#include "Platform_Types.h"
#include "Rte_{name}.h"
#define {name}_START_SEC_CALIB_16BIT
#include "{name}_MemMap.h"
extern const volatile sint16 SCALE_C;
#define {name}_STOP_SEC_CALIB_16BIT
#include "{name}_MemMap.h"
#endif
''',
        f'{name}_private.h': f'''#ifndef {name}_private_h_
#define {name}_private_h_
#include "Platform_Types.h"
extern const uint32 rtCP_pooled_gain[4];
#define rtCP_Gain_table rtCP_pooled_gain
#endif
''',
        f'{name}.c': f'''#include "{name}.h"
#include "{name}_private.h"
#include "sat_add.h"

/* Uninitialized, and the same name in every component. */
uint32 runs;

FUNC(void, {name}_CODE) {name}_Init(void)
{{
    Rte_IrvWrite_{name}_Init_Boost({INIT_BOOST}F);
}}

FUNC(void, {name}_CODE) {name}_Step(void)
{{
    sint16 level = 0;
    sint16 ext = 0;
    uint32 total = 0U;
    float32 ratio = 0.0F;

    (void)Rte_Read_Prev_Level(&level);
    (void)Rte_Read_Prev_Total(&total);
    (void)Rte_Read_Prev_Ratio(&ratio);
    (void)Rte_Read_Ext_Value(&ext);

    ++runs;
    level = sat_add(sat_add(level, ext), SCALE_C);
    total += rtCP_Gain_table[runs % 4U] + runs;
    ratio += Rte_IrvRead_{name}_Step_Boost() + (float32)ext * 0.25F;
    Rte_IrvWrite_{name}_Step_Trip(total);

    (void)Rte_Write_Next_Level(level);
    (void)Rte_Write_Next_Total(total);
    (void)Rte_Write_Next_Ratio(ratio);
    (void)Rte_Call_Dem_SetEventStatus((uint8)(level > {LIMIT}));
}}

FUNC(void, {name}_CODE) {name}_Slow(void)
{{
    Rte_IrvWrite_{name}_Slow_Boost((float32)(Rte_IrvRead_{name}_Slow_Trip() % 8U) * 0.25F);
}}
''',
        f'{name}_data.c': f'''#include "{name}.h"
#define {name}_START_SEC_CALIB_16BIT
#include "{name}_MemMap.h"
const volatile sint16 SCALE_C = {scale_of(index)};
#define {name}_STOP_SEC_CALIB_16BIT
#include "{name}_MemMap.h"
'''}


def shared_code(index):
    """The shared utilities folder of one release: the same names everywhere, with other constants."""
    gains = ', '.join(f'{value}U' for value in gains_of(index))
    return {
        'sat_add.h': '''#ifndef sat_add_h_
#define sat_add_h_
#include "Platform_Types.h"
extern sint16 sat_add(sint16 first, sint16 second);
#endif
''',
        'sat_add.c': '''#include "sat_add.h"

sint16 sat_add(sint16 first, sint16 second)
{
    sint32 sum = (sint32)first + (sint32)second;

    if (sum > 32767) {
        sum = 32767;
    } else if (sum < -32768) {
        sum = -32768;
    }
    return (sint16)sum;
}
''',
        'const_params.c': f'''#include "Platform_Types.h"
extern const uint32 rtCP_pooled_gain[4];
const uint32 rtCP_pooled_gain[4] = {{ {gains} }};
'''}


def write_files(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding='utf-8')


def write_scenario(path, components, ticks):
    names = [f'c{index:02}' for index in range(components)]
    signals = [f'{name}_Next' for name in names[:-1]] + ['End']
    columns = ['time_ms', *(f'set.Start_{member}' for member, _ in CHAIN),
               *(f'set.Ext{index:02}_Value' for index in range(components)),
               *(f'expect.{signal}_{member}' for signal in signals for member, _ in CHAIN),
               *(f'expect.in.{name}.Dem.SetEventStatus.EventStatus' for name in names)]
    with path.open('w', encoding='utf-8', newline='\n') as stream:
        stream.write(','.join(columns) + '\n')
        for tick, (start, inputs, outputs, events) in enumerate(model(components, ticks)):
            values = [tick * PERIOD_MS, *start, *inputs, *(value for output in outputs for value in output), *events]
            stream.write(','.join(map(repr, values)) + '\n')
    return len(columns) - 1


def write_project(folder, components, ticks):
    """Write the codegen root, the project file and the scenario; return the number of value columns."""
    codegen = folder / 'codegen'
    names = [f'C{index:02}' for index in range(components)]
    types = {name: component_type(name) for name in names}
    write_files(codegen / 'arxml', {'types.arxml': types_document(), 'interfaces.arxml': interfaces_document(),
                                    'composition.arxml': composition_document(components),
                                    **{f'{name}_component.arxml': document('Swc', [body])
                                       for name, body in types.items()}})
    for index, name in enumerate(names):
        # One folder per release, so that every component brings its own shared utilities.
        release = codegen / f'r{index:02}'
        write_files(release / f'{name}_autosar_rtw',
                    {**component_code(name, index), f'{name}_component.arxml': document('Swc', [types[name]])})
        write_files(release / 'slprj/autosar/_sharedutils', shared_code(index))

    instances = [f'c{index:02}' for index in range(components)]
    events = [(instance, event) for event in ('Init', 'Step', 'Slow') for instance in instances]
    project = {'root': 'codegen', 'arxml': ['arxml'], 'composition': '/Top/System', 'codegen': ['.'],
               'schedule': [{'instance': instance, 'event': event, 'order': order}
                            for order, (instance, event) in enumerate(events)],
               'responses': {f'{instance}_Dem_SetEventStatus': {'status': 0} for instance in instances},
               'scenario': 'scenario.csv'}
    (folder / 'project.json').write_text(json.dumps(project, indent=2) + '\n', encoding='utf-8')
    return write_scenario(folder / 'scenario.csv', components, ticks)


def run_cli(folder, *arguments):
    """Run sil.py and return its time and both ends of its output, which can be hundreds of megabytes."""
    command = [sys.executable, str(ROOT / 'sil.py'), str(folder / 'project.json'), *map(str, arguments)]
    start, head, tail = time.perf_counter(), b'', b''
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as process:
        while chunk := process.stdout.read(1 << 16):
            missing = 100000 - len(head)
            head += chunk[:missing]
            tail = (tail + chunk[missing:])[-20000:]
    seconds = time.perf_counter() - start
    output = (head + tail).decode('utf-8', errors='replace')
    if process.returncode:
        raise ValueError(f'{" ".join(command[2:])} failed with exit code {process.returncode}:\n{output}')
    return seconds, output


def scale_check(folder, components, ticks):
    """Return the table rows as (label, value)."""
    columns = write_project(folder, components, ticks)
    work, cache, manifest = folder / 'work', folder / 'cache', folder / 'manifest.json'
    times = {'import': run_cli(folder, '--export-manifest', manifest)[0],
             'generate': run_cli(folder, '--stage', 'generate', '--work-dir', work)[0]}
    build = ('--stage', 'build', '--work-dir', work, '--cache-dir', cache)
    times['first build'], output = run_cli(folder, *build)
    if 'Build cache miss' not in output:
        raise ValueError(f'The first build did not compile:\n{output}')
    times['second build, cached'], output = run_cli(folder, *build)
    if 'Build cache hit' not in output:
        raise ValueError(f'The second build did not use the cache:\n{output}')
    for label, extra in (('replay', ()), ('replay, quiet', ('--quiet',))):
        times[label], output = run_cli(folder, '--stage', 'replay', '--work-dir', work, *extra)
        if 'PASS' not in output:
            raise ValueError(f'The {label} did not report PASS:\n{output}')
    model_of = json.loads(manifest.read_text(encoding='utf-8'))
    executable, = work.glob('native-*/sil_demo.exe')
    symbols = json.loads((work / 'symbols.json').read_text(encoding='utf-8')) if components > 1 else {'isolated': []}
    return [('components', len(model_of['components'])), ('runnables', len(model_of['schedule'])),
            ('signals', len(model_of['signals'])), ('columns', columns), ('ticks', ticks),
            ('isolated symbols', len(symbols['isolated'])),
            *((label, f'{seconds:.1f} s') for label, seconds in times.items()),
            ('executable', f'{executable.stat().st_size / 1024:.0f} KiB')]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--components', type=int, default=50)
    parser.add_argument('--ticks', type=int, default=30000)
    parser.add_argument('--keep', type=Path, help='Write the files to this new or empty folder and keep them')
    args = parser.parse_args()
    # Two digits number the components, and larger sums would leave the sint16 range of the chain.
    if not 1 <= args.components <= 100 or args.ticks < 1:
        parser.error('Use 1 to 100 components and at least one tick')
    if args.keep:
        folder = args.keep.resolve()
        folder.mkdir(parents=True, exist_ok=True)
        if any(folder.iterdir()):
            parser.error(f'{folder} is not empty')
        rows = scale_check(folder, args.components, args.ticks)
    else:
        with tempfile.TemporaryDirectory(prefix='sil-scale-') as temp:
            rows = scale_check(Path(temp).resolve(), args.components, args.ticks)
    for label, value in rows:
        print(f'{label:<22}{value}')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(f'FAIL {exc}')
