"""Shared native replay and build contracts."""
from dataclasses import dataclass, field
import math
from pathlib import Path
import re
import struct


INTEGER_RANGES = {'uint8': (0, 255), 'uint16': (0, 65535), 'uint32': (0, 4294967295), 'sint8': (-128, 127),
                  'sint16': (-32768, 32767), 'sint32': (-2147483648, 2147483647), 'boolean': (0, 1)}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def identifier(name):
    check(isinstance(name, str) and re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', name),
          f'Invalid identifier {name}')
    return name


def number(value, limit=65535):
    check(isinstance(value, (int, str)) and str(value).isascii()
          and str(value).isdigit() and 0 <= int(value) <= limit, f'Invalid value {value}')
    return int(value)


def integer(value, minimum, maximum):
    """Parse a signed or unsigned integer within an inclusive range."""
    check(isinstance(value, (int, str)) and not isinstance(value, bool)
          and re.fullmatch(r'-?[0-9]+', str(value)) and minimum <= int(value) <= maximum, f'Invalid value {value}')
    return int(value)


def real_number(value):
    check(isinstance(value, (int, float, str)) and not isinstance(value, bool)
          and (not isinstance(value, str) or re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', value)),
          f'Invalid floating value {value}')
    try:
        result = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f'Invalid floating value {value}') from exc
    check(math.isfinite(result), f'Nonfinite floating value {value}')
    return result


def float32_number(value):
    """Round a finite decimal value to the native IEEE 754 binary32 contract."""
    result = real_number(value)
    try:
        rounded = struct.unpack('<f', struct.pack('<f', result))[0]
    except OverflowError as exc:
        raise ValueError(f'float32 value out of range {value}') from exc
    check(math.isfinite(rounded), f'float32 value out of range {value}')
    return rounded


def source_paths(path, names, base=None):
    """Resolve C sources below base, which is the manifest folder unless the manifest names a root."""
    base = (base or path.parent).resolve()
    check(isinstance(names, list), 'Invalid source list')
    files = []
    for name in names:
        check(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_./-]+\.c', name), f'Invalid source path {name}')
        source = (base / name).resolve()
        check(source.is_file() and base in source.parents, f'Invalid source {name}')
        files.append(source)
    check(files and len(set(files)) == len(files), 'Missing or duplicate source')
    return files


def unique_object(pairs):
    """JSON object hook that refuses duplicate names before they can be overwritten."""
    obj = {}
    for key, value in pairs:
        check(key not in obj, f'Duplicate manifest key {key}')
        obj[key] = value
    return obj


def keys(obj, required, optional=()):
    check(isinstance(obj, dict) and set(required) <= obj.keys()
          and obj.keys() <= set(required) | set(optional), f'Invalid manifest object {obj}')


def mapping(obj):
    check(isinstance(obj, dict), 'Expected manifest object')
    return obj


TYPE_HEADER = ['#pragma once', '#include <stdint.h>', 'typedef uint8_t uint8;',
               'typedef uint16_t uint16;', 'typedef uint32_t uint32;', 'typedef int8_t sint8;',
               'typedef int16_t sint16;', 'typedef int32_t sint32;', 'typedef uint8_t boolean;',
               'typedef float float32;',
               'typedef uint8_t Std_ReturnType;', '#define E_OK 0u', '#define E_NOT_OK 1u']


class ScalarRange:
    """Value domain of a scalar: float32 has no integer limit and a negative minimum means signed."""

    @property
    def is_float(self):
        return self.limit is None

    @property
    def signed(self):
        return self.minimum < 0


@dataclass(frozen=True)
class ReplayField(ScalarRange):
    storage: str
    limit: int | None = 65535
    required: bool = False
    available: str | None = None
    width: int = 2
    minimum: int = 0

    @property
    def row_code(self):
        """struct code of this field in a dataset row; the C runtime derives its size from the same width."""
        if self.is_float:
            return 'f'
        code = 'i' if self.width == 4 else 'h'
        return code if self.signed else code.upper()


@dataclass(frozen=True)
class Event:
    symbol: str
    period: int | None = None
    offset: int = 0


@dataclass(frozen=True)
class SourceGroup:
    sources: list[Path]
    include_dir: str | None = None
    # Include folders outside the generated project.
    includes: tuple[Path, ...] = ()
    # Generated application code: its warnings are not errors, a call to an undeclared function is.
    foreign: bool = False
    # The instance or shared folder of a separately compiled group, whose globals can be renamed.
    name: str = ''
    # Positions in the group list of the shared folders whose files belong to this component.
    shared: tuple[int, ...] = ()


@dataclass
class ProjectCode:
    headers: dict[str, list[str]]
    code: list[str]
    fields: dict[str, ReplayField]
    groups: list[SourceGroup]
    events: list[Event]
    before_dispatch: str | None = None
    # Open ends of a composition that a scenario may leave to their constant values.
    assumptions: list[dict] = field(default_factory=list)
    # External inputs, recorded values and schedule of a composition; a legacy manifest has none.
    model: dict | None = None
    # (C storage, C variable that says whether it holds a value) of every recorded column of the model.
    records: list[tuple[str, str | None]] = field(default_factory=list)
    # Comparison tolerances of expected fields from the policy file.
    tolerances: dict = field(default_factory=dict)
    # What a debug build can stop at; empty for every other build.
    debug: list = field(default_factory=list)
