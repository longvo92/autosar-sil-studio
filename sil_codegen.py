"""Generate native RTE and replay sources independently of scenario data."""
import json
import math

from sil_contract import (Event, ProjectCode, ReplayField, SourceGroup, TYPE_HEADER,
                          check, identifier, number, source_paths, unique_object)
from sil_composition import generate_composition
from sil_sources import explicit_paths
from sil_arxml import import_arxml
from sil_scenarios import dataset_name, policies, prepare_datasets, scenario_paths


def generate_legacy(cfg, path):
    cells, services = cfg['cells'], cfg['services']
    check(len(set(services)) == len(services), 'Duplicate service')
    files = source_paths(path, cfg['sources'])
    header = TYPE_HEADER.copy()
    code = ['#include "Rte.h"', '#include <stdio.h>']
    fields = {}
    for name, initial in cells.items():
        var = 'cell_' + identifier(name)
        code.append(f'static uint16 {var} = {number(initial)};')
        fields['set.' + name] = fields['expect.' + name] = ReplayField(var)
    for name in services:
        identifier(name)
        code += [f'static uint16 out_{name};', f'static uint16 status_{name};']
        fields[f'out.{name}'] = ReplayField(f'out_{name}', required=True)
        fields[f'status.{name}'] = ReplayField(f'status_{name}', 1, True)
    for api, (kind, target) in cfg['bindings'].items():
        identifier(api)
        check(kind in ('read', 'write', 'call') and api.startswith('Rte_' + kind.title() + '_'),
              f'Unsupported API {api}')
        check(target in (services if kind == 'call' else cells), f'Unresolved {target}')
        arg = 'uint16 v' if kind == 'write' else 'uint16 *v'
        signature = f'Std_ReturnType {api}({arg})'
        header.append(signature + ';')
        body = {'read': f'*v = cell_{target}; return E_OK;',
                'write': f'cell_{target} = v; return E_OK;',
                'call': f'if (status_{target} == E_OK) *v = out_{target}; return (Std_ReturnType)status_{target};'}
        code.append(signature + ' { ' + body[kind] + ' }')
    tasks = [(identifier(fn), number(period, 2147483647)) for fn, period in cfg['schedule']]
    check(tasks and all(p for _, p in tasks) and len(dict(tasks)) == len(tasks), 'Invalid schedule')
    code.extend(f'void {fn}(void);' for fn, _ in tasks)
    return ProjectCode({'Rte.h': header}, code, fields, [SourceGroup(files)],
                       [Event(fn, period) for fn, period in tasks])


def load_manifest(path, inputs=None, details=None):
    """Return the resolved manifest; inputs collects the ARXML files that an import reads.

    details collects what only the display of a result needs, such as units and enumeration texts.
    """
    cfg = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)
    return import_arxml(cfg, path, inputs, details) if 'arxml' in cfg else cfg


def add_details(model, details):
    """Attach units, enumeration texts and the scaling of inter-runnable variables to the description."""
    description = model['description']
    for signal in description['signals']:
        signal.update(details.get('signals', {}).get(signal['name'], {}))
    columns = {column['name']: column for column in model['irv_columns']}
    for irv in description['irvs']:
        entry = dict(details.get('irvs', {}).get(irv['column'], {}))
        if 'scaling' in entry:
            columns[irv['column']]['scaling'] = entry.pop('scaling')
        irv.update(entry)
    for service in description['services']:
        for client in service['clients']:
            for argument in client['arguments']:
                argument.update(details.get('arguments', {}).get(f'{client["endpoint"]}.{argument["name"]}', {}))


def cmake_quote(value):
    value = str(value)
    equals = '='
    while f']{equals}]' in value:
        equals += '='
    return f'[{equals}[{value}]{equals}]'


def generate_code(path, build, policy=None, cflags=(), ldflags=(), debug=False):
    details = {}
    cfg = load_manifest(path, details=details)
    include_dirs = [folder for folder in explicit_paths(cflags) if folder.is_dir()]
    check(not debug or 'components' in cfg, 'Debugging needs a composition project')
    project = (generate_composition(cfg, path, include_dirs, debug) if 'components' in cfg
               else generate_legacy(cfg, path))
    code, fields = project.code, project.fields
    code[:0] = ['#if defined(_MSC_VER) && !defined(_CRT_SECURE_NO_WARNINGS)',
                '#define _CRT_SECURE_NO_WARNINGS', '#endif']
    comparison = policies(policy, fields)
    project.tolerances = comparison
    if project.model:
        add_details(project.model, details)
        # The description names the values whose physical meaning is not known, which test cases rely on.
        project.model['test_cases'] = True
        # Where the record holds the value that each expected field compares.
        positions = {storage: index for index, (storage, _) in enumerate(project.records)}
        project.model['expected'] = {name: positions[field.storage] for name, field in fields.items()
                                     if name.startswith('expect.')}
    periods = [event.period for event in project.events if event.period is not None]
    offsets = [event.offset for event in project.events]
    tick = math.gcd(*periods, *offsets) or 1
    # Keep runtime symbols distinct from manifest-defined runnable names.
    runtime_prefix = 'sil_replay_'
    while any(event.symbol.startswith(runtime_prefix) for event in project.events):
        runtime_prefix += '_'
    code.extend(['#include <float.h>', '#include <math.h>', '#include <string.h>'])
    if any(field.is_float for field in fields.values()):
        code.append('_Static_assert(sizeof(float32) == 4 && FLT_RADIX == 2 && FLT_MANT_DIG == 24 && '
                    'FLT_MAX_EXP == 128, "float32 requires IEEE 754 binary32");')
    code.extend([f'enum {{ {runtime_prefix}UNSIGNED, {runtime_prefix}SIGNED, {runtime_prefix}FLOAT }};',
                 'typedef struct {',
                 '    const char *expected_name;',
                 '    void *value;',
                 '    double minimum;',
                 '    double maximum;',
                 '    double tolerance;',
                 '    uint8_t width;',
                 '    uint8_t kind;',
                 '    int required;',
                 '    const uint16 *available;',
                 f'}} {runtime_prefix}Field;',
                 f'static const {runtime_prefix}Field {runtime_prefix}fields[] = {{'])
    for name, field in fields.items():
        expected = f'"{name}"' if name.startswith('expect.') else 'NULL'
        available = f'&{field.available}' if field.available else 'NULL'
        kind = runtime_prefix + ('FLOAT' if field.is_float else 'SIGNED' if field.signed else 'UNSIGNED')
        code.append(f'    {{ {expected}, &{field.storage}, {field.minimum}.0, {field.limit or 0}.0, '
                    f'{comparison.get(name, 0)}, {field.width}u, {kind}, {int(field.required)}, {available} }},')
    code.extend(['};', 'typedef struct {', '    const void *value;', '    const uint16 *available;',
                 '    uint8_t width;', f'}} {runtime_prefix}Record;',
                 f'static const {runtime_prefix}Record {runtime_prefix}records[] = {{'])
    record_size = 0
    columns = [*project.model['columns'], *project.model['irv_columns']] if project.model else []
    for column, (storage, available) in zip(columns, project.records):
        available = f'&{available}' if available else 'NULL'
        code.append(f'    {{ &{storage}, {available}, {column["width"]}u }},')
        record_size += column['width']
    for column in project.model['columns'] if project.model else []:
        kind = 'expect.' if column['kind'] != 'stub' else ''
        column['tolerance'] = comparison.get(kind + column['name'], 0)
    code += ['    { NULL, NULL, 0u }', '};', f'#define {runtime_prefix}RECORD_SIZE {record_size or 1}u',
             f'#define {runtime_prefix}BASE_TICK {tick}u',
             # Set by the --quiet argument: only failing lines and the verdict are printed.
             f'static int {runtime_prefix}quiet;',
             # Set by the --warmup argument: expected values of earlier ticks are not compared.
             f'static uint32_t {runtime_prefix}warmup;',
             f'static void {runtime_prefix}dispatch(uint32_t {runtime_prefix}time_ms) {{']
    time = f'{runtime_prefix}time_ms'
    if project.before_dispatch:
        code.append(f'    {project.before_dispatch}({time}, {runtime_prefix}quiet);')
    if debug:
        code.append(f'    sil_debug_begin_tick({time});')
    for index, event in enumerate(project.events):
        if event.period is None:
            condition = f'{time} == 0'
        elif event.offset:
            condition = f'{time} >= {event.offset}u && ({time} - {event.offset}u) % {event.period}u == 0'
        else:
            condition = f'{time} % {event.period}u == 0'
        # The number of the running event tells a debug build which runnable an RTE access belongs to.
        call = f'{{ sil_debug_event = {index + 1}u; {event.symbol}(); }}' if debug else f'{event.symbol}();'
        code.append(f'    if ({condition}) {call}')
    code.append('}')
    code.append(REPLAY_RUNTIME.replace('sil_replay_', runtime_prefix))
    build.mkdir(parents=True, exist_ok=True)
    for name, lines in {**project.headers, 'main.c': code}.items():
        target = build / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    cmake = ['cmake_minimum_required(VERSION 3.20)', 'project(SilDemo LANGUAGES C)',
             'if(NOT CMAKE_CONFIGURATION_TYPES AND NOT CMAKE_BUILD_TYPE)',
             '  set(CMAKE_BUILD_TYPE Debug CACHE STRING "Native SIL build type" FORCE)', 'endif()',
             'add_executable(sil_demo main.c']
    for group in project.groups:
        if group.include_dir is None:
            cmake.extend('  ' + cmake_quote(f.as_posix()) for f in group.sources)
    cmake += [')', 'target_include_directories(sil_demo PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}")',
              'set_target_properties(sil_demo PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES '
              'RUNTIME_OUTPUT_DIRECTORY "${CMAKE_CURRENT_BINARY_DIR}/bin" '
              'RUNTIME_OUTPUT_DIRECTORY_DEBUG "${CMAKE_CURRENT_BINARY_DIR}/bin")',
              'enable_testing()']
    if cflags:
        cmake.append('target_compile_options(sil_demo PRIVATE ' + ' '.join(map(cmake_quote, cflags)) + ')')
    if ldflags:
        cmake.append('target_link_options(sil_demo PRIVATE ' + ' '.join(map(cmake_quote, ldflags)) + ')')
    for index, group in enumerate(project.groups):
        if group.include_dir is None:
            continue
        target = f'sil_component_{index}'
        rename = f'${{CMAKE_CURRENT_BINARY_DIR}}/rename/{index}.h'
        cmake.append(f'add_library({target} OBJECT')
        cmake.extend('  ' + cmake_quote(f.as_posix()) for f in group.sources)
        folders = ''.join(f' {cmake_quote(folder.as_posix())}' for folder in group.includes)
        cmake.extend([')', f'target_include_directories({target} PRIVATE '
                      f'"${{CMAKE_CURRENT_SOURCE_DIR}}/{group.include_dir}" "${{CMAKE_CURRENT_SOURCE_DIR}}"{folders})',
                      f'set_target_properties({target} PROPERTIES C_STANDARD 11 C_STANDARD_REQUIRED YES)',
                      f'target_sources(sil_demo PRIVATE $<TARGET_OBJECTS:{target}>)',
                      # The build renames colliding globals here; the header is included even while empty.
                      f'if(NOT EXISTS "{rename}")', f'  file(WRITE "{rename}" "")', 'endif()',
                      'if(MSVC)', f'  target_compile_options({target} PRIVATE "/FI{rename}")', 'else()',
                      f'  target_compile_options({target} PRIVATE "SHELL:-include \\"{rename}\\"")', 'endif()',
                      f'file(GENERATE OUTPUT "${{CMAKE_CURRENT_BINARY_DIR}}/objects/$<CONFIG>/{index}.txt" '
                      f'CONTENT "$<JOIN:$<TARGET_OBJECTS:{target}>,\\n>")'])
        if cflags:
            cmake.append(f'target_compile_options({target} PRIVATE ' + ' '.join(map(cmake_quote, cflags)) + ')')
        if group.foreign:
            cmake.extend(['if(MSVC)', f'  target_compile_options({target} PRIVATE /we4013)', 'else()',
                          f'  target_compile_options({target} PRIVATE -Werror=implicit-function-declaration)',
                          'endif()'])
    targets = [f'sil_component_{index}' for index, group in enumerate(project.groups) if group.include_dir is not None]
    if targets:
        # Compiles the component objects without linking them.
        cmake.extend(['add_custom_target(sil_objects)', f'add_dependencies(sil_objects {" ".join(targets)})'])
    if any(group.foreign for group in project.groups):
        # Generated code calls the C math library, which is separate outside Windows.
        cmake.extend(['if(NOT WIN32)', '  target_link_libraries(sil_demo PRIVATE m)', 'endif()'])
    (build / 'CMakeLists.txt').write_text('\n'.join(cmake) + '\n', encoding='utf-8')
    default = str((path.parent / cfg['scenario']).resolve()) if 'scenario' in cfg else None
    return project, tick, default, [*project.headers, 'main.c', 'CMakeLists.txt']


def prepare_project(path, build, scenarios=None):
    """Compatibility helper for callers that generate a self-contained CTest project."""
    project, tick, default, _ = generate_code(path, build)
    scenarios = scenario_paths(scenarios, [], default)
    prepare_datasets(scenarios, build, project.fields, tick)
    cmake = []
    for index in range(len(scenarios)):
        name = 'replay' if len(scenarios) == 1 else f'replay_{index + 1}'
        cmake.extend([f'add_test(NAME {name} COMMAND sil_demo {dataset_name(index)})',
                      f'set_tests_properties({name} PROPERTIES WORKING_DIRECTORY "${{CMAKE_CURRENT_SOURCE_DIR}}")'])
    with (build / 'CMakeLists.txt').open('a', encoding='utf-8') as stream:
        stream.write('\n'.join(cmake) + '\n')
    return project


def generate(path, build, scenarios=None):
    project = prepare_project(path, build, scenarios)
    return [source for group in project.groups for source in group.sources]


REPLAY_RUNTIME = r'''
#define sil_replay_FIELD_COUNT (sizeof(sil_replay_fields) / sizeof(sil_replay_fields[0]))

static int sil_replay_read_u32(FILE *data, uint32_t *value)
{
    unsigned char bytes[4];
    if (fread(bytes, 1, sizeof(bytes), data) != sizeof(bytes)) return 0;
    *value = (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
             ((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
    return 1;
}

static int sil_replay_invalid_dataset(void)
{
    fputs("FAIL invalid replay dataset\n", stderr);
    return 1;
}

static double sil_replay_row_value(const unsigned char *row, const sil_replay_Field *field)
{
    uint32_t bits = (uint32_t)row[0] | ((uint32_t)row[1] << 8);
    if (field->width == 4u) bits |= ((uint32_t)row[2] << 16) | ((uint32_t)row[3] << 24);
    if (field->kind == sil_replay_FLOAT) {
        float32 value;
        memcpy(&value, &bits, sizeof(value));
        return (double)value;
    }
    if (field->kind == sil_replay_SIGNED && field->width == 4u) {
        int32_t value;
        memcpy(&value, &bits, sizeof(value));
        return (double)value;
    }
    if (field->kind == sil_replay_SIGNED) {
        uint16_t half = (uint16_t)bits;
        int16_t value;
        memcpy(&value, &half, sizeof(value));
        return (double)value;
    }
    return (double)bits;
}

static void sil_replay_store(const sil_replay_Field *field, double value)
{
    if (field->kind == sil_replay_FLOAT) {
        *(float32 *)field->value = (float32)value;
    } else if (field->kind == sil_replay_SIGNED) {
        if (field->width == 1u) *(int8_t *)field->value = (int8_t)value;
        else if (field->width == 4u) *(int32_t *)field->value = (int32_t)value;
        else *(int16_t *)field->value = (int16_t)value;
    } else {
        if (field->width == 1u) *(uint8_t *)field->value = (uint8_t)value;
        else if (field->width == 4u) *(uint32_t *)field->value = (uint32_t)value;
        else *(uint16 *)field->value = (uint16)value;
    }
}

static double sil_replay_load(const sil_replay_Field *field)
{
    if (field->kind == sil_replay_FLOAT) return (double)*(const float32 *)field->value;
    if (field->kind == sil_replay_SIGNED) {
        if (field->width == 1u) return (double)*(const int8_t *)field->value;
        if (field->width == 4u) return (double)*(const int32_t *)field->value;
        return (double)*(const int16_t *)field->value;
    }
    if (field->width == 1u) return (double)*(const uint8_t *)field->value;
    if (field->width == 4u) return (double)*(const uint32_t *)field->value;
    return (double)*(const uint16 *)field->value;
}

static void sil_replay_put_u32(unsigned char *out, uint32_t value, unsigned width)
{
    for (unsigned i = 0; i < width; ++i) out[i] = (unsigned char)(value >> (8u * i));
}

/* One row of the record: little-endian, and zero for a value that does not exist in this tick. */
static int sil_replay_record_tick(FILE *record)
{
    static unsigned char row[sil_replay_RECORD_SIZE];
    size_t size = 0;
    for (const sil_replay_Record *item = sil_replay_records; item->width; ++item) {
        unsigned width = item->width;
        uint32_t bits = 0;
        if (!item->available || *item->available) {
            if (width == 1u) {
                uint8_t value;
                memcpy(&value, item->value, sizeof(value));
                bits = value;
            } else if (width == 2u) {
                uint16_t value;
                memcpy(&value, item->value, sizeof(value));
                bits = value;
            } else {
                memcpy(&bits, item->value, sizeof(bits));
            }
        }
        sil_replay_put_u32(row + size, bits, width);
        size += width;
    }
    return fwrite(row, 1, size, record) == size;
}

static int sil_replay_record_header(FILE *record)
{
    unsigned char header[12] = {'S', 'I', 'L', 'R', 'E', 'C', '0', '1'};
    uint32_t size = 0;
    for (const sil_replay_Record *item = sil_replay_records; item->width; ++item) size += item->width;
    sil_replay_put_u32(header + 8, size, 4u);
    return fwrite(header, 1, sizeof(header), record) == sizeof(header);
}

/* The footer marks a complete record; a process that ends before it leaves none. */
static int sil_replay_record_footer(FILE *record, uint32_t ticks)
{
    unsigned char footer[12] = {0, 0, 0, 0, 'S', 'I', 'L', 'D', 'O', 'N', 'E', '1'};
    sil_replay_put_u32(footer, ticks, 4u);
    return fwrite(footer, 1, sizeof(footer), record) == sizeof(footer);
}

static int sil_replay_record_error(void)
{
    fputs("FAIL cannot write the replay record\n", stderr);
    return 1;
}

static int sil_replay_run(FILE *data, FILE *record)
{
    uint32_t row_count, column_count;
    uint32_t columns[sil_replay_FIELD_COUNT];
    size_t offsets[sil_replay_FIELD_COUNT];
    size_t row_size = 0;
    unsigned char seen[sil_replay_FIELD_COUNT] = {0};
    unsigned char row[4 * sil_replay_FIELD_COUNT];
    int compared = 0, failed_run = 0;

    if (!sil_replay_read_u32(data, &row_count) || !sil_replay_read_u32(data, &column_count) ||
        !row_count || row_count - 1u > 2147483647u / sil_replay_BASE_TICK ||
        column_count > sil_replay_FIELD_COUNT) return sil_replay_invalid_dataset();
    if (record && !sil_replay_record_header(record)) return sil_replay_record_error();

    for (uint32_t i = 0; i < column_count; ++i) {
        uint32_t id;
        if (!sil_replay_read_u32(data, &id) || id >= sil_replay_FIELD_COUNT || seen[id])
            return sil_replay_invalid_dataset();
        columns[i] = id;
        offsets[i] = row_size;
        row_size += sil_replay_fields[id].width == 4u ? 4u : 2u;
        seen[id] = 1;
    }
    for (size_t i = 0; i < sil_replay_FIELD_COUNT; ++i) {
        if (sil_replay_fields[i].required && !seen[i]) return sil_replay_invalid_dataset();
    }

    for (uint32_t tick = 0; tick < row_count; ++tick) {
        uint32_t time_ms = tick * sil_replay_BASE_TICK;
        if (fread(row, 1, row_size, data) != row_size) return sil_replay_invalid_dataset();
        for (uint32_t i = 0; i < column_count; ++i) {
            const sil_replay_Field *field = &sil_replay_fields[columns[i]];
            double value = sil_replay_row_value(row + offsets[i], field);
            if (!isfinite(value) || (field->kind != sil_replay_FLOAT &&
                (value < field->minimum || value > field->maximum))) return sil_replay_invalid_dataset();
            if (!field->expected_name) sil_replay_store(field, value);
        }
        sil_replay_dispatch(time_ms);
        if (record && !sil_replay_record_tick(record)) return sil_replay_record_error();
        if (failed_run || time_ms < sil_replay_warmup) continue;
        for (uint32_t i = 0; i < column_count && !failed_run; ++i) {
            const sil_replay_Field *field = &sil_replay_fields[columns[i]];
            if (field->expected_name) {
                double expected = sil_replay_row_value(row + offsets[i], field);
                if (field->available && !*field->available) {
                    printf("%lu ms FAIL %s unavailable\n", (unsigned long)time_ms, field->expected_name);
                    if (sil_replay_quiet) puts("FAIL");
                    failed_run = 1;
                    break;
                }
                double actual = sil_replay_load(field);
                double delta = actual >= expected ? actual - expected : expected - actual;
                int failed = !isfinite(actual) || delta > field->tolerance;
                compared = 1;
                if (sil_replay_quiet && !failed) continue;
                if (field->kind == sil_replay_FLOAT) {
                    printf("%lu ms %s=%.9g expected %.9g", (unsigned long)time_ms,
                           field->expected_name, actual, expected);
                    if (field->tolerance) printf(" tolerance %.9g", field->tolerance);
                } else {
                    if (field->kind == sil_replay_SIGNED) {
                        printf("%lu ms %s=%ld expected %ld", (unsigned long)time_ms,
                               field->expected_name, (long)actual, (long)expected);
                    } else {
                        printf("%lu ms %s=%lu expected %lu", (unsigned long)time_ms,
                               field->expected_name, (unsigned long)actual, (unsigned long)expected);
                    }
                    /* A signed range is wider than long; a tolerance always fits unsigned long. */
                    if (field->tolerance) printf(" tolerance %lu", (unsigned long)field->tolerance);
                }
                putchar('\n');
                if (failed) {
                    if (sil_replay_quiet) puts("FAIL");
                    failed_run = 1;
                }
            }
        }
        if (failed_run) {
            if (!record) return 1;
            /* The record goes on to the last tick for the baseline comparison; nothing more is printed. */
            sil_replay_quiet = 1;
        }
    }
    if (fgetc(data) != EOF || ferror(data)) return sil_replay_invalid_dataset();
    if (record && !sil_replay_record_footer(record, row_count)) return sil_replay_record_error();
    if (failed_run) return 1;
    if (!compared) {
        puts("NOT CHECKED");
        return 3;
    }
    puts("PASS");
    return 0;
}

int main(int argc, char **argv)
{
    const char *record_path = NULL;
    FILE *record = NULL;
    if (argc < 2) return sil_replay_invalid_dataset();
    for (int i = 2; i < argc; ++i) {
        if (strcmp(argv[i], "--quiet") == 0) {
            sil_replay_quiet = 1;
        } else if (strcmp(argv[i], "--record") == 0 && i + 1 < argc) {
            record_path = argv[++i];
        } else if (strcmp(argv[i], "--warmup") == 0 && i + 1 < argc) {
            for (const char *digit = argv[++i]; *digit; ++digit) {
                if (*digit < '0' || *digit > '9') return sil_replay_invalid_dataset();
                sil_replay_warmup = sil_replay_warmup * 10u + (uint32_t)(*digit - '0');
            }
        } else {
            return sil_replay_invalid_dataset();
        }
    }
    FILE *data = fopen(argv[1], "rb");
    if (!data) return sil_replay_invalid_dataset();
    if (record_path && !(record = fopen(record_path, "wb"))) {
        fclose(data);
        return sil_replay_record_error();
    }
    int result = sil_replay_run(data, record);
    fclose(data);
    if (record && fclose(record) != 0) result = sil_replay_record_error();
    return result;
}
'''

