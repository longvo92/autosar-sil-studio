"""What C sources include: for fingerprints, memory map files and missing-header reports."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import re


INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*(?:"([^"\r\n]+)"|<([^>\r\n]+)>)', re.MULTILINE)
# The name of the header is in a macro, so only the preprocessor knows it.
MACRO_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+[A-Za-z_]', re.MULTILINE)
DEFINED_NAME = re.compile(r'^[ \t]*#[ \t]*define[ \t]+\w+[ \t]+(?:"([^"\r\n]+)"|<([^>\r\n]+)>)', re.MULTILINE)
NATIVE_SUFFIXES = {'.c', '.h', '.hpp', '.hxx', '.inc', '.inl', '.def'}
# String and character literals are matched so that comment markers inside them are left alone.
LITERAL_OR_COMMENT = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|//[^\n]*|/\*.*?\*/', re.DOTALL)
C_LIBRARY = frozenset(f'{name}.h' for name in (
    'assert', 'complex', 'ctype', 'errno', 'fenv', 'float', 'inttypes', 'iso646', 'limits', 'locale', 'math', 'setjmp',
    'signal', 'stdalign', 'stdarg', 'stdatomic', 'stdbool', 'stddef', 'stdint', 'stdio', 'stdlib', 'stdnoreturn',
    'string', 'tgmath', 'threads', 'time', 'uchar', 'wchar', 'wctype'))


@dataclass
class Reached:
    # The sources themselves and every header found from them.
    files: list = field(default_factory=list)
    # Memory map headers that no folder provides.
    memory_maps: list = field(default_factory=list)
    # (file, line, name) of quoted includes that no folder provides.
    unresolved: list = field(default_factory=list)
    # Files that an include through a macro may select. They only count for fingerprints: most are not used.
    candidates: list = field(default_factory=list)


def code_text(path):
    """Return the text without comments; line numbers stay."""
    def blank(match):
        token = match.group()
        return token if token[0] in '"\'' else ' ' + '\n' * token.count('\n')

    return LITERAL_OR_COMMENT.sub(blank, path.read_text(encoding='utf-8-sig', errors='replace'))


def used_names(files, prefix):
    """The identifiers with a prefix in the code of the files, or None if the preprocessor may put them together."""
    found = set()
    for path in files:
        text = code_text(path)
        if re.search(rf'\b{prefix}\w*\s*##', text):
            return None
        found.update(re.findall(rf'\b{prefix}\w*', text))
    return found


def memory_map(name):
    return '/' not in name and '\\' not in name and (name == 'MemMap.h' or name.endswith('_MemMap.h'))


def selectable(files, folders):
    """Return every file that an include through a macro in one of the files may select, with what it includes."""
    places = list(dict.fromkeys([*(path.parent.resolve() for path in files), *folders]))
    found = set()
    for place in places:
        for parent, children, names in os.walk(place):
            children[:] = [name for name in children if name != '.git']
            found.update((Path(parent) / name).resolve() for name in names
                         if Path(name).suffix.lower() in NATIVE_SUFFIXES - {'.c'})
    # A macro can also name a file with another suffix or outside the folders.
    for path in files:
        for match in DEFINED_NAME.finditer(code_text(path)):
            name = match.group(1) or match.group(2)
            found.update((place / name).resolve() for place in places if (place / name).is_file())
    pending = sorted(found)
    while pending:
        source = pending.pop()
        for match in INCLUDE.finditer(code_text(source)):
            name = match.group(1) or match.group(2)
            for place in (source.parent, *folders):
                path = (place / name).resolve()
                if path.is_file() and path not in found:
                    found.add(path)
                    pending.append(path)
    return sorted(found - set(files))


def follow(sources, folders, generated=(), companions=None):
    """Follow includes from the sources.

    A quoted include is looked up next to the including file, then in the folders, which follow the compiler's
    include order. Names in generated are supplied by the build. companions may add files that a reached file
    brings along, such as the source of a shared utility header.
    """
    result = Reached()
    pending = list(sources)
    seen = set(pending)
    through_macro = False

    def add(path):
        if path not in seen:
            seen.add(path)
            pending.append(path)

    while pending:
        source = pending.pop(0)
        result.files.append(source)
        text = code_text(source)
        through_macro = through_macro or MACRO_INCLUDE.search(text) is not None
        for match in INCLUDE.finditer(text):
            quoted = match.group(1) is not None
            name = match.group(1) or match.group(2)
            found = source.parent / name if quoted else None
            if found is None or not found.is_file():
                if name in generated:
                    continue
                found = next((folder / name for folder in folders if (folder / name).is_file()), None)
            if found is not None:
                add(found.resolve())
            elif memory_map(name):
                if name not in result.memory_maps:
                    result.memory_maps.append(name)
            elif quoted and name not in C_LIBRARY:
                result.unresolved.append((source, text.count('\n', 0, match.start()) + 1, name))
        for extra in companions(source, text) if companions else ():
            add(extra)
    if through_macro:
        result.candidates = selectable(result.files, folders)
    return result


def explicit_paths(flags):
    """Return the existing absolute files and folders that compiler or linker arguments name."""
    index = 0
    while index < len(flags):
        flag = flags[index]
        for prefix in ('-isystem', '-include', '-I', '/FI', '/I'):
            if flag.startswith(prefix):
                value = flag[len(prefix):]
                if not value and index + 1 < len(flags):
                    index += 1
                    value = flags[index]
                path = Path(value)
                if path.is_absolute() and path.exists():
                    yield path.resolve()
                break
        else:
            path = Path(flag)
            if path.is_absolute() and path.is_file():
                yield path.resolve()
        index += 1
