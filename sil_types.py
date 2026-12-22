"""Resolved implementation types and scalar replay projections."""
from dataclasses import dataclass

from sil_contract import check, float32_number, identifier, keys, mapping, number


DEFAULT_INITIALIZER = object()


@dataclass(frozen=True)
class TypeDef:
    name: str
    kind: str
    target: str | None = None
    length: int = 0
    members: tuple = ()
    width: int = 0
    limit: int | None = 0


@dataclass(frozen=True)
class Leaf:
    suffix: str
    width: int
    limit: int | None


class Types:
    def __init__(self, definitions):
        self.definitions = {
            'uint8': TypeDef('uint8', 'scalar', width=1, limit=255),
            'uint16': TypeDef('uint16', 'scalar', width=2, limit=65535),
            'boolean': TypeDef('boolean', 'scalar', width=1, limit=1),
            'float32': TypeDef('float32', 'scalar', width=4, limit=None),
        }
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
            yield Leaf(suffix, definition.width, definition.limit)
        elif definition.kind == 'array':
            for i in range(definition.length):
                yield from self.leaves(definition.target, f'{suffix}[{i}]')
        else:
            for member, target in definition.members:
                yield from self.leaves(target, f'{suffix}.{member}')

    def initializer(self, name, value=DEFAULT_INITIALIZER):
        definition = self.base(name)
        if definition.kind == 'scalar':
            if definition.width == 4:
                return repr(float32_number(0 if value is DEFAULT_INITIALIZER else value)) + 'f'
            return str(number(0 if value is DEFAULT_INITIALIZER else value, definition.limit))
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
