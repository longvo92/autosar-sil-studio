"""Resolved implementation types and scalar replay projections."""
from dataclasses import dataclass

from sil_contract import ScalarRange, check, float32_number, identifier, integer, keys, mapping, number


DEFAULT_INITIALIZER = object()


@dataclass(frozen=True)
class TypeDef(ScalarRange):
    name: str
    kind: str
    target: str | None = None
    length: int = 0
    members: tuple = ()
    width: int = 0
    limit: int | None = 0
    minimum: int = 0


@dataclass(frozen=True)
class Leaf(ScalarRange):
    suffix: str
    width: int
    limit: int | None
    minimum: int = 0


def scalar_type(name, width, limit, minimum=0):
    return TypeDef(name, 'scalar', width=width, limit=limit, minimum=minimum)


BUILTIN_TYPES = {definition.name: definition for definition in (
    scalar_type('uint8', 1, 255),
    scalar_type('uint16', 2, 65535),
    scalar_type('uint32', 4, 4294967295),
    scalar_type('sint8', 1, 127, -128),
    scalar_type('sint16', 2, 32767, -32768),
    scalar_type('sint32', 4, 2147483647, -2147483648),
    scalar_type('boolean', 1, 1),
    scalar_type('float32', 4, None),
)}


def c_literal(value, scalar):
    """Spell an in-range integer so that no compiler widens or converts it with a warning."""
    if value == -2147483648:
        return '(-2147483647 - 1)'
    return f'{value}u' if scalar.width == 4 and not scalar.signed else str(value)


class Types:
    def __init__(self, definitions):
        self.definitions = dict(BUILTIN_TYPES)
        self.declarations = []
        self.specs = mapping(definitions)
        for name in self.specs:
            identifier(name)
            check(name not in self.definitions and name not in ('Std_ReturnType', 'E_OK', 'E_NOT_OK')
                  and not name.startswith(('sil_', 'Rte_')), f'Reserved type name {name}')
        for name in self.specs:
            self.resolve(name, set())

    def resolve(self, name, active):
        identifier(name)
        if name in self.definitions:
            return self.definitions[name]
        check(name in self.specs, f'Unresolved implementation type {name}')
        check(name not in active, f'Cyclic implementation type {name}')
        active.add(name)
        spec = mapping(self.specs[name])
        kind = spec.get('kind')
        if kind == 'alias':
            keys(spec, ('kind', 'target'))
            self.resolve(spec['target'], active)
            definition = TypeDef(name, kind, spec['target'])
            declaration = f'typedef {definition.target} {name};'
        elif kind == 'array':
            keys(spec, ('kind', 'element', 'length'))
            self.resolve(spec['element'], active)
            length = number(spec['length'], 65535)
            check(length, f'Empty array type {name}')
            definition = TypeDef(name, kind, spec['element'], length)
            declaration = f'typedef {definition.target} {name}[{length}];'
        elif kind == 'record':
            keys(spec, ('kind', 'fields'))
            check(isinstance(spec['fields'], list) and spec['fields'], f'Empty record type {name}')
            members = []
            for member in spec['fields']:
                check(isinstance(member, list) and len(member) == 2, f'Invalid record field {member}')
                field, target = member
                identifier(field)
                self.resolve(target, active)
                members.append((field, target))
            check(len(dict(members)) == len(members), f'Duplicate record field in {name}')
            definition = TypeDef(name, kind, members=tuple(members))
            declaration = '\n'.join(['typedef struct {', *(f'    {target} {field};' for field, target in members),
                                     f'}} {name};'])
        else:
            raise ValueError(f'Unsupported implementation type {name}: {kind}')
        self.definitions[name] = definition
        self.declarations.append(declaration)
        active.remove(name)
        return definition

    def base(self, name):
        definition = self.resolve(name, set())
        while definition.kind == 'alias':
            definition = self.definitions[definition.target]
        return definition

    def aggregate(self, name):
        return self.base(name).kind != 'scalar'

    def leaves(self, name, suffix=''):
        definition = self.base(name)
        if definition.kind == 'scalar':
            yield Leaf(suffix, definition.width, definition.limit, definition.minimum)
        elif definition.kind == 'array':
            for i in range(definition.length):
                yield from self.leaves(definition.target, f'{suffix}[{i}]')
        else:
            for member, target in definition.members:
                yield from self.leaves(target, f'{suffix}.{member}')

    def initializer(self, name, value=DEFAULT_INITIALIZER):
        definition = self.base(name)
        if definition.kind == 'scalar':
            value = 0 if value is DEFAULT_INITIALIZER else value
            if definition.is_float:
                return repr(float32_number(value)) + 'f'
            return c_literal(integer(value, definition.minimum, definition.limit), definition)
        if value is DEFAULT_INITIALIZER:
            return '{0}'
        if definition.kind == 'array':
            check(isinstance(value, list) and len(value) == definition.length,
                  f'Invalid initializer for {name}')
            items = [self.initializer(definition.target, item) for item in value]
        else:
            check(isinstance(value, dict) and set(value) == {field for field, _ in definition.members},
                  f'Invalid initializer for {name}')
            items = [self.initializer(target, value[field]) for field, target in definition.members]
        return '{ ' + ', '.join(items) + ' }'
