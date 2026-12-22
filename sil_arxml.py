"""Import a bounded AUTOSAR Classic ARXML subset into the composition manifest."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from xml.parsers import expat

from sil_contract import check, float32_number, identifier, keys, mapping, number


AUTOSAR_NS = 'http://autosar.org/schema/r4.0'
LEAF_TYPES = ('APPLICATION-SW-COMPONENT-TYPE', 'SERVICE-SW-COMPONENT-TYPE', 'SENSOR-ACTUATOR-SW-COMPONENT-TYPE')
COMPOSITION = 'COMPOSITION-SW-COMPONENT-TYPE'
PORT_TYPES = ('P-PORT-PROTOTYPE', 'R-PORT-PROTOTYPE')
INTERFACES = ('SENDER-RECEIVER-INTERFACE', 'CLIENT-SERVER-INTERFACE')


class ArxmlError(ValueError):
    pass


@dataclass(eq=False)
class Node:
    tag: str
    attrs: dict
    file: Path
    line: int
    children: list = field(default_factory=list)
    content: str = ''
    path: str = ''

    def fail(self, message):
        raise ArxmlError(f'{self.file}:{self.line}: {message}' + (f' ({self.path})' if self.path else ''))

    def one(self, tag, required=True):
        nodes = [child for child in self.children if child.tag == tag]
        if len(nodes) > 1 or (required and not nodes):
            self.fail(f'Expected one {tag}')
        return nodes[0] if nodes else None

    def text(self, tag=None):
        node = self.one(tag) if tag else self
        return node.content.strip()

    def items(self, container):
        node = self.one(container, required=False)
        return node.children if node else []

    def descendants(self, tag=None):
        for child in self.children:
            if tag is None or child.tag == tag:
                yield child
            yield from child.descendants(tag)

    @property
    def name(self):
        return self.text('SHORT-NAME')


def read_xml(path):
    parser = expat.ParserCreate(namespace_separator=' ')
    stack, roots = [], []

    def start(name, attrs):
        namespace, _, tag = name.rpartition(' ')
        if namespace != AUTOSAR_NS:
            raise ArxmlError(f'{path}:{parser.CurrentLineNumber}: Unsupported XML namespace {namespace}')
        node = Node(tag, attrs, path, parser.CurrentLineNumber)
        (stack[-1].children if stack else roots).append(node)
        stack.append(node)

    def text(value):
        if stack:
            stack[-1].content += value

    def reject_dtd(*_):
        raise ArxmlError(f'{path}:{parser.CurrentLineNumber}: DTD is unsupported')

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _: stack.pop()
    parser.CharacterDataHandler = text
    parser.StartDoctypeDeclHandler = reject_dtd
    try:
        with path.open('rb') as stream:
            parser.ParseFile(stream)
    except expat.ExpatError as exc:
        raise ArxmlError(f'{path}:{exc.lineno}: {exc}') from exc
    if not roots or roots[0].tag != 'AUTOSAR':
        raise ArxmlError(f'{path}:1: Expected AUTOSAR root')
    return roots[0]


class Index:
    def __init__(self, files):
        self.nodes = {}
        self.roots = [read_xml(file) for file in files]
        for root in self.roots:
            self.add(root, '')

    def add(self, node, parent):
        short = node.one('SHORT-NAME', required=False)
        if short:
            try:
                name = identifier(short.text())
            except ValueError as exc:
                short.fail(str(exc))
            parent = f'{parent}/{name}'
            node.path = parent
            previous = self.nodes.get(parent)
            if previous and not (node.tag == previous.tag == 'AR-PACKAGE'):
                node.fail(f'Duplicate AUTOSAR path {parent}')
            self.nodes[parent] = node
        for child in node.children:
            self.add(child, parent)

    def resolve(self, ref, tags):
        target = self.nodes.get(ref.text())
        if target is None:
            ref.fail(f'Unresolved reference {ref.text()}')
        if target.tag not in tags or ('DEST' in ref.attrs and ref.attrs['DEST'] != target.tag):
            ref.fail(f'Reference type mismatch for {ref.text()}: expected {", ".join(tags)}')
        return target


class ImplementationTypes:
    def __init__(self, index):
        self.index = index
        self.definitions, self.owners, self.active, self.resolved = {}, {}, set(), {}
        self.maps = {}
        for root in index.roots:
            for entry in root.descendants('DATA-TYPE-MAP'):
                app = entry.one('APPLICATION-DATA-TYPE-REF')
                impl = entry.one('IMPLEMENTATION-DATA-TYPE-REF')
                self.maps.setdefault(app.text(), []).append(impl)

    def reference(self, ref):
        node = self.index.resolve(ref, ('IMPLEMENTATION-DATA-TYPE', 'APPLICATION-PRIMITIVE-DATA-TYPE',
                                       'APPLICATION-ARRAY-DATA-TYPE', 'APPLICATION-RECORD-DATA-TYPE'))
        if node.tag != 'IMPLEMENTATION-DATA-TYPE':
            references = self.maps.get(node.path, [])
            if len({r.text() for r in references}) != 1:
                ref.fail(f'Missing or ambiguous implementation mapping for {node.path}')
            node = self.index.resolve(references[0], ('IMPLEMENTATION-DATA-TYPE',))
        return self.implementation(node)

    def scalar(self, node):
        refs = list(node.descendants('BASE-TYPE-REF'))
        if len(refs) != 1:
            node.fail('Expected a single SW base type reference')
        base = self.index.resolve(refs[0], ('SW-BASE-TYPE',))
        size, encoding = base.text('BASE-TYPE-SIZE'), base.text('BASE-TYPE-ENCODING')
        result = {('8', 'NONE'): 'uint8', ('16', 'NONE'): 'uint16', ('8', 'BOOLEAN'): 'boolean',
                  ('32', 'IEEE754'): 'float32'}.get((size, encoding))
        if result is None:
            base.fail(f'Unsupported SW base type {size}/{encoding}')
        return result

    def element_type(self, node):
        refs = list(node.descendants('IMPLEMENTATION-DATA-TYPE-REF'))
        category = node.text('CATEGORY')
        if len(refs) == 1 and category == 'TYPE_REFERENCE':
            return self.reference(refs[0])
        if not refs and category == 'VALUE':
            return self.scalar(node)
        node.fail('Unsupported or ambiguous implementation type element')

    def implementation(self, node):
        if node.path in self.resolved:
            return self.resolved[node.path]
        if node.path in self.active:
            node.fail('Cyclic implementation type')
        self.active.add(node.path)
        name, category = node.name, node.text('CATEGORY')
        if category == 'VALUE':
            spec = {'kind': 'alias', 'target': self.scalar(node)}
        elif category == 'TYPE_REFERENCE':
            spec = {'kind': 'alias', 'target': self.element_type(node)}
        elif category == 'ARRAY':
            elements = node.items('SUB-ELEMENTS')
            if len(elements) != 1 or elements[0].tag != 'IMPLEMENTATION-DATA-TYPE-ELEMENT':
                node.fail('Expected one fixed array element')
            element = elements[0]
            semantics = element.one('ARRAY-SIZE-SEMANTICS', required=False)
            if semantics and semantics.text() != 'FIXED-SIZE':
                semantics.fail('Variable-size arrays are unsupported')
            try:
                size = number(element.text('ARRAY-SIZE'), 65535)
            except ValueError as exc:
                element.fail(str(exc))
            if not size:
                element.fail('Empty array')
            spec = {'kind': 'array', 'element': self.element_type(element), 'length': size}
        elif category == 'STRUCTURE':
            elements = node.items('SUB-ELEMENTS')
            if not elements or any(element.tag != 'IMPLEMENTATION-DATA-TYPE-ELEMENT' for element in elements):
                node.fail('Unsupported record elements')
            if len({element.name for element in elements}) != len(elements):
                node.fail('Duplicate record element')
            spec = {'kind': 'record', 'fields': [[element.name, self.element_type(element)] for element in elements]}
        else:
            node.fail(f'Unsupported implementation type category {category}')
        if name in ('uint8', 'uint16', 'boolean', 'float32'):
            if spec != {'kind': 'alias', 'target': name}:
                node.fail(f'Conflicting built-in type {name}')
        else:
            if name in self.owners and self.owners[name] != node.path:
                node.fail(f'Ambiguous C type name {name}')
            self.owners[name] = node.path
            self.definitions[name] = spec
        self.resolved[node.path] = name
        self.active.remove(node.path)
        return name


@dataclass(frozen=True)
class Port:
    scope: tuple
    node: Node
    interface: Node

    @property
    def key(self):
        return self.scope, self.node.path

    @property
    def provided(self):
        return self.node.tag == 'P-PORT-PROTOTYPE'

    @property
    def instance(self):
        return '__'.join(self.scope)

    def endpoint(self, member):
        return f'{self.instance}.{self.node.name}.{member.name}'


def unsupported_modes(node):
    unsupported = {'PR-PORT-PROTOTYPE', 'QUEUED-RECEIVER-COM-SPEC', 'QUEUED-SENDER-COM-SPEC',
                   'DATA-READ-ACCESSS', 'DATA-WRITE-ACCESSS', 'DATA-READ-ACCESS', 'DATA-WRITE-ACCESS',
                   'DATA-RECEIVE-POINT-BY-VALUES',
                   'ASYNCHRONOUS-SERVER-CALL-POINT', 'ASYNCHRONOUS-SERVER-CALL-RESULT-POINT',
                   'PER-INSTANCE-MEMORY', 'AR-TYPED-PER-INSTANCE-MEMORY'}
    for child in node.descendants():
        if child.tag in unsupported or ('PER-INSTANCE-MEMORY' in child.tag and child.children):
            child.fail(f'Unsupported feature {child.tag}')
        if child.tag in ('IS-QUEUED', 'SW-IMPL-POLICY') and child.text().upper() in ('TRUE', 'QUEUED'):
            child.fail(f'Unsupported queued communication {child.tag}')


class Importer:
    def __init__(self, index, config, path):
        self.index, self.config, self.path = index, config, path
        self.types = ImplementationTypes(index)
        self.ports, self.parents, self.instances, self.leaves = {}, {}, {}, {}
        self.members_cache = {}
        self.manifest = {'components': {}, 'signals': {}, 'services': {}, 'schedule': []}

    def find(self, key):
        while self.parents[key] != key:
            self.parents[key] = self.parents[self.parents[key]]
            key = self.parents[key]
        return key

    def link(self, first, second, connector, delegation=False):
        if first.interface is not second.interface:
            connector.fail('Connector interface mismatch')
        if (first.provided == second.provided) != delegation:
            connector.fail('Connector direction mismatch')
        first_root, second_root = self.find(first.key), self.find(second.key)
        if first_root == second_root:
            connector.fail('Duplicate or cyclic connector')
        self.parents[second_root] = first_root

    def port(self, scope, ref):
        node = self.index.resolve(ref, PORT_TYPES)
        port = self.ports.get((scope, node.path))
        if port is None:
            ref.fail('Port does not belong to referenced component instance')
        return port

    def iref(self, scope, children, iref, provided):
        component = self.index.resolve(iref.one('CONTEXT-COMPONENT-REF'), ('SW-COMPONENT-PROTOTYPE',))
        if component.path not in children:
            iref.fail('Connector component is outside this composition')
        return self.port(scope + (component.name,), iref.one('TARGET-P-PORT-REF' if provided else 'TARGET-R-PORT-REF'))

    def instantiate(self, component, scope, ancestry):
        if component.path in ancestry:
            component.fail('Cyclic composition instantiation')
        unsupported_modes(component)
        self.instances[scope] = component
        for node in component.items('PORTS'):
            if node.tag not in PORT_TYPES:
                node.fail(f'Unsupported port {node.tag}')
            ref = node.one('PROVIDED-INTERFACE-TREF' if node.tag == PORT_TYPES[0] else 'REQUIRED-INTERFACE-TREF')
            interface = self.index.resolve(ref, INTERFACES)
            unsupported_modes(interface)
            port = Port(scope, node, interface)
            self.ports[port.key] = port
            self.parents[port.key] = port.key
        if component.tag != COMPOSITION:
            name = '__'.join(scope)
            if name in self.leaves:
                component.fail(f'Ambiguous flattened instance name {name}')
            self.leaves[name] = (scope, component)
            return
        children = {}
        for prototype in component.items('COMPONENTS'):
            if prototype.tag != 'SW-COMPONENT-PROTOTYPE':
                prototype.fail(f'Unsupported composition member {prototype.tag}')
            child = self.index.resolve(prototype.one('TYPE-TREF'), (*LEAF_TYPES, COMPOSITION))
            children[prototype.path] = child
            self.instantiate(child, scope + (prototype.name,), (*ancestry, component.path))
        for connector in component.items('CONNECTORS'):
            if connector.tag == 'ASSEMBLY-SW-CONNECTOR':
                provider = self.iref(scope, children, connector.one('PROVIDER-IREF'), True)
                requester = self.iref(scope, children, connector.one('REQUESTER-IREF'), False)
                if not provider.provided or requester.provided:
                    connector.fail('Assembly connector direction mismatch')
                self.link(provider, requester, connector)
            elif connector.tag == 'DELEGATION-SW-CONNECTOR':
                outer = self.port(scope, connector.one('OUTER-PORT-REF'))
                inner_ref = connector.one('INNER-PORT-IREF').one('P-PORT-IN-COMPOSITION-INSTANCE-REF'
                                                                if outer.provided else 'R-PORT-IN-COMPOSITION-INSTANCE-REF')
                inner = self.iref(scope, children, inner_ref, outer.provided)
                self.link(outer, inner, connector, delegation=True)
            else:
                connector.fail(f'Unsupported connector {connector.tag}')

    def members(self, interface):
        if interface.path in self.members_cache:
            return self.members_cache[interface.path]
        result = []
        if interface.tag == INTERFACES[0]:
            for member in interface.items('DATA-ELEMENTS'):
                if member.tag != 'VARIABLE-DATA-PROTOTYPE':
                    member.fail(f'Unsupported data element {member.tag}')
                result.append((member, self.types.reference(member.one('TYPE-TREF'))))
        else:
            for operation in interface.items('OPERATIONS'):
                if operation.tag != 'CLIENT-SERVER-OPERATION':
                    operation.fail(f'Unsupported operation {operation.tag}')
                args = []
                for arg in operation.items('ARGUMENTS'):
                    if arg.tag != 'ARGUMENT-DATA-PROTOTYPE':
                        arg.fail(f'Unsupported operation argument {arg.tag}')
                    direction = arg.text('DIRECTION').lower()
                    if direction not in ('in', 'out', 'inout'):
                        arg.fail(f'Unsupported argument direction {direction}')
                    args.append([arg.name, direction, self.types.reference(arg.one('TYPE-TREF'))])
                result.append((operation, args))
        if not result:
            interface.fail('Empty interface')
        self.members_cache[interface.path] = result
        return result

    def member(self, port, ref):
        member = self.index.resolve(ref, ('VARIABLE-DATA-PROTOTYPE', 'CLIENT-SERVER-OPERATION'))
        if member not in [node for node, _ in self.members(port.interface)]:
            ref.fail('Referenced member does not belong to port interface')
        return member

    def validate_accesses(self, runnable, scope):
        for container, provided in (('DATA-RECEIVE-POINT-BY-ARGUMENTS', False), ('DATA-SEND-POINTS', True)):
            for access in runnable.items(container):
                refs = list(access.descendants('AUTOSAR-VARIABLE-IREF'))
                if len(refs) != 1:
                    access.fail('Unsupported variable access')
                ref = refs[0]
                port = self.port(scope, ref.one('PORT-PROTOTYPE-REF'))
                if port.provided != provided or port.interface.tag != INTERFACES[0]:
                    ref.fail('Invalid explicit S/R access')
                self.member(port, ref.one('TARGET-DATA-PROTOTYPE-REF'))
        for call in runnable.descendants('SYNCHRONOUS-SERVER-CALL-POINT'):
            ref = call.one('OPERATION-IREF')
            port = self.port(scope, ref.one('CONTEXT-R-PORT-REF'))
            if port.provided or port.interface.tag != INTERFACES[1]:
                ref.fail('Invalid synchronous client access')
            self.member(port, ref.one('TARGET-REQUIRED-OPERATION-REF'))

    def behavior(self, component, scope):
        behaviors = component.items('INTERNAL-BEHAVIORS')
        if len(behaviors) != 1 or behaviors[0].tag != 'SWC-INTERNAL-BEHAVIOR':
            component.fail('Expected one SWC internal behavior')
        behavior = behaviors[0]
        runnables = behavior.items('RUNNABLES')
        for runnable in runnables:
            if runnable.tag != 'RUNNABLE-ENTITY':
                runnable.fail(f'Unsupported runnable {runnable.tag}')
            self.validate_accesses(runnable, scope)
        scheduled, servers, triggered = {}, {}, set()
        for event in behavior.items('EVENTS'):
            if event.tag not in ('INIT-EVENT', 'TIMING-EVENT', 'OPERATION-INVOKED-EVENT'):
                event.fail(f'Unsupported runnable event {event.tag}')
            runnable = self.index.resolve(event.one('START-ON-EVENT-REF'), ('RUNNABLE-ENTITY',))
            if runnable not in runnables:
                event.fail('Runnable event references a different component')
            if runnable in triggered:
                event.fail('Multiple triggering events for a runnable are unsupported')
            triggered.add(runnable)
            symbol = runnable.text('SYMBOL')
            try:
                identifier(symbol)
            except ValueError as exc:
                runnable.fail(str(exc))
            if event.tag == 'OPERATION-INVOKED-EVENT':
                ref = event.one('OPERATION-IREF')
                port = self.port(scope, ref.one('CONTEXT-P-PORT-REF'))
                operation = self.member(port, ref.one('TARGET-PROVIDED-OPERATION-REF'))
                if not port.provided or port.interface.tag != INTERFACES[1]:
                    ref.fail('Invalid server event')
                key = port.key, operation.path
                if key in servers:
                    event.fail('Ambiguous operation-invoked event')
                servers[key] = symbol
            elif event.tag == 'INIT-EVENT':
                scheduled[event.name] = ({'runnable': symbol, 'event': 'init'}, event)
            else:
                try:
                    ms = Decimal(event.text('PERIOD')) * 1000
                    if not ms.is_finite() or ms != ms.to_integral_value() or not 0 < ms <= 2147483647:
                        raise ValueError('Expected a positive integer millisecond period')
                except (InvalidOperation, ValueError) as exc:
                    event.fail(str(exc))
                scheduled[event.name] = ({'runnable': symbol, 'event': 'periodic', 'period_ms': int(ms)}, event)
        if set(runnables) != triggered:
            component.fail('Unresolved runnable event')
        return scheduled, servers

    def build_components(self):
        instance_specs = mapping(self.config['instances'])
        if set(instance_specs) != set(self.leaves):
            raise ArxmlError(f'{self.path}: Instance source mapping must match leaf instances {sorted(self.leaves)}')
        pending_events = {}
        for instance, (scope, component) in self.leaves.items():
            sources = instance_specs[instance]
            keys(sources, ('sources',), ('header',))
            scheduled, servers = self.behavior(component, scope)
            pending_events.update({(instance, name): event for name, event in scheduled.items()})
            spec = {**sources, 'sr': {}, 'cs': {}}
            self.manifest['components'][instance] = spec
            used_servers = set()
            for port in self.ports.values():
                if port.scope != scope:
                    continue
                for member, detail in self.members(port.interface):
                    name = f'{port.node.name}.{member.name}'
                    if port.interface.tag == INTERFACES[0]:
                        direction = 'write' if port.provided else 'read'
                        api = f'Rte_{direction.title()}_{port.node.name}_{member.name}'
                        spec['sr'][name] = {'direction': direction, 'api': api, 'type': detail}
                    elif port.provided:
                        key = port.key, member.path
                        if key not in servers:
                            port.node.fail(f'Missing operation-invoked event for {name}')
                        used_servers.add(key)
                        spec['cs'][name] = {'server': servers[key], 'arguments': detail}
                    else:
                        spec['cs'][name] = {'api': f'Rte_Call_{port.node.name}_{member.name}', 'arguments': detail}
            if used_servers != servers.keys():
                component.fail('Unresolved server event')
        check(isinstance(self.config['schedule'], list), 'Invalid ARXML schedule list')
        for entry in self.config['schedule']:
            keys(entry, ('instance', 'event', 'order'), ('offset_ms',))
            key = entry['instance'], entry['event']
            if key not in pending_events:
                raise ArxmlError(f'{self.path}: Unknown or duplicate scheduled event {key}')
            event, node = pending_events.pop(key)
            if 'offset_ms' in entry:
                if event['event'] != 'periodic':
                    node.fail('Init event cannot have an offset')
                event['offset_ms'] = entry['offset_ms']
            self.manifest['schedule'].append({'instance': entry['instance'], **event, 'order': entry['order']})
        if pending_events:
            next(iter(pending_events.values()))[1].fail('Missing explicit schedule order')

    def initial(self, port, member):
        for tag in ('NONQUEUED-SENDER-COM-SPEC', 'NONQUEUED-RECEIVER-COM-SPEC'):
            for spec in port.node.descendants(tag):
                value = spec.one('INIT-VALUE', required=False)
                if value is None:
                    continue
                if self.member(port, spec.one('DATA-ELEMENT-REF')) is not member:
                    continue
                if len(value.children) != 1 or value.children[0].tag != 'NUMERICAL-VALUE-SPECIFICATION':
                    value.fail('Unsupported ARXML initial value; use the explicit sidecar for aggregate initialization')
                raw = value.children[0].text('VALUE')
                try:
                    type_name = next(detail for node, detail in self.members(port.interface) if node is member)
                    while self.types.definitions.get(type_name, {}).get('kind') == 'alias':
                        type_name = self.types.definitions[type_name]['target']
                    if type_name == 'float32':
                        yield float32_number(raw)
                        continue
                    result = Decimal(raw)
                    if not result.is_finite() or result != result.to_integral_value() or not 0 <= result <= 65535:
                        raise ValueError('Invalid numerical initial value')
                except (InvalidOperation, ValueError) as exc:
                    value.fail(str(exc))
                yield int(result)

    def build_connections(self):
        groups = {}
        for port in self.ports.values():
            groups.setdefault(self.find(port.key), []).append(port)
        leaf_scopes = {scope for scope, _ in self.leaves.values()}
        initials = mapping(self.config.get('initials', {})).copy()
        for ports in groups.values():
            boundary = [port for port in ports if not port.scope]
            leaves = [port for port in ports if port.scope in leaf_scopes]
            if len(boundary) > 1 or not leaves:
                ports[0].node.fail('Ambiguous or unresolved delegated port')
            root = boundary[0] if boundary else None
            providers = [port for port in leaves if port.provided]
            requesters = [port for port in leaves if not port.provided]
            interface = ports[0].interface
            if root and not root.provided:
                valid = not providers and bool(requesters)
            elif root and interface.tag == INTERFACES[0]:
                valid = len(providers) == 1
            else:
                valid = len(providers) == 1 and bool(requesters)
            if not valid:
                ports[0].node.fail('Unresolved or ambiguous provider/requester connection')
            if root and root.provided and interface.tag == INTERFACES[1]:
                root.node.fail('External calls to provided C/S ports are unsupported')
            stem = root.node.name if root else f'{providers[0].instance}_{providers[0].node.name}'
            for member, _ in self.members(interface):
                name = f'{stem}_{member.name}'
                if interface.tag == INTERFACES[0]:
                    spec = {'readers': [port.endpoint(member) for port in requesters]}
                    if providers:
                        spec['writer'] = providers[0].endpoint(member)
                    values = {value for port in ports for value in self.initial(port, member)}
                    if len(values) > 1:
                        member.fail('Conflicting signal initial values')
                    if name in initials:
                        value = initials.pop(name)
                        if values and value != next(iter(values)):
                            member.fail('Sidecar conflicts with ARXML initial value')
                        spec['initial'] = value
                    elif values:
                        spec['initial'] = next(iter(values))
                    target = self.manifest['signals']
                else:
                    spec = {'clients': [port.endpoint(member) for port in requesters]}
                    if providers:
                        spec['server'] = providers[0].endpoint(member)
                    target = self.manifest['services']
                if name in target:
                    member.fail(f'Ambiguous connection name {name}')
                target[name] = spec
        if initials:
            raise ArxmlError(f'{self.path}: Unknown initial signals {sorted(initials)}')

    def run(self):
        root = self.index.nodes.get(self.config['composition'])
        if root is None or root.tag != COMPOSITION:
            raise ArxmlError(f'{self.path}: Unresolved composition {self.config["composition"]}')
        self.instantiate(root, (), ())
        self.build_components()
        self.build_connections()
        if self.types.definitions:
            self.manifest['types'] = self.types.definitions
        if 'scenario' in self.config:
            self.manifest['scenario'] = self.config['scenario']
        return self.manifest


def import_arxml(config, path):
    try:
        keys(config, ('arxml', 'composition', 'instances', 'schedule'), ('scenario', 'initials'))
        check(isinstance(config['arxml'], list) and config['arxml'], 'Missing ARXML files')
        files = []
        for name in config['arxml']:
            file = (path.parent / name).resolve()
            check(file.suffix.lower() == '.arxml' and file.is_file() and path.parent in file.parents,
                  f'Invalid ARXML file {name}')
            files.append(file)
        check(len(set(files)) == len(files), 'Duplicate ARXML file')
        return Importer(Index(files), config, path).run()
    except ArxmlError:
        raise
    except (ValueError, TypeError, KeyError) as exc:
        raise ArxmlError(f'{path}: {exc}') from exc
