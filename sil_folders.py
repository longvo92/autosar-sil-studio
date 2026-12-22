"""Embedded Coder output folders: find them, match them to component types and list what their code needs."""
from decimal import Decimal, InvalidOperation
import os
from pathlib import Path

from sil_contract import check
from sil_headers import STANDARD_HEADERS
from sil_sources import follow


SUFFIX = '_autosar_rtw'
SKIPPED = ('stub', 'slprj', 'html')
SHARED_UTILITIES = Path('slprj/autosar/_sharedutils')
# Documentation inside an element, which does not change what the component does.
NOTES = ('ADMIN-DATA', 'ANNOTATIONS', 'DESC', 'LONG-NAME', 'INTRODUCTION')
VARIABLES = ('EXPLICIT-INTER-RUNNABLE-VARIABLES', 'IMPLICIT-INTER-RUNNABLE-VARIABLES')


def folder_in(base, name, what):
    check(isinstance(name, str), f'Invalid {what} {name}')
    folder = (base / name).resolve()
    check(folder.is_dir() and (folder == base or base in folder.parents),
          f'Invalid {what} {name}: expected a folder in {base}')
    return folder


def relative(path, base):
    return path.relative_to(base).as_posix()


def codegen_folders(base, entries):
    """Return every *_autosar_rtw folder below the entries, in path order."""
    def stop(error):
        raise error

    found = set()
    for entry in entries:
        for parent, children, _ in os.walk(folder_in(base, entry, 'codegen folder'), onerror=stop):
            folder = Path(parent)
            if folder.name.endswith(SUFFIX):
                found.add(folder)
                children.clear()
            else:
                children[:] = [name for name in children if name.lower() not in SKIPPED]
    return sorted(found)


def component_types(node, tags, path=''):
    """Yield (AUTOSAR path, node) of the component types of one parsed file."""
    for child in node.children:
        short = child.one('SHORT-NAME', required=False)
        name = f'{path}/{short.text()}' if short else path
        if child.tag in tags:
            yield name, child
        elif child.tag in ('AR-PACKAGES', 'AR-PACKAGE', 'ELEMENTS'):
            yield from component_types(child, tags, name)


def references(node):
    return tuple(sorted((item.tag, item.content.strip()) for item in node.descendants() if item.tag.endswith('REF')))


def period(event):
    node = event.one('PERIOD', required=False)
    if node is None:
        return ''
    try:
        return str(Decimal(node.text()).normalize())
    except InvalidOperation:
        return node.text()


def contract(component):
    """What the generated code depends on, independent of UUIDs, documentation and element order."""
    ports = [(port.tag, port.name, tuple((item.tag, item.content.strip()) for item in port.children
                                         if item.tag.endswith('TREF')))
             for port in component.items('PORTS')]
    runnables, events, variables = [], [], []
    for behavior in component.items('INTERNAL-BEHAVIORS'):
        for runnable in behavior.items('RUNNABLES'):
            symbol = runnable.one('SYMBOL', required=False)
            accesses = [(container.tag, access.tag, references(access))
                        for container in runnable.children if container.tag not in NOTES
                        for access in container.children]
            runnables.append((runnable.name, symbol.text() if symbol else '', tuple(sorted(accesses))))
        events.extend((event.tag, event.name, period(event), references(event)) for event in behavior.items('EVENTS'))
        for tag in VARIABLES:
            variables.extend((tag, variable.name, tuple(item.content.strip() for item in variable.children
                                                        if item.tag == 'TYPE-TREF'))
                             for variable in behavior.items(tag))
    return {'ports': sorted(ports), 'runnables': sorted(runnables), 'events': sorted(events),
            'inter-runnable variables': sorted(variables)}


def differences(first, second):
    other = contract(second)
    return [section for section, content in contract(first).items() if content != other[section]]


class CodegenFolders:
    """The codegen folders of one project. Component ARXML files are read once and listed in inputs."""

    def __init__(self, base, entries, read, tags, inputs):
        self.base, self.entries, self.read, self.tags, self.inputs = base, entries, read, tags, inputs
        self.cache, self.found = {}, None

    def types(self, folder):
        if folder not in self.cache:
            types = {}
            for file in sorted(folder.glob('*_component.arxml')):
                self.inputs.add(file.resolve())
                types.update(component_types(self.read(file), self.tags))
            self.cache[folder] = types
        return self.cache[folder]

    def describe(self, folder):
        return f'{relative(folder, self.base)} ({", ".join(sorted(self.types(folder))) or "no component ARXML"})'

    def match(self, type_path):
        """Return the one folder whose component ARXML defines this type, and the type as it has it."""
        if self.found is None:
            self.found = codegen_folders(self.base, self.entries)
        matches = [folder for folder in self.found if type_path in self.types(folder)]
        check(matches, f'No codegen folder for component type {type_path}; found: '
                       f'{", ".join(map(self.describe, self.found)) or "no *" + SUFFIX + " folder"}')
        check(len(matches) == 1, f'Several codegen folders for component type {type_path}: '
                                 f'{", ".join(relative(folder, self.base) for folder in matches)}')
        return matches[0], self.types(matches[0])[type_path]

    def named(self, name, type_path):
        folder = folder_in(self.base, name, 'codegen folder')
        check(type_path in self.types(folder),
              f'Codegen folder {self.describe(folder)} does not contain component type {type_path}')
        return folder, self.types(folder)[type_path]


def shared_utilities(folder, base):
    """Return the nearest shared utilities folder from the codegen folder up to the base folder."""
    for parent in (folder, *folder.parents):
        if (parent / SHARED_UTILITIES).is_dir():
            return (parent / SHARED_UTILITIES).resolve()
        if parent == base:
            break
    return None


def code_spec(folder, component_name, shared, base):
    """Return the manifest entries that build the code of one folder; only needed shared files are listed."""
    header = f'Rte_{component_name}.h'
    sources = sorted(path for path in folder.iterdir()
                     if path.is_file() and path.suffix.lower() == '.c' and path.name.lower() != 'ert_main.c')
    check(sources, f'No C sources in codegen folder {relative(folder, base)}')
    includes = [folder, shared] if shared else [folder]

    def companions(source, text):
        if shared is None:
            return
        # A shared utility header brings its source; pooled constants have no header of their own.
        if source.parent == shared and source.suffix.lower() == '.h' and source.with_suffix('.c').is_file():
            yield source.with_suffix('.c')
        if 'rtCP_' in text and (shared / 'const_params.c').is_file():
            yield shared / 'const_params.c'

    reached = follow(sources, includes, {*STANDARD_HEADERS, 'Rte_Type.h', header}, companions)
    spec = {'sources': [relative(path, base) for path in sources], 'header': header,
            'includes': [relative(path, base) for path in includes]}
    used = sorted(path for path in reached.files if path.parent == shared and path.suffix.lower() == '.c')
    if used:
        spec['shared_sources'] = [relative(path, base) for path in used]
    return spec
