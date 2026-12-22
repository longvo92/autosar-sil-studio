"""Import a bounded AUTOSAR Classic ARXML subset into the composition manifest."""
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
import re
from xml.parsers import expat

from sil_contract import check, float32_number, identifier, integer, keys, mapping, number
from sil_types import BUILTIN_TYPES


AUTOSAR_NS = 'http://autosar.org/schema/r4.0'
LEAF_TYPES = ('APPLICATION-SW-COMPONENT-TYPE', 'SERVICE-SW-COMPONENT-TYPE', 'SENSOR-ACTUATOR-SW-COMPONENT-TYPE')
COMPOSITION = 'COMPOSITION-SW-COMPONENT-TYPE'
PORT_TYPES = ('P-PORT-PROTOTYPE', 'R-PORT-PROTOTYPE')
INTERFACES = ('SENDER-RECEIVER-INTERFACE', 'CLIENT-SERVER-INTERFACE')
DATA_TYPES = ('IMPLEMENTATION-DATA-TYPE', 'APPLICATION-PRIMITIVE-DATA-TYPE', 'APPLICATION-ARRAY-DATA-TYPE',
              'APPLICATION-RECORD-DATA-TYPE')
BASE_TYPES = {
    **{(size, 'NONE'): f'uint{size}' for size in ('8', '16', '32')},
    **{(size, '2C'): f'sint{size}' for size in ('8', '16', '32')},
    ('1', 'BOOLEAN'): 'boolean', ('8', 'BOOLEAN'): 'boolean', ('32', 'IEEE754'): 'float32',
}
UNSUPPORTED_FEATURES = {'PR-PORT-PROTOTYPE', 'QUEUED-RECEIVER-COM-SPEC', 'QUEUED-SENDER-COM-SPEC',
                        'DATA-READ-ACCESSS', 'DATA-WRITE-ACCESSS', 'DATA-READ-ACCESS', 'DATA-WRITE-ACCESS',
                        'DATA-RECEIVE-POINT-BY-VALUES',
                        'ASYNCHRONOUS-SERVER-CALL-POINT', 'ASYNCHRONOUS-SERVER-CALL-RESULT-POINT',
                        'PER-INSTANCE-MEMORY', 'AR-TYPED-PER-INSTANCE-MEMORY'}
IRV_DECLARATIONS = ('EXPLICIT-INTER-RUNNABLE-VARIABLES', 'IMPLICIT-INTER-RUNNABLE-VARIABLES')
IRV_ACCESSES = ('READ-LOCAL-VARIABLES', 'WRITTEN-LOCAL-VARIABLES')
UNSUPPORTED_VALUE = 'Unsupported ARXML initial value; use the explicit sidecar for aggregate initialization'
DECIMAL_TEXT = re.compile(r'[+-]?(?:(?:0|[1-9][0-9]*)(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?')
# Exporters round factors such as 0.1 or 1/3, so an integer raw value may be missed by this much.
RAW_TOLERANCE = Fraction(1, 10 ** 6)
# Errors that belong to one input item; anything else is a defect of the importer itself.
ITEM_ERRORS = (ValueError, TypeError, KeyError)


class ArxmlError(ValueError):
    def __init__(self, message, file=None, line=0):
        super().__init__(message)
        self.file, self.line = file, line


class ArxmlErrors(ArxmlError):
    """Several independent import problems, in project file and line order."""

    def __init__(self, errors):
        super().__init__('\n'.join([f'{len(errors)} problems found during ARXML import',
                                    *(f'  {error}' for error in errors)]))
        self.errors = errors


class Skip(Exception):
    """The item depends on another item whose problem is already recorded."""


class Problems:
    """Collect each independent import problem once."""

    def __init__(self, project, files):
        self.project, self.files, self.found = project, files, {}

    def add(self, error):
        if not isinstance(error, ArxmlError):
            error = ArxmlError(f'{self.project}: {error}')
        self.found.setdefault(str(error), error)

    def attempt(self, action, *args):
        """Run one independent item; return False if it failed or depends on a failed item."""
        try:
            action(*args)
        except Skip:
            return False
        except ITEM_ERRORS as exc:
            self.add(exc)
            return False
        return True

    def raise_found(self):
        if not self.found:
            return
        order = {file: index for index, file in enumerate(self.files)}
        errors = sorted(self.found.values(), key=lambda error: (order.get(error.file, len(order)), error.line))
        if len(errors) == 1:
            raise errors[0]
        raise ArxmlErrors(errors)


@dataclass(eq=False)
class Node:
    tag: str
    attrs: dict
    file: Path
    line: int
    children: list = field(default_factory=list)
    content: str = ''
    path: str = ''

    def error(self, message):
        return ArxmlError(f'{self.file}:{self.line}: {message}' + (f' ({self.path})' if self.path else ''),
                          self.file, self.line)

    def fail(self, message):
        raise self.error(message)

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
            raise ArxmlError(f'{path}:{parser.CurrentLineNumber}: Unsupported XML namespace {namespace}',
                             path, parser.CurrentLineNumber)
        node = Node(tag, attrs, path, parser.CurrentLineNumber)
        (stack[-1].children if stack else roots).append(node)
        stack.append(node)

    def text(value):
        if stack:
            stack[-1].content += value

    def reject_dtd(*_):
        raise ArxmlError(f'{path}:{parser.CurrentLineNumber}: DTD is unsupported', path, parser.CurrentLineNumber)

    parser.StartElementHandler = start
    parser.EndElementHandler = lambda _: stack.pop()
    parser.CharacterDataHandler = text
    parser.StartDoctypeDeclHandler = reject_dtd
    try:
        with path.open('rb') as stream:
            parser.ParseFile(stream)
    except ArxmlError:
        raise
    except expat.ExpatError as exc:
        raise ArxmlError(f'{path}:{exc.lineno}: {exc}', path, exc.lineno) from exc
    except (OSError, LookupError, ValueError) as exc:
        raise ArxmlError(f'{path}: {exc}', path) from exc
    if not roots or roots[0].tag != 'AUTOSAR':
        raise ArxmlError(f'{path}:1: Expected AUTOSAR root', path, 1)
    return roots[0]


class Index:
    def __init__(self, files, problems):
        self.nodes, self.roots, self.problems = {}, [], problems
        for file in files:
            problems.attempt(self.read, file)
        for root in self.roots:
            self.add(root, '')

    def read(self, file):
        self.roots.append(read_xml(file))

    def add(self, node, parent):
        # The children of an unnamed or duplicate element cannot be addressed, so they are not indexed.
        if self.problems.attempt(self.register, node, parent):
            for child in node.children:
                self.add(child, node.path or parent)

    def register(self, node, parent):
        short = node.one('SHORT-NAME', required=False)
        if short:
            try:
                name = identifier(short.text())
            except ValueError as exc:
                short.fail(str(exc))
            node.path = f'{parent}/{name}'
            previous = self.nodes.get(node.path)
            if previous and not (node.tag == previous.tag == 'AR-PACKAGE'):
                node.fail(f'Duplicate AUTOSAR path {node.path}')
            self.nodes[node.path] = node

    def resolve(self, ref, tags):
        target = self.nodes.get(ref.text())
        if target is None:
            ref.fail(f'Unresolved reference {ref.text()}')
        if target.tag not in tags or ('DEST' in ref.attrs and ref.attrs['DEST'] != target.tag):
            ref.fail(f'Reference type mismatch for {ref.text()}: expected {", ".join(tags)}')
        return target


class ImplementationTypes:
    def __init__(self, index, problems):
        self.index, self.problems = index, problems
        self.definitions, self.owners, self.resolved = {}, {}, {}
        self.active, self.failed = set(), set()
        self.maps = {}
        for root in index.roots:
            for entry in root.descendants('DATA-TYPE-MAP'):
                problems.attempt(self.add_map, entry)

    def add_map(self, entry):
        app = entry.one('APPLICATION-DATA-TYPE-REF')
        impl = entry.one('IMPLEMENTATION-DATA-TYPE-REF')
        self.maps.setdefault(app.text(), []).append(impl)

    def reference(self, ref):
        node = self.index.resolve(ref, DATA_TYPES)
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
        result = BASE_TYPES.get((size, encoding))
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
        if node.path in self.failed:
            raise Skip
        if node.path in self.active:
            node.fail('Cyclic implementation type')
        self.active.add(node.path)
        try:
            name = self.resolved[node.path] = self.declare(node)
        except (Skip, *ITEM_ERRORS):
            self.failed.add(node.path)
            raise
        finally:
            self.active.discard(node.path)
        return name

    def add_field(self, element, fields):
        fields.append([element.name, self.element_type(element)])

    def declare(self, node):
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
            fields = []
            results = [self.problems.attempt(self.add_field, element, fields) for element in elements]
            if not all(results):
                raise Skip
            spec = {'kind': 'record', 'fields': fields}
        else:
            node.fail(f'Unsupported implementation type category {category}')
        if name in BUILTIN_TYPES:
            if spec != {'kind': 'alias', 'target': name}:
                node.fail(f'Conflicting built-in type {name}')
        else:
            if name in self.owners and self.owners[name] != node.path:
                node.fail(f'Ambiguous C type name {name}')
            self.owners[name] = node.path
            self.definitions[name] = spec
        return name


def exact_number(node):
    """Read decimal text without going through a binary float."""
    text = node.text()
    if not DECIMAL_TEXT.fullmatch(text):
        node.fail(f'Invalid decimal value {text!r}')
    return Fraction(Decimal(text))


class UnsupportedInitial(Exception):
    """A form of initial value that is not read; an explicit sidecar value replaces it."""

    def __init__(self, error):
        super().__init__(str(error))
        self.error = error


class InitialValues:
    """Convert INIT-VALUE specifications to raw values of scalar implementation types."""

    def __init__(self, index, types):
        self.index, self.types = index, types

    def scalar(self, type_name):
        """Follow aliases; return the final type name and its built-in scalar, if it is one."""
        while self.types.definitions.get(type_name, {}).get('kind') == 'alias':
            type_name = self.types.definitions[type_name]['target']
        return type_name, BUILTIN_TYPES.get(type_name)

    def comparable(self, value, type_name):
        """Give a sidecar value the form of a converted ARXML value; the model rejects invalid ones."""
        scalar = self.scalar(type_name)[1]
        if scalar is None:
            return value
        try:
            return float32_number(value) if scalar.is_float else integer(value, scalar.minimum, scalar.limit)
        except ValueError:
            return value

    def raw(self, member, type_name, holder):
        site, spec = self.specification(holder)
        type_name, scalar = self.scalar(type_name)
        if spec.tag == 'NUMERICAL-VALUE-SPECIFICATION':
            if scalar is None:
                raise UnsupportedInitial(site.error(
                    f'Numerical initial value for aggregate type {type_name}; use the explicit sidecar'))
            return self.numerical(site, spec, scalar)
        if spec.tag != 'APPLICATION-VALUE-SPECIFICATION':
            raise UnsupportedInitial(site.error(UNSUPPORTED_VALUE))
        category = spec.text('CATEGORY')
        if category not in ('VALUE', 'BOOLEAN'):
            raise UnsupportedInitial(site.error(
                f'Unsupported APPLICATION-VALUE-SPECIFICATION category {category}; use the explicit sidecar'))
        if scalar is None:
            raise UnsupportedInitial(site.error(
                f'Application initial value for aggregate type {type_name}; use the explicit sidecar'))
        return self.physical(member, site, spec, category, scalar)

    def specification(self, holder):
        """Follow constant references; return where to report a bad value and its specification."""
        seen = set()
        while True:
            if len(holder.children) != 1:
                holder.fail(UNSUPPORTED_VALUE)
            spec = holder.children[0]
            if spec.tag != 'CONSTANT-REFERENCE':
                return holder, spec
            ref = spec.one('CONSTANT-REF')
            constant = self.index.resolve(ref, ('CONSTANT-SPECIFICATION',))
            if constant in seen:
                ref.fail(f'Cyclic constant reference {constant.path}')
            seen.add(constant)
            holder = constant.one('VALUE-SPEC')

    def numerical(self, site, spec, scalar):
        raw = spec.text('VALUE')
        try:
            if scalar.is_float:
                return float32_number(raw)
            result = Decimal(raw)
            if (not result.is_finite() or result != result.to_integral_value()
                    or not scalar.minimum <= result <= scalar.limit):
                raise ValueError('Invalid numerical initial value')
        except (InvalidOperation, ValueError) as exc:
            site.fail(str(exc))
        return int(result)

    def physical(self, member, site, spec, category, scalar):
        content = spec.one('SW-VALUE-CONT')
        values = content.one('SW-VALUES-PHYS').children
        if len(values) != 1 or values[0].tag not in ('V', 'VF', 'VT'):
            site.fail('Expected exactly one physical value')
        value, text = values[0], values[0].text()
        method, kind = self.compu_method(member), None
        if method is not None:
            node = method.one('CATEGORY', required=False)
            kind = node.text() if node else '(none)'
            if kind not in ('IDENTICAL', 'LINEAR', 'TEXTTABLE'):
                raise UnsupportedInitial(site.error(
                    f'Unsupported CompuMethod category {kind} of {method.path}; use the explicit sidecar'))
            units = [node.one('UNIT-REF', required=False) for node in (content, method)]
            if all(unit is not None for unit in units) and units[0].text() != units[1].text():
                site.fail(f'Value unit {units[0].text()} differs from unit {units[1].text()} of {method.path}; '
                          'unit conversion is unsupported')

        boolean = scalar.name == 'boolean' or category == 'BOOLEAN'
        if value.tag == 'VT':
            if kind == 'TEXTTABLE':
                result = self.text_table_value(site, method, text)
            elif boolean and kind in (None, 'IDENTICAL') and text.lower() in ('true', 'false'):
                result = Fraction(text.lower() == 'true')
            else:
                site.fail(f'Unsupported text value {text!r} without a text table')
        else:
            result = exact_number(value)
            if kind == 'TEXTTABLE' and not (boolean and result in (0, 1)):
                site.fail(f'Numerical value {text} cannot be used with TEXTTABLE CompuMethod {method.path}')
            if kind == 'LINEAR':
                result = self.linear(method, result)

        source = f'Physical value {text} with CompuMethod {method.path if method else "(identical)"}'
        if scalar.is_float:
            try:
                return float32_number(float(result))
            except (OverflowError, ValueError):
                site.fail(f'{source} is outside the float32 range')
        raw = round(result)
        if abs(result - raw) > RAW_TOLERANCE:
            # An absurd exponent does not fit a float; keep the exact fraction in that case.
            shown = float(result) if abs(result) < 10 ** 300 else result
            site.fail(f'{source} gives raw value {shown}, which is not an integer')
        if not scalar.minimum <= raw <= scalar.limit:
            site.fail(f'{source} gives raw value {raw}, outside the {scalar.name} range')
        return raw

    def compu_method(self, member):
        """Return the CompuMethod of a data element, otherwise the first one along its type references."""
        node, found = member, self.own_compu_method(member)
        if found is None:
            node = self.index.resolve(member.one('TYPE-TREF'), DATA_TYPES)
            found = self.own_compu_method(node)
        if found is None and node.tag != 'IMPLEMENTATION-DATA-TYPE':
            node = self.index.resolve(self.types.maps[node.path][0], ('IMPLEMENTATION-DATA-TYPE',))
            found = self.own_compu_method(node)
        while found is None and node.text('CATEGORY') == 'TYPE_REFERENCE':
            ref = next(node.descendants('IMPLEMENTATION-DATA-TYPE-REF'))
            node = self.index.resolve(ref, ('IMPLEMENTATION-DATA-TYPE',))
            found = self.own_compu_method(node)
        return found

    def own_compu_method(self, node):
        props = node.one('SW-DATA-DEF-PROPS', required=False)
        refs = list(props.descendants('COMPU-METHOD-REF')) if props else []
        if len({ref.text() for ref in refs}) > 1:
            node.fail('Ambiguous CompuMethod references')
        return self.index.resolve(refs[0], ('COMPU-METHOD',)) if refs else None

    def linear(self, method, value):
        forward = method.one('COMPU-INTERNAL-TO-PHYS', required=False)
        direction = method.one('COMPU-PHYS-TO-INTERNAL', required=False) if forward is None else forward
        scales = direction.items('COMPU-SCALES') if direction else []
        numerator, denominator = [], []
        if len(scales) == 1 and scales[0].tag == 'COMPU-SCALE':
            coefficients = scales[0].one('COMPU-RATIONAL-COEFFS')
            numerator = [exact_number(node) for node in coefficients.items('COMPU-NUMERATOR')]
            denominator = [exact_number(node) for node in coefficients.items('COMPU-DENOMINATOR')]
        if len(numerator) != 2 or len(denominator) != 1 or not numerator[1] or not denominator[0]:
            method.fail('LINEAR CompuMethod needs one COMPU-SCALE with two numerator values, '
                        'one denominator value and nonzero n1 and d0')
        (n0, n1), (d0,) = numerator, denominator
        # phys = (n0 + n1 * raw) / d0 is inverted; a PHYS-TO-INTERNAL formula applies as it stands.
        return (value * d0 - n0) / n1 if forward is not None else (n0 + n1 * value) / d0

    def text_table_value(self, site, method, text):
        matches = []
        for scale in method.one('COMPU-INTERNAL-TO-PHYS').items('COMPU-SCALES'):
            constant = scale.one('COMPU-CONST', required=False)
            label = constant.one('VT', required=False) if constant else None
            if label is not None and label.text() == text:
                matches.append(scale)
        if len(matches) != 1:
            found = 'Several text table entries match' if matches else 'No text table entry matches'
            site.fail(f'{found} {text!r} in {method.path}')
        limits = [matches[0].one(tag) for tag in ('LOWER-LIMIT', 'UPPER-LIMIT')]
        lower, upper = map(exact_number, limits)
        if lower != upper or any(limit.attrs.get('INTERVAL-TYPE', 'CLOSED') != 'CLOSED' for limit in limits):
            site.fail(f'Text table entry {text!r} of {method.path} is a range')
        return lower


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
    """Return (element, message) for every unsupported feature, without descending into a reported element."""
    found = []

    def walk(parent):
        for child in parent.children:
            if child.tag in UNSUPPORTED_FEATURES or ('PER-INSTANCE-MEMORY' in child.tag and child.children):
                found.append((child, f'Unsupported feature {child.tag}'))
            elif child.tag in IRV_DECLARATIONS and child.children:
                found.append((child, f'Unsupported feature {child.tag}'))
            elif child.tag in IRV_ACCESSES and child.children:
                found.append((child, f'Unsupported feature {child.tag} (inter-runnable variables)'))
            elif child.tag in ('IS-QUEUED', 'SW-IMPL-POLICY') and child.text().upper() in ('TRUE', 'QUEUED'):
                found.append((child, f'Unsupported queued communication {child.tag}'))
            else:
                walk(child)

    walk(node)
    # Accesses to a reported declaration are consequences of it.
    if any(child.tag in IRV_DECLARATIONS for child, _ in found):
        found = [(child, message) for child, message in found if child.tag not in IRV_ACCESSES]
    return found


class Importer:
    def __init__(self, index, config, path, problems):
        self.index, self.config, self.path, self.problems = index, config, path, problems
        self.types = ImplementationTypes(index, problems)
        self.ports, self.parents, self.instances, self.leaves = {}, {}, {}, {}
        self.members_cache = {}
        # Items with a recorded problem: whatever depends on them is skipped instead of reported.
        self.failed_ports, self.failed_prototypes = set(), set()
        self.failed_initials = set()
        # Instances whose event list has a problem, so nothing can be concluded about their schedule.
        self.incomplete_events = set()
        self.failed_connectors = False
        self.called = set()
        self.values = InitialValues(index, self.types)
        self.initial_values = {}
        # Problems that a sidecar value replaces, until the signal of the port and element is known.
        self.unsupported = {}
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
        if (scope, ref.text()) in self.failed_ports:
            raise Skip
        node = self.index.resolve(ref, PORT_TYPES)
        port = self.ports.get((scope, node.path))
        if port is None:
            ref.fail('Port does not belong to referenced component instance')
        return port

    def iref(self, scope, children, iref, provided):
        ref = iref.one('CONTEXT-COMPONENT-REF')
        if (scope, ref.text()) in self.failed_prototypes:
            raise Skip
        component = self.index.resolve(ref, ('SW-COMPONENT-PROTOTYPE',))
        if component.path not in children:
            iref.fail('Connector component is outside this composition')
        return self.port(scope + (component.name,), iref.one('TARGET-P-PORT-REF' if provided else 'TARGET-R-PORT-REF'))

    def report_unsupported(self, node):
        found = unsupported_modes(node)
        for element, message in found:
            self.problems.add(element.error(message))
        return {element for element, _ in found}

    def instantiate(self, component, scope, ancestry):
        if component.path in ancestry:
            component.fail('Cyclic composition instantiation')
        reported = self.report_unsupported(component)
        self.instances[scope] = component
        for node in component.items('PORTS'):
            if node in reported or not self.problems.attempt(self.add_port, scope, node):
                self.failed_ports.add((scope, node.path))
        if component.tag != COMPOSITION:
            name = '__'.join(scope)
            if name in self.leaves:
                component.fail(f'Ambiguous flattened instance name {name}')
            self.leaves[name] = (scope, component)
            return
        children = {}
        for prototype in component.items('COMPONENTS'):
            if prototype in reported or not self.problems.attempt(
                    self.add_child, component, prototype, scope, ancestry, children):
                self.failed_prototypes.add((scope, prototype.path))
        for connector in component.items('CONNECTORS'):
            if not self.problems.attempt(self.add_connector, scope, children, connector):
                self.failed_connectors = True

    def add_port(self, scope, node):
        if node.tag not in PORT_TYPES:
            node.fail(f'Unsupported port {node.tag}')
        ref = node.one('PROVIDED-INTERFACE-TREF' if node.tag == PORT_TYPES[0] else 'REQUIRED-INTERFACE-TREF')
        interface = self.index.resolve(ref, INTERFACES)
        self.report_unsupported(interface)
        port = Port(scope, node, interface)
        self.ports[port.key] = port
        self.parents[port.key] = port.key

    def add_child(self, component, prototype, scope, ancestry, children):
        if prototype.tag != 'SW-COMPONENT-PROTOTYPE':
            prototype.fail(f'Unsupported composition member {prototype.tag}')
        child = self.index.resolve(prototype.one('TYPE-TREF'), (*LEAF_TYPES, COMPOSITION))
        children[prototype.path] = child
        self.instantiate(child, scope + (prototype.name,), (*ancestry, component.path))

    def add_connector(self, scope, children, connector):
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
        if interface.path not in self.members_cache:
            self.members_cache[interface.path] = self.read_members(interface)
        if self.members_cache[interface.path] is None:
            raise Skip
        return self.members_cache[interface.path]

    def read_members(self, interface):
        """Check every member of an interface; return None if any of them has a problem."""
        sender_receiver = interface.tag == INTERFACES[0]
        nodes = interface.items('DATA-ELEMENTS' if sender_receiver else 'OPERATIONS')
        if not nodes:
            interface.fail('Empty interface')
        add = self.add_data_element if sender_receiver else self.add_operation
        result = []
        results = [self.problems.attempt(add, node, result) for node in nodes]
        return result if all(results) else None

    def add_data_element(self, member, result):
        if member.tag != 'VARIABLE-DATA-PROTOTYPE':
            member.fail(f'Unsupported data element {member.tag}')
        result.append((member, self.types.reference(member.one('TYPE-TREF'))))

    def add_operation(self, operation, result):
        if operation.tag != 'CLIENT-SERVER-OPERATION':
            operation.fail(f'Unsupported operation {operation.tag}')
        args = []
        results = [self.problems.attempt(self.add_argument, arg, args) for arg in operation.items('ARGUMENTS')]
        if not all(results):
            raise Skip
        result.append((operation, args))

    def add_argument(self, arg, args):
        if arg.tag != 'ARGUMENT-DATA-PROTOTYPE':
            arg.fail(f'Unsupported operation argument {arg.tag}')
        direction = arg.text('DIRECTION').lower()
        if direction not in ('in', 'out', 'inout'):
            arg.fail(f'Unsupported argument direction {direction}')
        args.append([arg.name, direction, self.types.reference(arg.one('TYPE-TREF'))])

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
            self.called.add((port.key, self.member(port, ref.one('TARGET-REQUIRED-OPERATION-REF')).path))

    def behavior(self, component, scope):
        """Return the scheduled and served runnables of a leaf, and whether all of its events were understood."""
        behaviors = component.items('INTERNAL-BEHAVIORS')
        if len(behaviors) != 1 or behaviors[0].tag != 'SWC-INTERNAL-BEHAVIOR':
            component.fail('Expected one SWC internal behavior')
        behavior = behaviors[0]
        runnables = behavior.items('RUNNABLES')
        unsupported = set()
        for runnable in runnables:
            if runnable.tag != 'RUNNABLE-ENTITY':
                self.problems.add(runnable.error(f'Unsupported runnable {runnable.tag}'))
                unsupported.add(runnable)
            else:
                self.problems.attempt(self.validate_accesses, runnable, scope)
        scheduled, servers, triggered = {}, {}, set()
        complete = True
        for event in behavior.items('EVENTS'):
            complete &= self.problems.attempt(self.add_event, event, scope, runnables, unsupported,
                                              scheduled, servers, triggered)
        if complete and set(runnables) - unsupported != triggered:
            self.problems.add(component.error('Unresolved runnable event'))
            complete = False
        return scheduled, servers, complete

    def add_event(self, event, scope, runnables, unsupported, scheduled, servers, triggered):
        if event.tag not in ('INIT-EVENT', 'TIMING-EVENT', 'OPERATION-INVOKED-EVENT'):
            event.fail(f'Unsupported runnable event {event.tag}')
        ref = event.one('START-ON-EVENT-REF')
        if ref.text() in {node.path for node in unsupported}:
            raise Skip
        runnable = self.index.resolve(ref, ('RUNNABLE-ENTITY',))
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

    def build_components(self):
        specs, mapped = {}, False
        try:
            specs = mapping(self.config['instances'])
            # An unresolved prototype leaves the leaf list incomplete, so there is nothing to compare with.
            if not self.failed_prototypes and set(specs) != set(self.leaves):
                raise ArxmlError(f'{self.path}: Instance source mapping must match leaf instances {sorted(self.leaves)}')
            mapped = not self.failed_prototypes
        except ITEM_ERRORS as exc:
            self.problems.add(exc)
        pending = {}
        for instance, (scope, component) in self.leaves.items():
            if not self.problems.attempt(self.build_instance, instance, scope, component, specs, pending):
                self.incomplete_events.add(instance)
        self.problems.attempt(self.build_schedule, pending, mapped)

    def build_instance(self, instance, scope, component, specs, pending):
        sources = {}
        if instance in specs and self.problems.attempt(keys, specs[instance], ('sources',), ('header',)):
            sources = specs[instance]
        scheduled, servers, events_complete = self.behavior(component, scope)
        if not events_complete:
            self.incomplete_events.add(instance)
        pending.update({(instance, name): event for name, event in scheduled.items()})
        spec = {**sources, 'sr': {}, 'cs': {}}
        self.manifest['components'][instance] = spec
        used_servers = set()
        complete = events_complete
        for port in self.ports.values():
            if port.scope == scope:
                complete &= self.problems.attempt(self.add_endpoints, port, spec, servers, used_servers,
                                                  events_complete)
        if complete and used_servers != servers.keys():
            component.fail('Unresolved server event')

    def add_endpoints(self, port, spec, servers, used_servers, events_complete):
        for member, detail in self.members(port.interface):
            name = f'{port.node.name}.{member.name}'
            if port.interface.tag == INTERFACES[0]:
                direction = 'write' if port.provided else 'read'
                api = f'Rte_{direction.title()}_{port.node.name}_{member.name}'
                spec['sr'][name] = {'direction': direction, 'api': api, 'type': detail}
            elif port.provided:
                key = port.key, member.path
                if key not in servers:
                    if not events_complete:
                        raise Skip
                    port.node.fail(f'Missing operation-invoked event for {name}')
                used_servers.add(key)
                spec['cs'][name] = {'server': servers[key], 'arguments': detail}
            else:
                spec['cs'][name] = {'api': f'Rte_Call_{port.node.name}_{member.name}', 'arguments': detail}

    def build_schedule(self, pending, mapped):
        check(isinstance(self.config['schedule'], list), 'Invalid ARXML schedule list')
        results = [self.problems.attempt(self.add_schedule, entry, pending, mapped)
                   for entry in self.config['schedule']]
        # A rejected entry usually is the misspelled form of an event that would then look unscheduled.
        if mapped and all(results):
            for (instance, _), (_, node) in pending.items():
                if instance not in self.incomplete_events:
                    self.problems.add(node.error('Missing explicit schedule order'))

    def add_schedule(self, entry, pending, mapped):
        keys(entry, ('instance', 'event', 'order'), ('offset_ms',))
        key = entry['instance'], entry['event']
        if key not in pending:
            if entry['instance'] in self.incomplete_events or (not mapped and entry['instance'] not in self.leaves):
                return
            raise ArxmlError(f'{self.path}: Unknown or duplicate scheduled event {key}')
        event, node = pending.pop(key)
        if 'offset_ms' in entry:
            if event['event'] != 'periodic':
                node.fail('Init event cannot have an offset')
            event['offset_ms'] = entry['offset_ms']
        self.manifest['schedule'].append({'instance': entry['instance'], **event, 'order': entry['order']})

    def read_initials(self):
        for port in self.ports.values():
            if port.interface.tag != INTERFACES[0]:
                continue
            for tag in ('NONQUEUED-SENDER-COM-SPEC', 'NONQUEUED-RECEIVER-COM-SPEC'):
                for spec in port.node.descendants(tag):
                    if not self.problems.attempt(self.add_initial, port, spec):
                        self.failed_initials.add(port.key)

    def add_initial(self, port, spec):
        value = spec.one('INIT-VALUE', required=False)
        if value is None:
            return
        member = self.member(port, spec.one('DATA-ELEMENT-REF'))
        type_name = next(detail for node, detail in self.members(port.interface) if node is member)
        key = port.key, member.path
        try:
            raw = self.values.raw(member, type_name, value)
        except UnsupportedInitial as exc:
            self.unsupported.setdefault(key, []).append(exc.error)
        else:
            self.initial_values.setdefault(key, set()).add(raw)

    def build_connections(self):
        groups = {}
        for port in self.ports.values():
            groups.setdefault(self.find(port.key), []).append(port)
        leaf_scopes = {scope for scope, _ in self.leaves.values()}
        initials = mapping(self.config.get('initials', {})).copy()
        results = [self.problems.attempt(self.add_group, ports, leaf_scopes, initials) for ports in groups.values()]
        # A rejected group has not consumed its sidecar values or created its services.
        complete = all(results)
        if complete and initials:
            self.problems.add(ArxmlError(f'{self.path}: Unknown initial signals {sorted(initials)}'))
        self.problems.attempt(self.add_responses, complete)

    def add_responses(self, complete):
        responses = mapping(self.config.get('responses', {}))
        services = self.manifest['services']
        served = sorted(name for name in responses if 'server' in services.get(name, {}))
        if served:
            self.problems.add(ArxmlError(f'{self.path}: Response for services with a server {served}'))
        unknown = sorted(set(responses) - set(services))
        if complete and unknown:
            self.problems.add(ArxmlError(f'{self.path}: Unknown response services {unknown}'))
        for name, response in responses.items():
            if name in services and 'server' not in services[name]:
                services[name]['default'] = response

    def add_group(self, ports, leaf_scopes, initials):
        boundary = [port for port in ports if not port.scope]
        leaves = [port for port in ports if port.scope in leaf_scopes]
        if len(boundary) > 1 or not leaves:
            ports[0].node.fail('Ambiguous or unresolved delegated port')
        root = boundary[0] if boundary else None
        providers = [port for port in leaves if port.provided]
        requesters = [port for port in leaves if not port.provided]
        interface = ports[0].interface
        # Required ports that nothing provides, typically DEM or NvM, become external inputs and stubs.
        unconnected = not root and not any(port.provided for port in ports)
        if root and not root.provided:
            valid = not providers and bool(requesters)
        elif unconnected:
            valid = True
        elif interface.tag == INTERFACES[0]:
            # Without a requester a provided port is an unused output; a required composition port dangles.
            valid = len(providers) == 1 and (bool(root or requesters) or all(port.provided for port in ports))
        else:
            valid = len(providers) == 1 and bool(requesters)
        if not valid:
            ports[0].node.fail('Unresolved or ambiguous provider/requester connection')
        if root and root.provided and interface.tag == INTERFACES[1]:
            root.node.fail('External calls to provided C/S ports are unsupported')
        origin = root or (None if unconnected else providers[0])
        if unconnected:
            depth = min(len(port.scope) for port in ports)
            outermost = [port for port in ports if len(port.scope) == depth]
            if len(outermost) > 1:
                outermost[0].node.fail('Ambiguous or unresolved delegated port')
            origin = outermost[0]
        stem = origin.node.name if root else f'{origin.instance}_{origin.node.name}'
        for member, detail in self.members(interface):
            name = f'{stem}_{member.name}'
            if (unconnected and interface.tag == INTERFACES[1]
                    and not any((port.key, member.path) in self.called for port in requesters)):
                # Service interfaces declare many operations; one without a call point needs no stub.
                for port in requesters:
                    del self.manifest['components'][port.instance]['cs'][f'{port.node.name}.{member.name}']
                continue
            if interface.tag == INTERFACES[0]:
                spec = {'readers': [port.endpoint(member) for port in requesters]}
                if providers:
                    spec['writer'] = providers[0].endpoint(member)
                elif unconnected:
                    spec['unconnected'] = True
                values = set().union(*(self.initial_values.get((port.key, member.path), ()) for port in ports))
                known = not any(port.key in self.failed_initials for port in ports)
                if known and len(values) > 1:
                    member.fail('Conflicting signal initial values')
                replaced = [error for port in ports
                            for error in self.unsupported.pop((port.key, member.path), ())]
                if name in initials:
                    value = initials.pop(name)
                    if known and values and self.values.comparable(value, detail) != next(iter(values)):
                        member.fail('Sidecar conflicts with ARXML initial value')
                    spec['initial'] = value
                else:
                    for error in replaced:
                        self.problems.add(error)
                    if values:
                        spec['initial'] = next(iter(values))
                target = self.manifest['signals']
            else:
                spec = {'clients': [port.endpoint(member) for port in requesters]}
                if providers:
                    spec['server'] = providers[0].endpoint(member)
                elif unconnected:
                    spec['unconnected'] = True
                target = self.manifest['services']
            if name in target:
                member.fail(f'Ambiguous connection name {name}')
            target[name] = spec

    def run(self):
        # Unreadable files or broken type maps would surface later as unrelated unresolved references.
        self.problems.raise_found()
        root = self.index.nodes.get(self.config['composition'])
        if root is None or root.tag != COMPOSITION:
            raise ArxmlError(f'{self.path}: Unresolved composition {self.config["composition"]}')
        if self.problems.attempt(self.instantiate, root, (), ()):
            for port in self.ports.values():
                self.problems.attempt(self.members, port.interface)
            self.read_initials()
            self.problems.attempt(self.build_components)
            # Missing ports or links would show up as unconnected ports that are in fact connected.
            if not (self.failed_ports or self.failed_prototypes or self.failed_connectors):
                self.problems.attempt(self.build_connections)
            # A value left here never reached a signal name, so no sidecar value is known to replace it.
            # It is reported when the sidecar is empty, and whenever nothing else blocks the import.
            if not (self.config.get('initials') and self.problems.found):
                for errors in self.unsupported.values():
                    for error in errors:
                        self.problems.add(error)
        self.problems.raise_found()
        if self.types.definitions:
            self.manifest['types'] = self.types.definitions
        if 'scenario' in self.config:
            self.manifest['scenario'] = self.config['scenario']
        return self.manifest


def add_file(path, name, files):
    file = (path.parent / name).resolve()
    check(file.suffix.lower() == '.arxml' and file.is_file() and path.parent in file.parents,
          f'Invalid ARXML file {name}')
    check(file not in files, 'Duplicate ARXML file')
    files.append(file)


def import_arxml(config, path):
    try:
        keys(config, ('arxml', 'composition', 'instances', 'schedule'), ('scenario', 'initials', 'responses'))
        check(isinstance(config['arxml'], list) and config['arxml'], 'Missing ARXML files')
        files = []
        problems = Problems(path, files)
        for name in config['arxml']:
            problems.attempt(add_file, path, name, files)
        return Importer(Index(files, problems), config, path, problems).run()
    except ArxmlError:
        raise
    except ITEM_ERRORS as exc:
        raise ArxmlError(f'{path}: {exc}') from exc
