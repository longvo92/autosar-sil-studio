"""Typed composition IR shared by JSON and the ARXML adapter."""
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
import re

from sil_contract import check, identifier, integer, keys, mapping, number, source_paths
from sil_folders import folder_in
from sil_headers import FIXED_CONSTANTS
from sil_types import AUTOMATIC, RESERVED_NAMES, Types, DEFAULT_INITIALIZER


DECIMAL = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?')


@dataclass(frozen=True)
class Argument:
    name: str
    direction: str
    type_name: str


@dataclass(frozen=True)
class Endpoint:
    name: str
    instance: str
    kind: str
    c_name: str
    arguments: tuple[Argument, ...]


@dataclass(frozen=True)
class Irv:
    """One explicit inter-runnable variable: a single cell per component instance."""

    name: str
    type_name: str
    initializer: str
    value: object
    # (runnable, 'read' or 'write', API name) in manifest order.
    accesses: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Component:
    instance: str
    sources: list[Path]
    header: str
    endpoints: tuple[Endpoint, ...]
    irvs: tuple[Irv, ...] = ()
    # Folders of generated code and the shared utility files it needs; foreign marks such code.
    includes: tuple[Path, ...] = ()
    shared: tuple[Path, ...] = ()
    foreign: bool = False


@dataclass(frozen=True)
class Signal:
    name: str
    type_name: str
    initializer: str
    writer: Endpoint | None
    readers: tuple[Endpoint, ...]
    value: object
    unconnected: bool = False
    # physical = (n0 + n1 * raw) / d0 as the decimal texts (n0, n1, d0), None if physical equals raw, or
    # 'unsupported'. Only a log scenario converts physical values.
    scaling: object = None


@dataclass(frozen=True)
class Response:
    """Constant answer of a service that has no server."""

    status: int
    outputs: tuple[tuple[str, object], ...]


@dataclass(frozen=True)
class Service:
    name: str
    clients: tuple[Endpoint, ...]
    server: Endpoint | None
    default: Response | None = None
    unconnected: bool = False
    # The response is AUTOMATIC: nobody gave it, so a run has to say that it is made up.
    automatic: bool = False
    # Output argument: how the physical value follows from the raw one, as for a signal.
    scaling: dict = field(default_factory=dict)
    # Ports of the composition with the same interface as an unconnected service; a connector may be missing.
    offered_by: tuple[str, ...] = ()


@dataclass(frozen=True)
class ScheduledRunnable:
    instance: str
    name: str
    order: int
    period: int | None = None
    offset: int = 0


@dataclass(frozen=True)
class Composition:
    types: Types
    components: tuple[Component, ...]
    signals: tuple[Signal, ...]
    services: tuple[Service, ...]
    events: tuple[ScheduledRunnable, ...]
    # Enumeration constants as (name, value).
    constants: tuple[tuple[str, int], ...] = ()


def parse_constants(spec, types):
    result = []
    for name, value in mapping(spec).items():
        identifier(name)
        check(not name.startswith(('sil_', 'Rte_')) and name not in types.definitions
              and name not in ('Std_ReturnType', 'main'), f'Reserved constant name {name}')
        value = integer(value, -2147483648, 4294967295)
        check(FIXED_CONSTANTS.get(name, value) == value, f'Conflicting value {value} of standard constant {name}')
        result.append((name, value))
    return tuple(result)


def member_name(name):
    parts = name.split('.')
    check(len(parts) == 2, f'Expected port.member: {name}')
    return '.'.join(identifier(part) for part in parts)


def parse_arguments(spec, types):
    check(isinstance(spec, list), 'Invalid operation arguments')
    result = []
    for arg in spec:
        check(isinstance(arg, list) and len(arg) in (2, 3), f'Invalid operation argument {arg}')
        name, direction = arg[:2]
        check(direction in ('in', 'out', 'inout'), f'Unsupported argument direction {direction}')
        type_name = arg[2] if len(arg) == 3 else 'uint16'
        types.resolve(type_name, set())
        result.append(Argument(identifier(name), direction, type_name))
    check(len({a.name for a in result}) == len(result), 'Duplicate operation argument')
    return tuple(result)


def unconnected_flag(name, spec, provider):
    """Return the optional marker of an entry whose provider port is not connected."""
    if 'unconnected' not in spec:
        return False
    check(isinstance(spec['unconnected'], bool), f'Invalid unconnected flag for {name}')
    check(provider not in spec, f'Unconnected entry {name} has a {provider}')
    return spec['unconnected']


def parse_scaling(name, spec, type_name, types):
    if spec is None or spec == 'unsupported':
        return spec
    check(not types.aggregate(type_name), f'Scaling of aggregate signal {name}')
    check(isinstance(spec, dict), f'Invalid scaling of signal {name}')
    keys(spec, ('numerator', 'denominator'))
    check(isinstance(spec['numerator'], list) and len(spec['numerator']) == 2, f'Invalid scaling of signal {name}')
    texts = (*spec['numerator'], spec['denominator'])
    check(all(isinstance(text, str) and DECIMAL.fullmatch(text) for text in texts) and Decimal(texts[1])
          and Decimal(texts[2]), f'Invalid scaling of signal {name}')
    return texts


def parse_response(name, spec, arguments, types):
    if spec == AUTOMATIC:
        return Response(0, tuple((argument.name, types.value(argument.type_name))
                                 for argument in arguments if argument.direction != 'in'))
    keys(spec, ('status',), ('out',))
    outputs = [argument for argument in arguments if argument.direction != 'in']
    values = mapping(spec.get('out', {}))
    check(set(values) == {argument.name for argument in outputs},
          f'Default response of {name} must give every OUT and INOUT argument')
    return Response(number(spec['status'], 255),
                    tuple((argument.name, types.value(argument.type_name, values[argument.name]))
                          for argument in outputs))


def parse_composition(cfg, path):
    keys(cfg, ('components', 'signals', 'services', 'schedule'), ('scenario', 'types', 'constants', 'root'))
    base = path.parent
    if 'root' in cfg:
        check(isinstance(cfg['root'], str) and (path.parent / cfg['root']).is_dir(), f'Invalid root folder {cfg["root"]}')
        base = (path.parent / cfg['root']).resolve()
    types = Types(cfg.get('types', {}))
    constants = parse_constants(cfg.get('constants', {}), types)
    constant_names = {name for name, _ in constants}
    components, endpoints, aliases = [], {}, {}

    def declare(instance, name):
        identifier(name)
        check(not name.startswith(('sil_m2_', 'sil_replay_')) and name not in types.definitions
              and name not in constant_names and name not in (*RESERVED_NAMES, 'main'),
              f'Reserved C symbol {instance}.{name}')
        check(name not in aliases[instance], f'Ambiguous symbol {instance}.{name}')
        aliases[instance].add(name)

    for instance, spec in mapping(cfg['components']).items():
        identifier(instance)
        keys(spec, ('sources',), ('header', 'sr', 'cs', 'irv', 'includes', 'shared_sources'))
        header = spec.get('header', 'Rte.h')
        check(isinstance(header, str) and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*\.h', header)
              and header.lower() != 'rte_type.h', f'Invalid component header {header}')
        files = source_paths(path, spec['sources'], base)
        check(isinstance(spec.get('includes', []), list), f'Invalid include folders of {instance}')
        includes = tuple(folder_in(base.resolve(), name, 'include folder') for name in spec.get('includes', []))
        shared = tuple(source_paths(path, spec['shared_sources'], base)) if 'shared_sources' in spec else ()
        check(not set(files) & set(shared), f'Source of {instance} listed twice')
        for folder in dict.fromkeys([*(source.parent for source in (*files, *shared)), *includes]):
            for filename in (header, 'Rte_Type.h'):
                check(not (folder / filename).exists(), f'Generated header shadowed by {folder / filename}')
        aliases[instance] = set()
        component_endpoints = []
        for member, port in mapping(spec.get('sr', {})).items():
            name = f'{instance}.{member_name(member)}'
            keys(port, ('direction', 'api'), ('type',))
            kind, api = port['direction'], identifier(port['api'])
            check(kind in ('read', 'write') and api.startswith(f'Rte_{kind.title()}_'),
                  f'Unsupported S/R endpoint {name}')
            type_name = port.get('type', 'uint16')
            types.resolve(type_name, set())
            args = (Argument('value', 'in' if kind == 'write' else 'out', type_name),)
            declare(instance, api)
            endpoint = Endpoint(name, instance, kind, api, args)
            endpoints[name] = endpoint
            component_endpoints.append(endpoint)
        for member, operation in mapping(spec.get('cs', {})).items():
            name = f'{instance}.{member_name(member)}'
            check(name not in endpoints, f'Ambiguous endpoint {name}')
            keys(operation, ('arguments',), ('api', 'server'))
            check(('api' in operation) != ('server' in operation), f'Ambiguous operation {name}')
            args = parse_arguments(operation['arguments'], types)
            kind = 'call' if 'api' in operation else 'server'
            api = identifier(operation['api' if kind == 'call' else 'server'])
            check(kind != 'call' or api.startswith('Rte_Call_'), f'Unsupported C/S endpoint {name}')
            declare(instance, api)
            endpoint = Endpoint(name, instance, kind, api, args)
            endpoints[name] = endpoint
            component_endpoints.append(endpoint)
        irvs = []
        for name, irv in mapping(spec.get('irv', {})).items():
            identifier(name)
            label = f'{instance}.{name}'
            keys(irv, ('access',), ('type', 'initial'))
            type_name = irv.get('type', 'uint16')
            types.resolve(type_name, set())
            check(not types.aggregate(type_name), f'Aggregate inter-runnable variable {label}')
            check(isinstance(irv['access'], list), f'Invalid access list of {label}')
            accesses = []
            for access in irv['access']:
                check(isinstance(access, list) and len(access) == 2 and access[1] in ('read', 'write'),
                      f'Invalid access {access} of {label}')
                runnable, kind = access
                api = f'Rte_Irv{kind.title()}_{identifier(runnable)}_{name}'
                check((runnable, kind, api) not in accesses, f'Duplicate {kind} access of {label} by {runnable}')
                declare(instance, api)
                accesses.append((runnable, kind, api))
            initial = irv.get('initial', DEFAULT_INITIALIZER)
            irvs.append(Irv(name, type_name, types.initializer(type_name, initial), types.value(type_name, initial),
                            tuple(accesses)))
        components.append(Component(instance, files, header, tuple(component_endpoints), tuple(irvs), includes, shared,
                                    'includes' in spec or bool(shared)))
    check(components, 'Missing components')

    used = set()

    def connect(name, kind):
        check(isinstance(name, str) and name in endpoints, f'Unresolved endpoint {name}')
        endpoint = endpoints[name]
        check(endpoint.kind == kind, f'Connector direction mismatch {name}: expected {kind}')
        check(name not in used, f'Ambiguous connector for {name}')
        used.add(name)
        return endpoint

    signals = []
    for name, signal in mapping(cfg['signals']).items():
        identifier(name)
        keys(signal, ('readers',), ('writer', 'initial', 'unconnected', 'scaling'))
        check(isinstance(signal['readers'], list) and (signal['readers'] or 'writer' in signal), f'Empty signal {name}')
        writer = connect(signal['writer'], 'write') if 'writer' in signal else None
        readers = tuple(connect(reader, 'read') for reader in signal['readers'])
        linked = (*readers, writer) if writer else readers
        type_name = linked[0].arguments[0].type_name
        check(all(endpoint.arguments[0].type_name == type_name for endpoint in linked),
              f'Signal type mismatch for {name}')
        initial = signal.get('initial', DEFAULT_INITIALIZER)
        signals.append(Signal(name, type_name, types.initializer(type_name, initial), writer, readers,
                              types.value(type_name, initial), unconnected_flag(name, signal, 'writer'),
                              parse_scaling(name, signal.get('scaling'), type_name, types)))

    services = []
    for name, service in mapping(cfg['services']).items():
        identifier(name)
        keys(service, ('clients',), ('server', 'default', 'unconnected', 'scaling', 'offered_by'))
        check(isinstance(service['clients'], list) and service['clients'], f'Missing clients for {name}')
        clients = tuple(connect(client, 'call') for client in service['clients'])
        server = connect(service['server'], 'server') if 'server' in service else None
        linked = (*clients, server) if server else clients
        check(all(endpoint.arguments == clients[0].arguments for endpoint in linked), f'Operation signature mismatch for {name}')
        default = None
        if 'default' in service:
            check(server is None, f'Default response for a service with a server {name}')
            default = parse_response(name, service['default'], clients[0].arguments, types)
        scaling = mapping(service.get('scaling', {}))
        outputs = {argument.name: argument.type_name for argument in clients[0].arguments if argument.direction != 'in'}
        check(set(scaling) <= set(outputs) and not (scaling and server),
              f'Scaling of service {name} needs output arguments of a service without a server')
        unconnected = unconnected_flag(name, service, 'server')
        offers = service.get('offered_by', [])
        check(isinstance(offers, list) and all(isinstance(port, str) for port in offers) and (unconnected or not offers),
              f'Invalid offered_by of service {name}')
        services.append(Service(name, clients, server, default, unconnected,
                                service.get('default') == AUTOMATIC,
                                {argument: parse_scaling(f'{name}.{argument}', value, outputs[argument], types)
                                 for argument, value in scaling.items()}, tuple(offers)))
    check(used == endpoints.keys(), f'Unresolved endpoints: {", ".join(sorted(endpoints.keys() - used))}')

    ordered = {}
    check(isinstance(cfg['schedule'], list), 'Invalid schedule')
    for event in cfg['schedule']:
        keys(event, ('instance', 'runnable', 'event', 'order'), ('period_ms', 'offset_ms'))
        instance, kind = event['instance'], event['event']
        check(instance in aliases, f'Unresolved scheduled instance {instance}')
        order = number(event['order'], 2147483647)
        check(order not in ordered, f'Duplicate schedule order {order}')
        declare(instance, event['runnable'])
        if kind == 'init':
            check('period_ms' not in event and 'offset_ms' not in event, 'Invalid init event')
            ordered[order] = ScheduledRunnable(instance, event['runnable'], order)
        else:
            check(kind == 'periodic' and 'period_ms' in event, f'Unsupported event {kind}')
            period = number(event['period_ms'], 2147483647)
            check(period, 'Invalid period')
            offset = number(event.get('offset_ms', 0), 2147483647)
            ordered[order] = ScheduledRunnable(instance, event['runnable'], order, period, offset)
    events = tuple(ordered[order] for order in sorted(ordered))
    check(events, 'Missing schedule')
    periodic_seen = False
    for event in events:
        check(event.period is not None or not periodic_seen, 'Init events must precede periodic events in schedule order')
        periodic_seen |= event.period is not None
    return Composition(types, tuple(components), tuple(signals), tuple(services), events, constants)
