"""Components that define the same global symbol build together and keep separate state."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from sil_build import find_cmake, generate_workspace, source_directory


ROOT = Path(__file__).resolve().parents[1]
BIGOBJ_CLASS = bytes.fromhex('c7a1bad1eebaa94baf20faf66aa4dcb8')
EXTERNAL, STATIC, WEAK = 2, 3, 105
PLAIN, COMDAT = 0x40, 0x1040


def coff(symbols, sections=(), machine=0x8664, big=False):
    """A minimal COFF object. sections: (characteristics, COMDAT selection); symbols: (name, value, section, class)."""
    entry, layout = (20, '<IiHBB') if big else (18, '<IhHBB')
    strings = bytearray()

    def record(name, value, section, storage, auxiliary=b''):
        encoded = name.encode()
        if len(encoded) > 8:
            encoded = struct.pack('<II', 0, 4 + len(strings))
            strings.extend(name.encode() + b'\0')
        data = encoded.ljust(8, b'\0') + struct.pack(layout, value, section, 0, storage, bool(auxiliary))
        return data + (auxiliary.ljust(entry, b'\0') if auxiliary else b'')

    table = b''
    for number, (_, selection) in enumerate(sections, 1):
        if selection:
            table += record(f'.sec{number}', 0, number, STATIC, bytes(14) + bytes([selection]))
    table += b''.join(record(*symbol) for symbol in symbols)
    header_size = 56 if big else 20
    table_start = header_size + 40 * len(sections)
    headers = b''.join(bytes(36) + struct.pack('<I', characteristics) for characteristics, _ in sections)
    if big:
        header = (struct.pack('<HHHHI', 0, 0xFFFF, 2, machine, 0) + BIGOBJ_CLASS + bytes(16)
                  + struct.pack('<III', len(sections), table_start, len(table) // entry))
    else:
        header = struct.pack('<HHIIIHH', machine, len(sections), 0, table_start, len(table) // entry, 0, 0)
    return header + headers + table + struct.pack('<I', 4 + len(strings)) + bytes(strings)


def elf(symbols, comdat=()):
    """A minimal ELF64 object. symbols: (name, binding, section); comdat: sections of one COMDAT group."""
    names = bytearray(b'\0')
    table = bytearray(24)
    for name, binding, section in symbols:
        table += struct.pack('<IBBHQQ', len(names), binding << 4, 0, section, 0, 0)
        names += name.encode() + b'\0'
    group = struct.pack(f'<{len(comdat) + 1}I', 1, *comdat)
    offsets = [64, 64 + len(table), 64 + len(table) + len(names)]
    start = offsets[2] + len(group)

    def section(kind=0, offset=0, size=0, link=0):
        return struct.pack('<IIQQQQIIQQ', 0, kind, 0, 0, offset, size, link, 0, 0, 0)

    # 0: none, 1: symbol table, 2: strings, 3: group, 4 and 5: code
    headers = [section(), section(2, offsets[0], len(table), 2), section(3, offsets[1], len(names)),
               section(17, offsets[2], len(group)), section(1), section(1)]
    identification = b'\x7fELF\x02\x01\x01' + bytes(9)
    header = identification + struct.pack('<HHIQQQIHHHHHH', 1, 62, 1, 0, 0, start, 0, 64, 0, 0, 64, len(headers), 2)
    return header + bytes(table) + bytes(names) + group + b''.join(headers)


def sample_coff(**kwargs):
    sections = [(PLAIN, None), (COMDAT, 1), (COMDAT, 2)]
    return coff([('counter', 4, 0, EXTERNAL), ('needed', 0, 0, EXTERNAL), ('limit', 0, 1, EXTERNAL),
                 ('a_long_symbol_name', 0, 1, EXTERNAL), ('own_section', 0, 2, EXTERNAL),
                 ('__real@3f800000', 0, 3, EXTERNAL), ('?cache@?1??helper@@9@9', 8, 0, EXTERNAL),
                 ('hidden', 0, 1, STATIC), ('fallback', 0, 0, WEAK)], sections, **kwargs)


class TestObjectFiles(unittest.TestCase):
    def setUp(self):
        import sil_symbols
        self.symbols = sil_symbols

    def parse(self, data):
        return self.symbols.parse_object(data, 'sample.obj')

    def test_coff_normal_and_bigobj(self):
        for big in (False, True):
            with self.subTest(big=big):
                result = self.parse(sample_coff(big=big))
                self.assertEqual(result.defined, {'counter', 'limit', 'a_long_symbol_name', 'own_section'})
                self.assertEqual(result.merged, {'__real@3f800000', '?cache@?1??helper@@9@9'})
                self.assertEqual(result.undefined, {'needed'})

    def test_underscore_is_removed_from_32_bit_coff_only(self):
        data = [('_name', 0, 1, EXTERNAL), ('_other', 0, 0, EXTERNAL)]
        result = self.parse(coff(data, [(PLAIN, None)], machine=0x14c))
        self.assertEqual((result.defined, result.undefined), ({'name'}, {'other'}))
        result = self.parse(coff(data, [(PLAIN, None)]))
        self.assertEqual((result.defined, result.undefined), ({'_name'}, {'_other'}))

    def test_elf(self):
        result = self.parse(elf([('local', 0, 4), ('defined', 1, 4), ('common', 1, 0xFFF2), ('absolute', 1, 0xFFF1),
                                 ('needed', 1, 0), ('weak_need', 2, 0), ('weak', 2, 4), ('grouped', 1, 5),
                                 ('unique', 10, 4)], comdat=(5,)))
        self.assertEqual(result.defined, {'defined', 'common', 'absolute'})
        self.assertEqual(result.merged, {'weak', 'grouped', 'unique'})
        self.assertEqual(result.undefined, {'needed'})

    def test_truncated_or_unknown_input_is_an_error(self):
        objects = {'coff': sample_coff(), 'bigobj': sample_coff(big=True), 'elf': elf([('name', 1, 4)])}
        for kind, data in objects.items():
            with self.subTest(kind=kind):
                for length in range(len(data)):
                    with self.assertRaisesRegex(ValueError, '^sample.obj: '):
                        self.parse(data[:length])
        imported = struct.pack('<HHHHI', 0, 0xFFFF, 0, 0x8664, 0) + bytes(40)
        for data, message in ((b'BC\xc0\xde' + bytes(40), 'Unsupported object format'),
                              (imported, 'Unsupported object format'),
                              (b'\x7fELF\x01\x01' + bytes(60), 'Unsupported ELF class'),
                              (elf([('__gnu_lto_slim', 1, 4)]), 'link time optimization')):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.parse(data)

    def test_real_objects_of_the_compiler(self):
        source = '''#include <stdio.h>
extern int external_value;
int initialized = 1;
int uninitialized;
const int constant = 3;
const volatile short parameter = 4;
static int hidden = 5;
#ifdef _MSC_VER
__inline int inlined(void) { static int calls; return ++calls; }
#else
static int inlined(void) { return 1; }
#endif
float scaled(float value) { return value * 1.5f; }
int function(void) { printf("text %d %d", hidden, external_value); return uninitialized + inlined(); }
'''
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / 'probe.c').write_text(source)
            (root / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.20)
project(Probe C)
add_library(plain OBJECT probe.c)
add_library(big OBJECT probe.c)
if(MSVC)
  target_compile_options(big PRIVATE /bigobj)
else()
  target_compile_options(plain PRIVATE -fcommon)
  target_compile_options(big PRIVATE -fcommon)
endif()
file(GENERATE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/objects-$<CONFIG>.txt"
     CONTENT "$<TARGET_OBJECTS:plain>;$<TARGET_OBJECTS:big>")
''')
            for command in ([find_cmake(), '-S', '.', '-B', 'build'],
                            [find_cmake(), '--build', 'build', '--config', 'Debug']):
                result = subprocess.run(command, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                self.assertEqual(result.returncode, 0, result.stdout)
            listing = next(path for name in ('objects-Debug.txt', 'objects-.txt')
                           if (path := root / 'build' / name).is_file())
            paths = [Path(path) for path in listing.read_text().split(';')]
            self.assertEqual(len(paths), 2)
            for path in paths:
                with self.subTest(object=path.parent.name):
                    result = self.symbols.read_object(path)
                    self.assertEqual(result.defined, {'initialized', 'uninitialized', 'constant', 'parameter',
                                                      'scaled', 'function'})
                    self.assertIn('external_value', result.undefined)
                    self.assertNotIn('hidden', result.defined | result.merged | result.undefined)
                    if paths[0].suffix == '.obj':
                        self.assertLessEqual({'printf', 'inlined'}, result.merged)


class TestPlan(unittest.TestCase):
    def setUp(self):
        import sil_symbols
        self.symbols = sil_symbols
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def unit(self, label, defined=(), undefined=(), component=True, shared=()):
        path = self.root / f'{label}.obj'
        path.write_bytes(coff([*((name, 0, 1, EXTERNAL) for name in defined),
                               *((name, 0, 0, EXTERNAL) for name in undefined)], [(PLAIN, None)]))
        return self.symbols.Unit(label, component, f'sil_{label}_', [(f'{label}.c', path)], shared)

    def test_names_of_an_own_shared_folder_follow_the_folder(self):
        units = [self.unit('first', ['state'], ['helper', 'table'], shared=(2,)),
                 self.unit('second', ['state'], ['helper'], shared=(3,)),
                 self.unit('one', ['helper', 'table'], component=False),
                 self.unit('two', ['helper'], component=False)]
        renames, report = self.symbols.plan_isolation(units)
        self.assertEqual(renames, [{'state': 'sil_first_state', 'helper': 'sil_one_helper'},
                                   {'state': 'sil_second_state', 'helper': 'sil_two_helper'},
                                   {'helper': 'sil_one_helper'}, {'helper': 'sil_two_helper'}])
        self.assertEqual([entry['symbol'] for entry in report['isolated']], ['helper', 'state'])
        self.assertEqual(report['direct'], [])

    def test_only_a_single_other_component_is_a_direct_use(self):
        units = [self.unit('owner', ['value']), self.unit('user', undefined=['value', 'printf', 'helper']),
                 self.unit('folder', ['helper'], component=False)]
        renames, report = self.symbols.plan_isolation(units)
        self.assertEqual(renames, [{}, {}, {}])
        self.assertEqual(report['direct'], [{'user': 'user', 'symbol': 'value', 'owner': 'owner'}])

    def test_uses_that_cannot_be_isolated(self):
        units = [self.unit('a', ['value']), self.unit('b', ['value']), self.unit('c', undefined=['value'])]
        with self.assertRaisesRegex(ValueError, r'component c uses value, which it does not define; it is defined by '
                                                r'component a \(a\.c\) and component b \(b\.c\)'):
            self.symbols.plan_isolation(units)
        units = [self.unit('c', undefined=['value'], shared=(1, 2)), self.unit('one', ['value'], component=False),
                 self.unit('two', ['value'], component=False)]
        with self.assertRaisesRegex(ValueError, 'component c uses value, which several of its shared folders define'):
            self.symbols.plan_isolation(units)
        units = [self.unit('a', ['name.with.dots']), self.unit('b', ['name.with.dots'])]
        with self.assertRaisesRegex(ValueError, r'name\.with\.dots, which is not a C identifier; objects: .*a\.obj, '
                                                r'.*b\.obj'):
            self.symbols.plan_isolation(units)


WORKER = '''#include "Rte.h"
#include "util.h"

uint16 calls;
uint16 total = 100u;
const uint16 gains[2] = {1u, 2u};

uint16 accumulate(uint16 value)
{
    total = (uint16)(total + value);
    return total;
}

void Step(void)
{
    uint16 value = 0u;
    (void)Rte_Read_In_Value(&value);
    ++calls;
    (void)Rte_Write_Out_Value((uint16)(util_scale(accumulate(value)) + calls * 1000u + gains[1]));
}
'''
OTHER = '''#include "Rte.h"
#include "util.h"

uint16 calls;
uint16 total = 7u;
const uint16 gains[2] = {10u, 20u};
uint16 only_here = 5u;

uint16 accumulate(uint16 value)
{
    total = (uint16)(total + value);
    return total;
}

void Step(void)
{
    uint16 value = 0u;
    (void)Rte_Read_In_Value(&value);
    ++calls;
    (void)Rte_Write_Out_Value((uint16)(util_scale(accumulate(value)) + calls * 1000u + gains[1]));
}
'''
READER = '''#include "Rte.h"

extern uint16 only_here;

void Step(void)
{
    (void)Rte_Write_Out_Value(only_here);
}
'''
UTIL_H = 'extern const uint16 rtCP_offset[2];\nextern uint16 util_scale(uint16 value);\n'
UTIL_C = '#include "Rte_Type.h"\n#include "util.h"\nuint16 util_scale(uint16 value) { return value + rtCP_offset[0]; }\n'
TABLE_C = '#include "Rte_Type.h"\n#include "util.h"\nconst uint16 rtCP_offset[2] = {%du, 0u};\n'
# set.a, set.b, set.c, then expect.a, expect.b, expect.c and expect.d
ROWS = ((1, 10, 4, 1113, 1122, 1051, 5), (2, 20, 5, 2115, 2142, 2056, 5), (3, 30, 6, 3118, 3172, 3062, 5))


class ProjectTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.path = self.root / 'project.json'

    def project(self, instances):
        """instances maps a name to (source name and text, shared folder number or None, whether it reads)."""
        components, signals, schedule = {}, {}, []
        for order, (name, ((filename, source), shared, reads)) in enumerate(instances.items()):
            (self.root / filename).write_text(source)
            spec = {'sources': [filename], 'sr': {'Out.Value': {'direction': 'write', 'api': 'Rte_Write_Out_Value'}}}
            if shared:
                folder = self.root / f'rel{shared}'
                folder.mkdir(exist_ok=True)
                (folder / 'util.h').write_text(UTIL_H)
                (folder / 'util.c').write_text(UTIL_C)
                (folder / 'tables.c').write_text(TABLE_C % (10 * shared))
                spec.update(includes=[f'rel{shared}'], shared_sources=[f'rel{shared}/util.c', f'rel{shared}/tables.c'])
            if reads:
                spec['sr']['In.Value'] = {'direction': 'read', 'api': 'Rte_Read_In_Value'}
                signals[f'in_{name}'] = {'readers': [f'{name}.In.Value']}
            components[name] = spec
            signals[f'out_{name}'] = {'writer': f'{name}.Out.Value', 'readers': []}
            schedule.append({'instance': name, 'runnable': 'Step', 'event': 'periodic', 'period_ms': 10,
                             'order': order})
        self.path.write_text(json.dumps({'components': components, 'signals': signals, 'services': {},
                                         'schedule': schedule, 'scenario': 'normal.csv'}))

    def run_case(self, *args):
        return subprocess.run([sys.executable, str(ROOT / 'sil.py'), str(self.path), *map(str, args)],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')


class TestIsolatedBuild(ProjectTest):
    def test_colliding_globals_keep_separate_state(self):
        # Two instances of one stateful source, a component with its own shared folder and one without collisions.
        worker, other, reader = ('worker.c', WORKER), ('other.c', OTHER), ('reader.c', READER)
        self.project({'a1': (worker, 1, True), 'a2': (worker, 1, True), 'b': (other, 2, True),
                      'd': (reader, None, False)})
        lines = ['time_ms,set.in_a1,set.in_a2,set.in_b,expect.out_a1,expect.out_a2,expect.out_b,expect.out_d']
        lines += [','.join(map(str, (index * 10, *row))) for index, row in enumerate(ROWS)]
        (self.root / 'normal.csv').write_text('\n'.join(lines) + '\n')
        work, cache = self.root / 'work', self.root / 'cache'
        direct = 'component d uses only_here of component b directly, outside the RTE'
        summary = 'Isolated 6 global symbols that several components define'

        result = self.run_case('--work-dir', work, '--cache-dir', cache)
        self.assertEqual(result.returncode, 0, result.stdout)
        for text in ('Build cache miss', summary, direct, '20 ms expect.out_a1=3118 expected 3118', ': PASS'):
            self.assertIn(text, result.stdout)
        report = json.loads((work / 'symbols.json').read_text())
        isolated = {entry['symbol']: entry['definitions'] for entry in report['isolated']}
        self.assertEqual(sorted(isolated), ['accumulate', 'calls', 'gains', 'rtCP_offset', 'total', 'util_scale'])
        self.assertEqual([item['component'] for item in isolated['calls']], ['a1', 'a2', 'b'])
        self.assertEqual([item['renamed'] for item in isolated['calls']], ['sil_c0_calls', 'sil_c1_calls',
                                                                         'sil_c2_calls'])
        self.assertEqual([Path(item['shared_folder']).name for item in isolated['util_scale']], ['rel1', 'rel2'])
        self.assertEqual(Path(isolated['calls'][2]['sources'][0]).name, 'other.c')

        generated, = work.glob('g-*')
        build = generated / 'build'
        headers = build / 'rename'
        self.assertIn('#define util_scale sil_s0_util_scale', (headers / '0.h').read_text())
        self.assertEqual((headers / '3.h').read_text(), '')
        # The component without collisions was compiled once, before any rename; the others again after it.
        renamed_at = (headers / '0.h').stat().st_mtime_ns

        def compiled_at(group):
            # The first source of a group; the list names the objects for every generator.
            listing = build / 'objects/Debug' / f'{group}.txt'
            return Path(listing.read_text().splitlines()[0]).stat().st_mtime_ns

        self.assertLess(compiled_at(3), renamed_at)
        self.assertGreaterEqual(compiled_at(0), renamed_at)

        (work / 'symbols.json').unlink()
        result = self.run_case('--stage', 'build', '--work-dir', work, '--cache-dir', cache)
        self.assertEqual(result.returncode, 0, result.stdout)
        for text in ('Build cache hit', summary, direct):
            self.assertIn(text, result.stdout)
        self.assertEqual(json.loads((work / 'symbols.json').read_text()), report)
        # A rebuild in the same folder starts again from empty rename headers.
        result = self.run_case('--stage', 'build', '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(summary, result.stdout)
        result = self.run_case('--stage', 'replay', '--work-dir', work)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_ambiguous_use_stops_the_build(self):
        worker, reader = ('worker.c', WORKER), ('reader.c', READER.replace('only_here', 'total'))
        self.project({'a1': (worker, 1, True), 'a2': (worker, 1, True), 'd': (reader, None, False)})
        (self.root / 'normal.csv').write_text('time_ms,set.in_a1,set.in_a2,expect.out_d\n0,1,1,0\n')
        result = self.run_case()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('component d uses total, which it does not define; it is defined by component a1', result.stdout)
        self.assertIn('and component a2', result.stdout)
        self.assertNotIn(': PASS', result.stdout)


class TestDirectBackend(ProjectTest):
    """The compile steps of the direct backend, with a stand-in for the compiler."""

    def test_only_colliding_units_are_compiled_again(self):
        from sil_build import build_direct, rename_path

        self.project({'a': (('worker.c', WORKER), None, True), 'b': (('other.c', OTHER), None, True),
                      'd': (('reader.c', READER), None, False)})
        settings = {'backend': 'gcc', 'compiler': None, 'cflags': [], 'ldflags': [], 'policy': None, 'coverage': False}
        work = self.root / 'work'
        state = generate_workspace(self.path, work, settings)
        root = source_directory(work, state)
        compiled, headers = [], {}

        def compiler(command, **_):
            if '-c' not in command:
                return
            source, output = (Path(command[command.index(option) + 1]) for option in ('-c', '-o'))
            header = Path(command[command.index('-include') + 1])
            renames = dict(line.split()[1:] for line in header.read_text().splitlines())
            names = ['only_here'] if source.name == 'other.c' else []
            names += [] if source.name == 'reader.c' else ['total']
            output.write_bytes(coff([(renames.get(name, name), 0, 1, EXTERNAL) for name in names], [(PLAIN, None)]))
            compiled.append(source.name)
            headers[source.name] = header

        with patch('sil_build.subprocess.run', compiler):
            report = build_direct(state, root, root / 'program')
        self.assertEqual(compiled, ['worker.c', 'other.c', 'reader.c', 'worker.c', 'other.c'])
        self.assertEqual([entry['symbol'] for entry in report['isolated']], ['total'])
        self.assertEqual(headers['worker.c'], rename_path(root, 0))
        self.assertEqual(headers['other.c'].read_text(), '#define total sil_c1_total\n')
        self.assertEqual(headers['reader.c'].read_text(), '')


if __name__ == '__main__':
    unittest.main()
