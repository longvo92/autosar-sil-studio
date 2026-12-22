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


def load_manifest(path, inputs=None):
    """Return the resolved manifest; inputs collects the ARXML files that an import reads."""
    cfg = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_object)
    return import_arxml(cfg, path, inputs) if 'arxml' in cfg else cfg


def cmake_quote(value):
    value = str(value)
    equals = '='
    while f']{equals}]' in value:
        equals += '='
    return f'[{equals}[{value}]{equals}]'


def generate_code(path, build, policy=None, cflags=(), ldflags=()):
    cfg = load_manifest(path)
    include_dirs = [folder for folder in explicit_paths(cflags) if folder.is_dir()]
    project = generate_composition(cfg, path, include_dirs) if 'components' in cfg else generate_legacy(cfg, path)
    code, fields = project.code, project.fields
    code[:0] = ['#if defined(_MSC_VER) && !defined(_CRT_SECURE_NO_WARNINGS)',
                '#define _CRT_SECURE_NO_WARNINGS', '#endif']
    comparison = policies(policy, fields)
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
    code += ['};', f'#define {runtime_prefix}BASE_TICK {tick}u',
             # Set by the --quiet argument: only failing lines and the verdict are printed.
             f'static int {runtime_prefix}quiet;',
             f'static void {runtime_prefix}dispatch(uint32_t {runtime_prefix}time_ms) {{']
    time = f'{runtime_prefix}time_ms'
    if project.before_dispatch:
        code.append(f'    {project.before_dispatch}({time}, {runtime_prefix}quiet);')
    for event in project.events:
        if event.period is None:
            condition = f'{time} == 0'
        elif event.offset:
            condition = f'{time} >= {event.offset}u && ({time} - {event.offset}u) % {event.period}u == 0'
        else:
            condition = f'{time} % {event.period}u == 0'
        code.append(f'    if ({condition}) {event.symbol}();')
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

static int sil_replay_run(FILE *data)
{
    uint32_t row_count, column_count;
    uint32_t columns[sil_replay_FIELD_COUNT];
    size_t offsets[sil_replay_FIELD_COUNT];
    size_t row_size = 0;
    unsigned char seen[sil_replay_FIELD_COUNT] = {0};
    unsigned char row[4 * sil_replay_FIELD_COUNT];
    int has_expected = 0;

    if (!sil_replay_read_u32(data, &row_count) || !sil_replay_read_u32(data, &column_count) ||
        !row_count || row_count - 1u > 2147483647u / sil_replay_BASE_TICK ||
        !column_count || column_count > sil_replay_FIELD_COUNT) return sil_replay_invalid_dataset();

    for (uint32_t i = 0; i < column_count; ++i) {
        uint32_t id;
        if (!sil_replay_read_u32(data, &id) || id >= sil_replay_FIELD_COUNT || seen[id])
            return sil_replay_invalid_dataset();
        columns[i] = id;
        offsets[i] = row_size;
        row_size += sil_replay_fields[id].width == 4u ? 4u : 2u;
        seen[id] = 1;
        if (sil_replay_fields[id].expected_name) has_expected = 1;
    }
    if (!has_expected) return sil_replay_invalid_dataset();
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
        for (uint32_t i = 0; i < column_count; ++i) {
            const sil_replay_Field *field = &sil_replay_fields[columns[i]];
            if (field->expected_name) {
                double expected = sil_replay_row_value(row + offsets[i], field);
                if (field->available && !*field->available) {
                    printf("%lu ms FAIL %s unavailable\n", (unsigned long)time_ms, field->expected_name);
                    if (sil_replay_quiet) puts("FAIL");
                    return 1;
                }
                double actual = sil_replay_load(field);
                double delta = actual >= expected ? actual - expected : expected - actual;
                int failed = !isfinite(actual) || delta > field->tolerance;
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
                    return 1;
                }
            }
        }
    }
    if (fgetc(data) != EOF || ferror(data)) return sil_replay_invalid_dataset();
    puts("PASS");
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 3 && strcmp(argv[2], "--quiet") == 0) sil_replay_quiet = 1;
    else if (argc != 2) return sil_replay_invalid_dataset();
    FILE *data = fopen(argv[1], "rb");
    if (!data) return sil_replay_invalid_dataset();
    int result = sil_replay_run(data);
    fclose(data);
    return result;
}
'''

