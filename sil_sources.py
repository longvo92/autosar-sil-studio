"""What C sources include: for fingerprints, memory map files and missing-header reports."""
from dataclasses import dataclass, field
from pathlib import Path
import re


INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]*(?:"([^"\r\n]+)"|<([^>\r\n]+)>)', re.MULTILINE)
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


def follow(sources, folders, generated=(), companions=None):
    """Follow includes from the sources.

    A quoted include is looked up next to the including file, then in the folders, which follow the compiler's
    include order. Names in generated are supplied by the build. companions may add files that a reached file
    brings along, such as the source of a shared utility header.
    """
    result = Reached()
    pending = list(sources)
    seen = set(pending)

    def add(path):
        if path not in seen:
            seen.add(path)
            pending.append(path)

    while pending:
        source = pending.pop(0)
        result.files.append(source)
        text = code_text(source)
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
