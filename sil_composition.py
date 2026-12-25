"""Generate instance-scoped native RTE code from the typed composition IR."""
from dataclasses import replace

from sil_contract import Event, ProjectCode, ReplayField, SourceGroup, check
from sil_debug_code import RUNTIME, debug_targets, instrument
from sil_headers import STANDARD_HEADERS, rte_type_header
from sil_model import parse_composition
from sil_sources import follow, used_names
from sil_types import BUILTIN_TYPES, value_leaves, value_text


TYPE_NAMES = {(kind.width, kind.limit, kind.minimum): name for name, kind in BUILTIN_TYPES.items()}


class Recording:
    """The values that a replay can record after a tick, for the comparison with a baseline.

    Columns of role input are external values, output are results, internal are calls between components.
    """

    def __init__(self):
        self.columns, self.storage = [], []

    def add(self, kind, name, group, role, storage, type_name, types, *, available=None, scaling=None, **links):
        for leaf in types.leaves(type_name):
            self.columns.append({'kind': kind, 'name': name + leaf.suffix, 'group': group or name + leaf.suffix,
                                 'role': role, 'type': TYPE_NAMES[leaf.width, leaf.limit, leaf.minimum],
                                 'width': leaf.width, 'scaling': scaling, 'count': links.get('count'),
                                 'status': links.get('status')})
            self.storage.append((storage + leaf.suffix, available))


def signature(symbol, args, types):
    params = []
    for i, arg in enumerate(args):
        aggregate = types.aggregate(arg.type_name)
        const = 'const ' if aggregate and arg.direction == 'in' else ''
        pointer = '*' if aggregate or arg.direction != 'in' else ''
        params.append(f'{const}{arg.type_name} {pointer}arg_{i}')
    return f'Std_ReturnType {symbol}({", ".join(params) or "void"})'


def copy_value(types, type_name, destination, source):
    if types.aggregate(type_name):
        return f'memcpy(&({destination}), &({source}), sizeof({destination}));'
    return f'{destination} = {source};'


def add_projection(fields, name, storage, type_name, types, *, required=False, available=None):
    for leaf in types.leaves(type_name):
        fields[name + leaf.suffix] = ReplayField(storage + leaf.suffix, leaf.limit, required, available, leaf.width,
                                                 leaf.minimum)


def trace_format(leaf):
    """printf conversion and argument cast for one scalar leaf."""
    if leaf.is_float:
        return '%.9g', 'double'
    return ('%ld', 'long') if leaf.signed else ('%u', 'unsigned')


def recorded_scaling(scaling):
    return list(scaling) if isinstance(scaling, tuple) else scaling


def emit_call(endpoint, symbol, target, types, fields, code, resets, index, recording, scaling):
    """Emit one client wrapper and the observations for its last completed call."""
    args = endpoint.arguments
    base = f'sil_m2_record_{index}'
    count, status, success = f'{base}_count', f'{base}_status', f'{base}_success'
    code.extend([f'static uint16 {count};', f'static uint16 {status};'])
    resets.append(f'    {count} = 0;')
    fields[f'expect.count.{endpoint.name}'] = ReplayField(count)
    fields[f'expect.status.{endpoint.name}'] = ReplayField(status, 255, available=count)
    inputs, outputs = [], []
    for i, arg in enumerate(args):
        if arg.direction in ('in', 'inout'):
            var = f'{base}_in_{i}'
            code.append(f'static {arg.type_name} {var};')
            add_projection(fields, f'expect.in.{endpoint.name}.{arg.name}', var, arg.type_name, types, available=count)
            inputs.append((i, arg, var))
        if arg.direction in ('out', 'inout'):
            var = f'{base}_out_{i}'
            code.append(f'static {arg.type_name} {var};')
            add_projection(fields, f'expect.out.{endpoint.name}.{arg.name}', var, arg.type_name, types, available=success)
            outputs.append((i, arg, var))
    if outputs:
        code.append(f'static uint16 {success};')
        resets.append(f'    {success} = 0;')

    # Calls of a service without a server leave the composition; they are results like written signals.
    role = 'internal' if isinstance(target, str) else 'output'
    links = {'count': f'count.{endpoint.name}', 'status': f'status.{endpoint.name}'}
    recording.add('call', links['count'], endpoint.name, role, count, 'uint16', types)
    recording.add('call', links['status'], endpoint.name, role, status, 'uint16', types, available=count,
                  count=links['count'])
    for i, arg, var in inputs:
        recording.add('call', f'in.{endpoint.name}.{arg.name}', endpoint.name, role, var, arg.type_name, types,
                      available=count, scaling=recorded_scaling(scaling.get(arg.name)), count=links['count'])
    for i, arg, var in outputs:
        recording.add('call', f'out.{endpoint.name}.{arg.name}', endpoint.name, role, var, arg.type_name, types,
                      available=success, scaling=recorded_scaling(scaling.get(arg.name)), **links)

    code.append(signature(symbol, args, types) + ' {')
    code += [f'    if ({count} == UINT16_MAX) {{',
             f'        fputs("FAIL {endpoint.name} call count overflow\\n", stderr);',
             '        exit(1);', '    }', f'    ++{count};']
    for i, arg, _ in inputs:
        source = f'*arg_{i}' if arg.direction == 'inout' or types.aggregate(arg.type_name) else f'arg_{i}'
        code.append(f'    {arg.type_name} input_{i};')
        code.append('    ' + copy_value(types, arg.type_name, f'input_{i}', source))
    code.append('    if (!sil_m2_quiet) {')
    code.append(f'        printf("%lu ms call {endpoint.name} begin count=%u", '
                f'(unsigned long)sil_m2_time_ms, (unsigned){count});')
    for i, arg, _ in inputs:
        for leaf in types.leaves(arg.type_name):
            fmt, cast = trace_format(leaf)
            code.append(f'        printf(" {arg.name}{leaf.suffix}.in={fmt}", ({cast})input_{i}{leaf.suffix});')
    code += ["        putchar('\\n');", '    }']

    if isinstance(target, str):
        code.append(f'    Std_ReturnType result = {target}('
                    + ', '.join(f'arg_{i}' for i in range(len(args))) + ');')
    else:
        response_status, response_outputs = target
        code.append(f'    Std_ReturnType result = (Std_ReturnType){response_status};')
        if outputs:
            code.append('    if (result == E_OK) {')
            code.extend('        ' + copy_value(types, arg.type_name, f'*arg_{i}', response_outputs[i])
                        for i, arg, _ in outputs)
            code.append('    }')

    code.append(f'    {status} = result;')
    code.extend('    ' + copy_value(types, arg.type_name, var, f'input_{i}') for i, arg, var in inputs)
    if outputs:
        code += [f'    {success} = (uint16)(result == E_OK);', '    if (result == E_OK) {']
        code.extend('        ' + copy_value(types, arg.type_name, var, f'*arg_{i}') for i, arg, var in outputs)
        code.append('    }')
    code.append('    if (!sil_m2_quiet) {')
    code.append(f'        printf("%lu ms call {endpoint.name} return status=%u", '
                '(unsigned long)sil_m2_time_ms, (unsigned)result);')
    if outputs:
        code.append('        if (result == E_OK) {')
        for i, arg, var in outputs:
            for leaf in types.leaves(arg.type_name):
                fmt, cast = trace_format(leaf)
                code.append(f'            printf(" {arg.name}{leaf.suffix}.out={fmt}", ({cast}){var}{leaf.suffix});')
        code.append('        }')
    code += ["        putchar('\\n');", '    }', '    return result;', '}']


def assumption_metadata(model):
    """Describe, in manifest order, what a replay assumes unless its scenario supplies the columns."""
    entries = []
    for signal in model.signals:
        if not signal.writer:
            fields = [[f'set.{signal.name}{suffix}', f'{signal.name}{suffix}', value_text(value)]
                      for suffix, value in value_leaves(signal.value)]
            entries.append({'kind': 'input', 'name': signal.name, 'unconnected': signal.unconnected,
                            'value': value_text(signal.value), 'fields': fields})
    for service in model.services:
        if not service.server and (service.unconnected or service.default):
            fields = []
            if service.default:
                fields.append([f'status.{service.name}', 'status', str(service.default.status)])
                fields.extend([f'out.{service.name}.{name}{suffix}', f'out.{name}{suffix}', value_text(value)]
                              for name, output in service.default.outputs
                              for suffix, value in value_leaves(output))
            entries.append({'kind': 'operation', 'name': service.name, 'unconnected': service.unconnected,
                            'automatic': service.automatic, 'offered_by': list(service.offered_by), 'fields': fields})
    for component in model.components:
        for irv in component.irvs:
            if {kind for _, kind, _ in irv.accesses} == {'read'}:
                entries.append({'kind': 'irv', 'name': f'{component.instance}.{irv.name}', 'unconnected': False,
                                'value': value_text(irv.value), 'fields': []})
    return entries


def stub_inputs(model):
    """What a log scenario can set of the services without a server: [name, details] like the external inputs.

    The name joins service and argument, as that of a signal joins port and element; "return" is the returned status.
    """
    result = []
    for service in model.services:
        if service.server:
            continue
        default = service.default
        values = dict(default.outputs) if default else {}
        result.append([f'{service.name}_return', {
            'column': f'status.{service.name}', 'type': 'uint8', 'writer': False, 'scaling': None,
            'initial': default.status if default else 0}])
        for argument in service.clients[0].arguments:
            if argument.direction == 'in':
                continue
            scalar = not model.types.aggregate(argument.type_name)
            leaf = next(model.types.leaves(argument.type_name))
            result.append([f'{service.name}_{argument.name}', {
                'column': f'out.{service.name}.{argument.name}', 'writer': False,
                'type': TYPE_NAMES[leaf.width, leaf.limit, leaf.minimum] if scalar else None,
                'scaling': recorded_scaling(service.scaling.get(argument.name)),
                'initial': values.get(argument.name, model.types.value(argument.type_name)) if scalar else None}])
    return result


def composition_description(model, signals, irvs):
    """Who writes, reads and calls what, and when; a result carries it for its reader."""
    services = [{'name': service.name, 'server': service.server.instance if service.server else None,
                 'clients': [{'instance': client.instance, 'endpoint': client.name,
                              'arguments': [{'name': argument.name, 'direction': argument.direction,
                                             'type': argument.type_name} for argument in client.arguments]}
                             for client in service.clients]}
                for service in model.services]
    return {'components': [component.instance for component in model.components], 'signals': signals, 'irvs': irvs,
            'services': services,
            'schedule': [{'instance': event.instance, 'name': event.name, 'period': event.period,
                          'offset': event.offset} for event in model.events]}


def generate_typed(model, include_dirs=(), debug=False):
    types = model.types
    headers = {**STANDARD_HEADERS, 'Rte_Type.h': rte_type_header(types.declarations, model.constants)}
    # System headers come first, so that no enumeration constant of Rte_Type.h can change them.
    code = ['#include <float.h>', '#include <math.h>', '#include <stdio.h>', '#include <stdlib.h>',
            '#include <string.h>', '#include "Rte_Type.h"']
    fields, groups, component_headers, symbols = {}, [], {}, {}
    symbol_index = 0
    shared, unresolved = {}, []
    # The endpoints of the read calls that the code of their component never mentions.
    unread = set()

    def support(sources, folders, directory, foreign, *generated):
        """Supply the memory maps of one group and collect the includes that nothing provides."""
        reached = follow(sources, [*folders, *include_dirs],
                         generated={*STANDARD_HEADERS, 'Rte_Type.h', *generated})
        # Memory sections have no meaning on the host, so a memory map that nobody provides is empty.
        for name in reached.memory_maps:
            headers[f'{directory}/{name}'] = []
        if foreign:
            unresolved.extend(reached.unresolved)
        return reached.files

    def declare(instance, name, form):
        """Give one component name its own symbol; form spells the prototype of that symbol."""
        nonlocal symbol_index
        symbol = f'sil_m2_symbol_{symbol_index}'
        symbol_index += 1
        prototype = form(symbol) + ';'
        component_headers[instance].extend([prototype, f'#define {name} {symbol}'])
        code.append(prototype)
        return symbol

    for index, component in enumerate(model.components):
        directory = f'components/{index}'
        groups.append(SourceGroup(component.sources, directory, component.includes, component.foreign,
                                  component.instance))
        header = ['#pragma once', '#include "Rte_Type.h"']
        headers[f'{directory}/{component.header}'] = component_headers[component.instance] = header
        files = support(component.sources, component.includes, directory, component.foreign, component.header)
        # An interface may have many elements of which the component uses a few.
        used = used_names(files, 'Rte_Read_')
        if used is not None:
            unread.update(endpoint.name for endpoint in component.endpoints
                          if endpoint.kind == 'read' and endpoint.c_name not in used)
        for source in component.shared:
            shared.setdefault(source.parent, {})[source] = None
        for endpoint in component.endpoints:
            symbols[endpoint.name] = declare(endpoint.instance, endpoint.c_name,
                                             lambda symbol: signature(symbol, endpoint.arguments, types))

    # A shared utility is compiled once, however many components need it.
    for index, (folder, sources) in enumerate(shared.items()):
        directory = f'shared/{index}'
        groups.append(SourceGroup(sorted(sources), directory, (folder,), True, str(folder)))
        support(sorted(sources), (folder,), directory, True)
    # A component owns the shared folders that it takes files from or includes.
    positions = {folder: len(model.components) + index for index, folder in enumerate(shared)}
    for index, component in enumerate(model.components):
        own = {positions[folder] for folder in (*(source.parent for source in component.shared), *component.includes)
               if folder in positions}
        groups[index] = replace(groups[index], shared=tuple(sorted(own)))
    check(not unresolved, '\n'.join(dict.fromkeys(f'{file}:{line}: Unresolved include "{name}"'
                                                  for file, line, name in unresolved)))

    recording, signals, described = Recording(), [], []
    for index, signal in enumerate(model.signals):
        var = f'sil_m2_cell_{index}'
        code.append(f'static {signal.type_name} {var} = {signal.initializer};')
        add_projection(fields, f'expect.{signal.name}', var, signal.type_name, types)
        scaling = recorded_scaling(signal.scaling)
        scalar = not types.aggregate(signal.type_name)
        leaf = next(types.leaves(signal.type_name))
        signals.append([signal.name, {'type': TYPE_NAMES[leaf.width, leaf.limit, leaf.minimum] if scalar else None,
                                      'writer': signal.writer is not None, 'scaling': scaling,
                                      'initial': signal.value if scalar else None}])
        first = len(recording.columns)
        recording.add('signal', signal.name, None, 'output' if signal.writer else 'input', var, signal.type_name,
                      types, scaling=scaling)
        described.append({'name': signal.name, 'type': signal.type_name,
                          'writer': signal.writer.instance if signal.writer else None,
                          'readers': [reader.instance for reader in signal.readers],
                          'unread': [reader.instance for reader in signal.readers if reader.name in unread],
                          'columns': [column['name'] for column in recording.columns[first:]]})
        if signal.writer:
            writer = signal.writer
            source = '*arg_0' if types.aggregate(signal.type_name) else 'arg_0'
            body = copy_value(types, signal.type_name, var, source)
            code.append(signature(symbols[writer.name], writer.arguments, types) + f' {{ {body} return E_OK; }}')
        else:
            add_projection(fields, f'set.{signal.name}', var, signal.type_name, types)
        for reader in signal.readers:
            body = copy_value(types, signal.type_name, '*arg_0', var)
            code.append(signature(symbols[reader.name], reader.arguments, types) + f' {{ {body} return E_OK; }}')

    # Inter-runnable variables are recorded for a result only, never for a baseline.
    irvs = [(component.instance, irv) for component in model.components for irv in component.irvs]
    irv_recording, described_irvs, irv_symbols = Recording(), [], []
    for index, (instance, irv) in enumerate(irvs):
        var = f'sil_m2_irv_{index}'
        irv_recording.add('irv', f'{instance}.{irv.name}', None, 'irv', var, irv.type_name, types)
        described_irvs.append({'instance': instance, 'name': irv.name, 'column': f'{instance}.{irv.name}'})
        code.append(f'static {irv.type_name} {var} = {irv.initializer};')
        check(f'expect.irv.{instance}.{irv.name}' not in fields, f'Ambiguous field expect.irv.{instance}.{irv.name}')
        add_projection(fields, f'expect.irv.{instance}.{irv.name}', var, irv.type_name, types)
        reads, writes = [], []
        irv_symbols.append((instance, irv.name, reads, writes))
        for _, kind, api in irv.accesses:
            if kind == 'read':
                symbol = declare(instance, api, lambda symbol: f'{irv.type_name} {symbol}(void)')
                code.append(f'{irv.type_name} {symbol}(void) {{ return {var}; }}')
                reads.append(symbol)
            else:
                symbol = declare(instance, api, lambda symbol: f'void {symbol}({irv.type_name} arg_0)')
                code.append(f'void {symbol}({irv.type_name} arg_0) {{ {var} = arg_0; }}')
                writes.append(symbol)

    resets, call_index = [], 0
    if model.services:
        code += ['static uint32_t sil_m2_time_ms;', 'static int sil_m2_quiet;']
    for index, service in enumerate(model.services):
        if service.server:
            target = symbols[service.server.name]
        else:
            # A default response initializes the stub, so its scenario columns become optional.
            default = service.default
            values = dict(default.outputs) if default else {}
            status = f'sil_m2_stub_{index}_status'
            code.append(f'static uint16 {status};' if default is None else f'static uint16 {status} = {default.status};')
            fields[f'status.{service.name}'] = ReplayField(status, 255, default is None)
            recording.add('stub', f'status.{service.name}', None, 'input', status, 'uint16', types)
            responses = {}
            for i, arg in enumerate(service.clients[0].arguments):
                if arg.direction != 'in':
                    var = f'sil_m2_stub_{index}_out_{i}'
                    initial = '' if default is None else f' = {types.initializer(arg.type_name, values[arg.name])}'
                    code.append(f'static {arg.type_name} {var}{initial};')
                    add_projection(fields, f'out.{service.name}.{arg.name}', var, arg.type_name, types,
                                   required=default is None)
                    recording.add('stub', f'out.{service.name}.{arg.name}', None, 'input', var, arg.type_name, types,
                                  scaling=recorded_scaling(service.scaling.get(arg.name)))
                    responses[i] = var
            target = (status, responses)
        for client in service.clients:
            emit_call(client, symbols[client.name], target, types, fields, code, resets, call_index, recording,
                      service.scaling)
            call_index += 1

    before_dispatch = None
    if call_index:
        before_dispatch = 'sil_m2_begin_tick'
        code += [f'static void {before_dispatch}(uint32_t time_ms, int quiet) {{', '    sil_m2_time_ms = time_ms;',
                 '    sil_m2_quiet = quiet;', *resets, '}']
    events = [Event(declare(event.instance, event.name, lambda symbol: f'void {symbol}(void)'), event.period,
                    event.offset) for event in model.events]
    description = {'signals': signals, 'stubs': stub_inputs(model), 'columns': recording.columns, 'irv_columns': irv_recording.columns,
                   'schedule': [[event.instance, event.name, event.period, event.offset] for event in model.events],
                   'description': composition_description(model, described, described_irvs)}
    targets = []
    if debug:
        accesses = {}
        targets = debug_targets(model, accesses, symbols, irv_symbols)
        instrument(component_headers.values(), accesses)
        code.extend(RUNTIME.splitlines())
    return ProjectCode(headers, code, fields, groups, events, before_dispatch, assumption_metadata(model),
                       description, recording.storage + irv_recording.storage, debug=targets)


def generate_composition(cfg, path, include_dirs=(), debug=False):
    """include_dirs are the folders that extra compiler arguments add to the include path."""
    return generate_typed(parse_composition(cfg, path), include_dirs, debug)
