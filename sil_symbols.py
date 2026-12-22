"""Read the symbols of native object files and plan how to keep equally named globals of components apart."""
from dataclasses import dataclass, field
from pathlib import Path
import struct

from sil_contract import check, identifier


# i386, AMD64, ARM64 and ARMNT
COFF_I386 = 0x14c
COFF_MACHINES = (COFF_I386, 0x8664, 0xAA64, 0x1C4)
BIGOBJ_CLASS = bytes.fromhex('c7a1bad1eebaa94baf20faf66aa4dcb8')
COFF_EXTERNAL, COFF_STATIC = 2, 3
COFF_COMDAT = 0x1000
COMDAT_NO_DUPLICATES = 1
ELF_GLOBAL, ELF_WEAK, ELF_UNIQUE = 1, 2, 10
ELF_SYMTAB, ELF_GROUP, ELF_SYMTAB_SHNDX = 2, 17, 18
ELF_COMMON, ELF_XINDEX = 0xFFF2, 0xFFFF


@dataclass
class ObjectSymbols:
    # External definitions that the linker may not merge, including uninitialized (COMMON) variables.
    defined: set = field(default_factory=set)
    # Weak and COMDAT definitions, which the linker merges by design.
    merged: set = field(default_factory=set)
    undefined: set = field(default_factory=set)


class Reader:
    """Bounds-checked access to the bytes of one object file."""

    def __init__(self, data, name):
        self.data, self.name = data, name

    def bytes(self, offset, size):
        check(0 <= offset and 0 <= size and offset + size <= len(self.data), f'{self.name}: Truncated object file')
        return self.data[offset:offset + size]

    def unpack(self, fmt, offset):
        return struct.unpack('<' + fmt, self.bytes(offset, struct.calcsize('<' + fmt)))

    def string(self, table, offset):
        end = table.find(b'\0', offset)
        check(0 <= offset < len(table) and end >= 0, f'{self.name}: Invalid symbol name offset')
        return self.text(table[offset:end])

    def text(self, raw):
        try:
            return raw.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError(f'{self.name}: Invalid symbol name {raw!r}') from exc


def read_coff(reader, machine, section_count, section_start, table_start, symbol_count, big):
    """Both the normal and the /bigobj layout; they differ in the width of section numbers."""
    entry, layout = (20, 'IiHBB') if big else (18, 'IHHBB')
    check(table_start or not symbol_count, f'{reader.name}: Missing COFF symbol table')
    characteristics = [reader.unpack('I', section_start + 40 * index + 36)[0] for index in range(section_count)]
    strings = b''
    if symbol_count:
        end = table_start + entry * symbol_count
        size, = reader.unpack('I', end)
        strings = reader.bytes(end, max(size, 4))
    symbols, index = [], 0
    while index < symbol_count:
        offset = table_start + entry * index
        raw = reader.bytes(offset, 8)
        value, section, _, storage, extra = reader.unpack(layout, offset + 8)
        # The two highest 16-bit section numbers are the special values -1 and -2.
        if not big and section > 0xFEFF:
            section -= 0x10000
        check(section <= section_count and index + extra < symbol_count, f'{reader.name}: Invalid COFF symbol table')
        if raw[:4] == b'\0\0\0\0':
            name = reader.string(strings, struct.unpack_from('<I', raw, 4)[0])
        else:
            name = reader.text(raw.rstrip(b'\0'))
        auxiliary = reader.bytes(offset + entry, entry) if extra else b''
        symbols.append((name, value, section, storage, auxiliary))
        index += 1 + extra

    # The definition of a COMDAT section carries how the linker may treat its duplicates.
    selections = {}
    for _, value, section, storage, auxiliary in symbols:
        if (storage == COFF_STATIC and value == 0 and section > 0 and auxiliary
                and characteristics[section - 1] & COFF_COMDAT):
            selections.setdefault(section, auxiliary[14])

    result = ObjectSymbols()
    for name, value, section, storage, _ in symbols:
        # Weak externals have their own storage class; every other class is local to the object.
        if storage != COFF_EXTERNAL:
            continue
        if machine == COFF_I386 and name.startswith('_'):
            name = name[1:]
        if section == 0 and not value:
            result.undefined.add(name)
        elif section == 0:
            # MSVC C code keeps the static variable of an inline library function in a COMMON symbol with a
            # decorated name, which no C variable can have.
            (result.merged if name.startswith('?') else result.defined).add(name)
        elif section > 0 and characteristics[section - 1] & COFF_COMDAT:
            check(section in selections, f'{reader.name}: COMDAT section of {name} has no selection')
            (result.defined if selections[section] == COMDAT_NO_DUPLICATES else result.merged).add(name)
        elif name.startswith('.weak.'):
            # The fallback definition that GCC and Clang add for a weak symbol on Windows.
            result.merged.add(name)
        else:
            result.defined.add(name)
    return result


def read_elf(reader):
    check(reader.bytes(4, 2) == b'\x02\x01', f'{reader.name}: Unsupported ELF class or byte order')
    kind, = reader.unpack('H', 16)
    check(kind == 1, f'{reader.name}: Not a relocatable ELF object')
    start, = reader.unpack('Q', 40)
    entry, count = reader.unpack('HH', 58)
    check(start and entry == 64, f'{reader.name}: Missing ELF section table')

    def header(index):
        # type, offset, size, link
        values = reader.unpack('IIQQQQIIQQ', start + 64 * index)
        return values[1], values[4], values[5], values[6]

    # A very large object keeps its section count in the first header.
    sections = [header(index) for index in range(count or header(0)[2])]
    comdat, extended, tables = set(), {}, []
    for index, (section_type, offset, size, link) in enumerate(sections):
        if section_type == ELF_GROUP:
            words = reader.unpack(f'{size // 4}I', offset)
            if words and words[0] & 1:
                comdat.update(words[1:])
        elif section_type == ELF_SYMTAB_SHNDX:
            extended[link] = reader.unpack(f'{size // 4}I', offset)
        elif section_type == ELF_SYMTAB:
            tables.append(index)
    check(len(tables) == 1, f'{reader.name}: Expected one ELF symbol table')

    _, offset, size, link = sections[tables[0]]
    check(size % 24 == 0 and link < len(sections), f'{reader.name}: Invalid ELF symbol table')
    strings = reader.bytes(sections[link][1], sections[link][2])
    result = ObjectSymbols()
    for number in range(1, size // 24):
        name_offset, info, _, section, _, _ = reader.unpack('IBBHQQ', offset + 24 * number)
        name = reader.string(strings, name_offset)
        # Link time optimization keeps the real symbols in a form that cannot be read here.
        check(name != '__gnu_lto_slim', f'{reader.name}: Unsupported object format (link time optimization)')
        bind = info >> 4
        if bind == 0:
            continue
        check(bind in (ELF_GLOBAL, ELF_WEAK, ELF_UNIQUE), f'{reader.name}: Unsupported binding of symbol {name}')
        if section == ELF_XINDEX:
            check(number < len(extended.get(tables[0], ())), f'{reader.name}: Missing section index of symbol {name}')
            section = extended[tables[0]][number]
        if section == 0:
            if bind == ELF_GLOBAL:
                result.undefined.add(name)
        elif bind != ELF_GLOBAL or (section != ELF_COMMON and section in comdat):
            result.merged.add(name)
        else:
            result.defined.add(name)
    return result


def parse_object(data, name):
    """Return the external symbols of a COFF or ELF64 object; anything unreadable is an error, never empty."""
    reader = Reader(data, name)
    if data[:4] == b'\x7fELF':
        return read_elf(reader)
    if data[:4] == b'\0\0\xff\xff':
        version, machine = reader.unpack('HH', 4)
        check(version >= 2 and reader.bytes(12, 16) == BIGOBJ_CLASS and machine in COFF_MACHINES,
              f'{name}: Unsupported object format (link time code generation, import library or unknown machine)')
        section_count, table_start, symbol_count = reader.unpack('III', 44)
        return read_coff(reader, machine, section_count, 56, table_start, symbol_count, True)
    machine, = reader.unpack('H', 0)
    check(machine in COFF_MACHINES, f'{name}: Unsupported object format')
    section_count, _, table_start, symbol_count, optional, _ = reader.unpack('HIIIHH', 2)
    check(not optional, f'{name}: Unsupported object format (not an object file)')
    return read_coff(reader, machine, section_count, 20, table_start, symbol_count, False)


def read_object(path):
    return parse_object(Path(path).read_bytes(), path)


@dataclass
class Unit:
    """Objects that are compiled with one set of renames: a component instance or a shared utility folder."""

    label: str
    component: bool
    prefix: str
    # (source, object) of every file of the unit.
    objects: list
    # Positions of the shared folder units whose files belong to this component.
    shared: tuple = ()

    @property
    def title(self):
        return f'{"component" if self.component else "shared folder"} {self.label}'


def read_units(units):
    """Return the definitions as {symbol: {unit position: sources}} and the external uses of every unit."""
    definitions, uses = {}, []
    for position, unit in enumerate(units):
        defined, merged, undefined = set(), set(), set()
        for source, path in unit.objects:
            symbols = read_object(path)
            for name in symbols.defined:
                definitions.setdefault(name, {}).setdefault(position, []).append(str(source))
            defined |= symbols.defined
            merged |= symbols.merged
            undefined |= symbols.undefined
        uses.append(undefined - defined - merged)
    return definitions, uses


def colliding(definitions):
    return sorted(name for name, owners in definitions.items() if len(owners) > 1)


def plan_isolation(units):
    """Return the renames of every unit as {symbol: new name} and the report of what they separate."""
    definitions, uses = read_units(units)
    renames = [{} for _ in units]
    problems, direct = [], []

    def describe(owners):
        return ' and '.join(f'{units[position].title} ({", ".join(sources)})' for position, sources in owners.items())

    for name in colliding(definitions):
        try:
            identifier(name)
        except ValueError:
            objects = [str(path) for position in definitions[name] for _, path in units[position].objects]
            problems.append(f'Cannot isolate symbol {name}, which is not a C identifier; objects: {", ".join(objects)}')
            continue
        for position in definitions[name]:
            renames[position][name] = units[position].prefix + name

    # Names of a component's own shared folders follow their folder, before any use counts as foreign.
    for position, unit in enumerate(units):
        for name in sorted(uses[position]):
            owners = definitions.get(name, {})
            own = [shared for shared in unit.shared if shared in owners]
            if len(own) > 1:
                problems.append(f'{unit.title} uses {name}, which several of its shared folders define: '
                                f'{describe({shared: owners[shared] for shared in own})}')
            elif own:
                if name in renames[own[0]]:
                    renames[position][name] = renames[own[0]][name]
            elif len(owners) > 1:
                problems.append(f'{unit.title} uses {name}, which it does not define; it is defined by '
                                f'{describe(owners)}')
            elif owners:
                owner = units[next(iter(owners))]
                if unit.component and owner.component:
                    direct.append({'user': unit.label, 'symbol': name, 'owner': owner.label})
    check(not problems, '\n'.join(problems))

    isolated = []
    for name in colliding(definitions):
        isolated.append({'symbol': name, 'definitions': [
            {'component' if units[position].component else 'shared_folder': units[position].label,
             'renamed': renames[position][name], 'sources': sources}
            for position, sources in definitions[name].items()]})
    return renames, {'isolated': isolated, 'direct': direct}


def check_isolated(units):
    """Fail if the rebuilt objects still define a symbol twice."""
    remaining = colliding(read_units(units)[0])
    check(not remaining, f'Symbols are still defined by several components after renaming: {", ".join(remaining)}')


def rename_header(names):
    return ''.join(f'#define {name} {renamed}\n' for name, renamed in sorted(names.items()))
