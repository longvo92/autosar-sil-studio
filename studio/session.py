"""What the window needs around the command line, without Qt: folders, arguments, scenarios and messages."""
import csv
from dataclasses import dataclass, field, replace
from functools import lru_cache
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

from sil_casetable import is_case_csv
from sil_debug_code import WORKSPACE


ROOT = Path(__file__).resolve().parents[1]
HOME_VARIABLE = 'ASW_SIL_STUDIO_HOME'
TOOLS_ADVICE = ('Install Visual Studio 2022 Build Tools with MSVC, the Windows SDK and "C++ CMake tools for '
                'Windows", then run again. The application needs a C compiler; it does not contain one.')
# Messages of a build that finds no C compiler or no CMake.
NO_COMPILER = ('CMake was not found', 'CMAKE_C_COMPILER not set', 'No CMAKE_C_COMPILER',
               'Compiler or build tool unavailable', 'could not find any instance of Visual Studio',
               'unable to find a build program', 'is not a full path to an existing compiler tool')
BUILD_ERROR = re.compile(r'(\b(fatal )?error [A-Z]+[0-9]+\b|:[0-9]+(:[0-9]+)?: (fatal )?error:|\bLINK : fatal error)')
# What the columns of a CSV scenario start with.
SCENARIO_FIELDS = ('set.', 'expect.', 'status.', 'out.')
# Lines of the engine output that show how far a run is; CMake and MSBuild print them.
BUILD_STARTED = re.compile(r'^(-- |Build cache miss |MSBuild version )', re.MULTILINE)
REPLAY_STARTED = re.compile(r'^(Build cache hit |Assumptions for )|sil_demo\.vcxproj -> '
                            r'|Linking C executable \S*sil_demo', re.MULTILINE)
MAX_RECENT = 10
# Where new projects are proposed, below the Documents folder; the variable replaces that folder.
PROJECTS_FOLDER = 'ASW SIL'
DOCUMENTS_VARIABLE = 'ASW_SIL_STUDIO_DOCUMENTS'
BASELINE_SUFFIX = '.silbase'
# Where baselines go next to a project, unless the user chooses another folder.
BASELINE_FOLDER = 'baselines'
# Where test cases go next to a project, unless the user chooses another folder.
TEST_FOLDER = 'tests'
# Files that the program which Windows assigned to them only shows; anything else might be run by it.
VIEWABLE = ('.c', '.h', '.arxml', '.json', '.csv')
# A message of MSVC, and one of GCC, Clang or the ARXML reader, that names a source or ARXML file and a line.
MSVC_LOCATION = re.compile(r'^\s*(?:\d+>)?(?P<file>.+?\.(?:c|h|arxml))\((?P<line>\d+)(?:,(?P<column>\d+))?(?:-\d+)?\)'
                           r'\s*:\s*(?P<message>(?:fatal )?error\b.*)$', re.IGNORECASE)
COLON_LOCATION = re.compile(r'^\s*(?:FAIL )?(?P<file>(?:[A-Za-z]:)?[^:]+\.(?:c|h|arxml)):(?P<line>\d+):'
                            r'(?:(?P<column>\d+):)?\s*(?!\d+:|warning\b|note\b)(?P<message>\S.*)$', re.IGNORECASE)
ARXML_PROBLEM = re.compile(r'\.arxml:[0-9]+: ')


def home_folder():
    """Where the application keeps its settings, generated files and results."""
    chosen = os.environ.get(HOME_VARIABLE)
    if chosen:
        return Path(chosen).resolve()
    local = os.environ.get('LOCALAPPDATA')
    return Path(local) / 'AswSilStudio' if local else Path.home() / '.asw-sil-studio'


def project_id(project):
    return hashlib.sha256(os.path.normcase(str(Path(project).resolve())).encode('utf-8')).hexdigest()[:12]


def project_folder(project):
    """The folder for the work directory and the result of one project; kept short for native build paths."""
    return home_folder() / project_id(project)


def engine_command(arguments):
    """The command line as a user would start it, or the packaged executable in its place."""
    if getattr(sys, 'frozen', False):
        return [sys.executable, '--cli', *map(str, arguments)]
    executable = Path(sys.executable)
    # pythonw has no standard streams of its own; the console interpreter next to it behaves like a terminal.
    if executable.name.lower() == 'pythonw.exe' and executable.with_name('python.exe').is_file():
        executable = executable.with_name('python.exe')
    return [str(executable), str(ROOT / 'sil.py'), *map(str, arguments)]


def engine_environment():
    """Extra environment of a child process: readable output and no build servers that outlive a stopped run."""
    return {'PYTHONUTF8': '1', 'PYTHONUNBUFFERED': '1', 'MSBUILDDISABLENODEREUSE': '1', 'VSLANG': '1033',
            '_MSPDBSRV_ENDPOINT_': f'asw-sil-studio-{os.getpid()}'}


@dataclass
class RunSettings:
    """The settings of a run that the window offers, and no more."""

    warmup_ms: str = ''
    policy: str = ''
    cflags: list = field(default_factory=list)
    # For test cases that give none: SIGNAL=VALUE texts, and milliseconds.
    tolerances: list = field(default_factory=list)
    time_tolerance_ms: str = ''

    def arguments(self):
        result = []
        if self.warmup_ms:
            result += ['--warmup-ms', self.warmup_ms]
        if self.policy:
            result += ['--policy', self.policy]
        result += [f'--cflag={flag}' for flag in self.cflags]
        result += [f'--tolerance={text}' for text in self.tolerances]
        if self.time_tolerance_ms:
            result += ['--time-tolerance-ms', self.time_tolerance_ms]
        return result


def check_arguments(project, scenario, report, work, cflags=()):
    """The arguments that let the command line report how a log scenario sets the inputs.

    work is a folder of the caller: one that the command line made itself would stay when it is stopped.
    """
    return [project, '--work-dir', work, '--scenario', scenario, '--check-log', report, *(f'--cflag={flag}' for flag in cflags)]


def fitting_settings(project, settings, warmup, tolerances):
    """The settings without those that the command line rejects for the scenarios of a run."""
    if not warmup:
        settings = replace(settings, warmup_ms='')
    if not tolerances:
        settings = replace(settings, tolerances=[], time_tolerance_ms='')
    if settings.policy and not Path(settings.policy).is_absolute():
        # A relative path means the project folder, not wherever the application was started.
        settings = replace(settings, policy=str(Path(project).parent / settings.policy))
    return settings


def suite_arguments(project, folder, results, settings, kinds, *, baseline=None, save_baseline=None, only=None,
                    report=None):
    """The arguments of a run of the tests in a folder; kinds are those of the tests that will run."""
    settings = fitting_settings(project, settings, bool(kinds & {'CSV scenario', 'BLF mapping'}), 'test case' in kinds)
    work = project_folder(project)
    arguments = [project, '--work-dir', work / 'w', '--cache-dir', work / 'c', '--suite', folder, '--save-results',
                 results, *settings.arguments()]
    arguments += [f'--test={name}' for name in only or ()]
    if report:
        arguments += ['--html', report]
    if baseline:
        arguments += ['--baseline', baseline]
    if save_baseline:
        arguments += ['--save-baseline', save_baseline]
    return arguments


def run_arguments(project, scenario, result, settings, *, baseline=None, save_baseline=None):
    """The arguments of one run of the command line."""
    folder = project_folder(project)
    settings = fitting_settings(project, settings, takes_warmup(Path(scenario)), is_test_case(Path(scenario)))
    arguments = [project, '--work-dir', folder / 'w', '--cache-dir', folder / 'c', '--scenario', scenario,
                 '--save-result', result, '--quiet', *settings.arguments()]
    if baseline:
        arguments += ['--baseline', baseline]
    if save_baseline:
        arguments += ['--save-baseline', save_baseline]
    return arguments


def testcase_folder(project):
    """The work directory in which the engine reads a project for the test case window, apart from that of the runs."""
    return project_folder(project) / 'e'


def generate_arguments(project, work, cflags=()):
    return [project, '--stage', 'generate', '--work-dir', work, *(f'--cflag={flag}' for flag in cflags)]


def convert_arguments(project, scenario, target, cflags=()):
    """The arguments that write the inputs of a log scenario as a test case."""
    return [project, '--work-dir', testcase_folder(project), '--log-to-test', scenario, '--output', target,
            *(f'--cflag={flag}' for flag in cflags)]


def free_name(path):
    """The path itself, or with a number if that file exists."""
    number, found = 1, path
    while found.exists():
        number += 1
        found = path.with_name(f'{path.stem}-{number}{path.suffix}')
    return found


def debug_arguments(project, scenario, settings, name, time_ms):
    """The arguments that prepare a debug session; its work directory is separate from that of the runs."""
    return [project, '--work-dir', project_folder(project) / 'd', '--scenario', scenario,
            *(f'--cflag={flag}' for flag in settings.cflags), '--debug', name, '--debug-ms', time_ms]


def debug_workspace(project):
    return project_folder(project) / 'd' / 'debug' / WORKSPACE


def find_vscode():
    """Return the program of VS Code, or None. The command on PATH is a script that would open a console."""
    script = shutil.which('code')
    places = [Path(script).resolve().parents[1]] if script else []
    places += [Path(os.environ[name]) / part for name, part in (('LOCALAPPDATA', 'Programs/Microsoft VS Code'),
                                                                ('ProgramFiles', 'Microsoft VS Code'))
               if os.environ.get(name)]
    return next((place / 'Code.exe' for place in places if (place / 'Code.exe').is_file()), None)


def open_vscode(program, *arguments):
    """Start VS Code with a workspace, which is shown in its window if it is already open, or with -g and a place."""
    # Set inside a terminal of VS Code, this would make the program run as plain Node.js.
    environment = {name: value for name, value in os.environ.items() if name.upper() != 'ELECTRON_RUN_AS_NODE'}
    subprocess.Popen([str(program), *map(str, arguments)], env=environment, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def run_phase(output):
    """'generate', 'build' or 'replay' for the engine output of a run so far, None if it does not tell."""
    if REPLAY_STARTED.search(output):
        return 'replay'
    if BUILD_STARTED.search(output):
        return 'build'
    # The command line starts with the generation, which prints nothing.
    return None if output.strip() else 'generate'


def elapsed_text(seconds):
    return f'{int(seconds) // 60}:{int(seconds) % 60:02}'


def add_recent(paths, path):
    """The recent projects with path first, at most ten and none of them twice."""
    def key(item):
        return os.path.normcase(os.path.abspath(item))

    return [str(path), *(item for item in paths if key(item) != key(path))][:MAX_RECENT]


def project_title(path):
    """The short name of a project; project.json says nothing, its folder does."""
    path = Path(path)
    return path.parent.name if path.name.lower() == 'project.json' else path.name


def is_project_data(data):
    return isinstance(data, dict) and bool({'components', 'arxml', 'cells'} & data.keys())


def legacy(data):
    """A hand-written manifest of cells and bindings, which has no composition that a result could describe."""
    return 'cells' in data and not {'components', 'arxml'} & data.keys()


def readiness(data, scenario):
    """(what kind of project it is, whether it can run here), from what the project file itself says.

    Sources, compiler and ARXML are not looked at; the engine names what is wrong with them.
    """
    if legacy(data):
        return ('Legacy manifest, without a composition',
                'Not supported here: ASW SIL Studio shows results of composition projects. Run it on the command line: '
                'python sil.py PROJECT.json')
    components, signals, schedule = (data.get(name) for name in ('components', 'signals', 'schedule'))
    if isinstance(components, dict):
        parts = [(len(components), 'component')]
        parts += [(len(items), word) for items, word in ((signals, 'signal'), (schedule, 'runnable'))
                  if isinstance(items, (dict, list))]
        kind = 'Manifest: ' + ', '.join(f'{count} {word}{"" if count == 1 else "s"}' for count, word in parts)
    else:
        kind = 'ARXML composition; its components are known after the first run'
    return kind, 'Ready to run' if scenario else 'No scenario yet'


def is_scenario_data(data):
    return isinstance(data, dict) and ('log' in data or 'blf' in data or 'steps' in data)


def is_scenario_header(header):
    # The export of the scope also starts with time_ms.
    return bool(header) and header[0] == 'time_ms' and all(name.startswith(SCENARIO_FIELDS) for name in header[1:])


def csv_header(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return next(csv.reader(stream), [])


def drop_kind(path):
    """What a dropped path is: 'folder', 'project', 'scenario', 'log' or None. An unreadable file is an error."""
    path = Path(path)
    if path.is_dir():
        return 'folder'
    suffix = path.suffix.lower()
    try:
        if not path.is_file():
            raise OSError('there is no such file')
        if suffix == '.blf':
            return 'log'
        if suffix == '.json':
            data = json.loads(path.read_text(encoding='utf-8-sig'))
            return 'project' if is_project_data(data) else 'scenario' if is_scenario_data(data) else None
        if suffix == '.csv':
            return 'scenario' if is_case_csv(path) or is_scenario_header(csv_header(path)) else None
    except (OSError, ValueError, csv.Error) as exc:
        raise ValueError(f'Cannot read {path}: {exc}') from exc
    return None


def read_project(path):
    """Return the project JSON; only what the window itself shows is taken from it."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise ValueError(f'Cannot read the project {path}: {exc}') from exc
    if not is_project_data(data):
        raise ValueError(f'{path} is not a project file. Choose a project.json, or create one with New from codegen '
                         'folder.')
    return data


@lru_cache(maxsize=64)
def _json_keys(path, _changed, _size):
    try:
        if path.suffix.lower() == '.csv':
            return frozenset(['steps'] if is_case_csv(path) else [])
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError, csv.Error):
        return frozenset()
    return frozenset(data) if isinstance(data, dict) else frozenset()


def json_keys(path):
    """The names at the top of a JSON file, "steps" for a CSV test case, none for others; read again
    only after its time or size changed.

    The buttons ask with every click, and a test case that was made from a log has megabytes.
    """
    path = Path(path)
    if path.suffix.lower() not in ('.json', '.csv'):
        return frozenset()
    try:
        status = path.stat()
    except OSError:
        return frozenset()
    return _json_keys(path, status.st_mtime_ns, status.st_size)


def is_log_scenario(path):
    return 'log' in json_keys(path)


def takes_warmup(path):
    """Whether the warm-up of the run settings applies: a log scenario has its own, a test case needs none."""
    return not json_keys(path) & {'log', 'steps'}


def is_test_case(path):
    """Whether a scenario file is a test case; the tolerances of the run settings are for those only."""
    return 'steps' in json_keys(path)


LONG_TEST_CASE = re.compile(rb'"steps"\s*:\s*\[\s*\{\s*"time_ms"\s*:')


def is_scenario(path):
    """Whether a file in a project or codegen folder looks like a scenario."""
    try:
        if path.suffix.lower() == '.csv':
            return is_case_csv(path) or is_scenario_header(csv_header(path))
        if path.suffix.lower() == '.json':
            if path.stat().st_size > 100_000:
                # Of the scenarios only a test case is long, and reading every large file would take too long.
                with path.open('rb') as stream:
                    return LONG_TEST_CASE.search(stream.read(20_000)) is not None
            return is_scenario_data(json.loads(path.read_text(encoding='utf-8-sig')))
    except (OSError, ValueError, csv.Error):
        return False
    return False


def find_scenarios(project, data, extra=()):
    """The default scenario of the project, the scenarios next to it and its codegen root, and chosen files."""
    project = Path(project)
    found = []
    if isinstance(data.get('scenario'), str):
        found.append((project.parent / data['scenario']).resolve())
    folders = [project.parent]
    if isinstance(data.get('root'), str):
        folders.append((project.parent / data['root']).resolve())
    for folder in dict.fromkeys(folders):
        if folder.is_dir():
            found.extend(path.resolve() for path in sorted(folder.iterdir())
                         if path.is_file() and path.resolve() != project.resolve() and is_scenario(path))
    found.extend(Path(path).resolve() for path in extra if Path(path).is_file())
    return list(dict.fromkeys(found))


def error_summary(output):
    """Return (one line that names the problem, the lines that give file and line) of a failed command."""
    lines = [line.rstrip() for line in output.splitlines()]
    if any(marker in line for line in lines for marker in NO_COMPILER):
        return f'No C compiler or CMake was found. {TOOLS_ADVICE}', \
            [line for line in lines if any(marker in line for marker in NO_COMPILER)]
    build = [re.sub(r' \[[^\[\]]*\.vcxproj\]$', '', line).strip() for line in lines if BUILD_ERROR.search(line)]
    if build:
        build = list(dict.fromkeys(build))
        return build[0], build
    arxml = [line.removeprefix('FAIL ').strip() for line in lines if ARXML_PROBLEM.search(line)]
    if arxml:
        headline = arxml[0] if len(arxml) == 1 else f'{len(arxml)} problems in the ARXML, first: {arxml[0]}'
        return headline, arxml
    for position, line in enumerate(lines):
        if line.startswith(('FAIL ', 'ERROR:')) and 'returned non-zero exit status' not in line:
            detail = [line.removeprefix('FAIL ')]
            detail += [text.strip() for text in lines[position + 1:position + 30] if text.startswith('  ')]
            headline = detail[0]
            if re.match(r'[0-9]+ problems found', headline) and len(detail) > 1:
                headline = f'{headline}: {detail[1]}'
            return headline, detail
    if any(line.startswith('Traceback ') for line in lines):
        last = next(line for line in reversed(lines) if line)
        return f'The engine stopped unexpectedly: {last}', [last]
    last = next((line for line in reversed(lines) if line), 'The command ended without output')
    return last.removeprefix('FAIL '), [last]


SCENARIO_PROBLEM = re.compile(r'(?:^FAIL |: )(?:Unknown field (?P<field>.+)|(?P<fields>[0-9]+) unknown fields'
                              r'|(?P<count>[0-9]+) problems found in the log scenario'
                              r'|(?P<test>[0-9]+) problems? in the test case'
                              r'|Missing service response: (?P<responses>.+)|(?P<input>Input \S+: .+))$')


def scenario_problems(output):
    """What a failed run found wrong with its scenario: (headline, [(name, problem, similar names)]), or None if it
    failed for another reason."""
    lines = output.splitlines()
    for position, line in enumerate(lines):
        found = SCENARIO_PROBLEM.search(line) if line.startswith('FAIL ') else None
        if found is None:
            continue
        details = []
        for text in lines[position + 1:]:
            if not text.startswith('  '):
                break
            details.append(text.strip())
        if found['responses']:
            rows = [(name, 'service response is missing', '') for name in found['responses'].split(', ')]
            return f'{len(rows)} service response{"s are" if len(rows) > 1 else " is"} missing in the scenario', rows
        if found['test']:
            count = int(found['test'])
            rows = [(where, problem, '') if problem else ('', where, '')
                    for where, _, problem in (text.partition(': ') for text in details)]
            return f'{count} problem{"s" if count != 1 else ""} in the test case', rows
        if found['field'] or found['fields']:
            rows = []
            for text in [found['field']] if found['field'] else details:
                name, _, similar = text.partition(' (similar: ')
                rows.append((name, 'no such column in this project', similar.removesuffix(')')))
            return (f'{len(rows)} columns of the scenario do not fit this project' if len(rows) != 1
                    else f'The column {rows[0][0]} does not fit this project'), rows
        rows = []
        for text in [found['input']] if found['input'] else details:
            named = re.match(r'(?:Input (\S+):|Service (\S+)) (.+)$', text)
            name, problem = (named[1] or named[2], named[3]) if named else ('', text)
            problem, _, similar = problem.partition('; similar inputs: ')
            rows.append((name, problem, similar))
        return f'{len(rows)} problem{"s" if len(rows) != 1 else ""} in the log scenario', rows
    return None


@dataclass(frozen=True)
class Location:
    """Where a message points to."""

    file: str
    line: int
    column: int | None
    message: str

    @property
    def place(self):
        """FILE:LINE:COLUMN, as VS Code takes it."""
        return f'{self.file}:{self.line}' + (f':{self.column}' if self.column else '')

    @property
    def short(self):
        """The file without its folder, which the message is read with."""
        name = re.split(r'[\\/]', self.file)[-1]
        return f'{name} line {self.line}: {self.message}'


def source_location(lines):
    """The first of the lines that names a source or ARXML file and a line, as a Location, or None."""
    for line in lines:
        line = re.sub(r' \[[^\[\]]*\.vcxproj\]$', '', line.rstrip())
        found = MSVC_LOCATION.match(line) or COLON_LOCATION.match(line)
        if found:
            column = found['column']
            return Location(found['file'].strip(), int(found['line']), int(column) if column else None,
                            found['message'].strip())
    return None


def error_locations(lines):
    """The different places that the lines name, in their order."""
    found = (source_location([line]) for line in lines)
    return list(dict.fromkeys(location for location in found if location is not None))


# What a build tool puts for a letter that its code page lacks, and what stands for a byte that cannot be read.
UNREADABLE = ('?', '\ufffd')


def find_file(path, base):
    """The file that the path of a message means, or None. MSBuild writes in the code page of the console; every
    letter that got lost there is taken for any one character, as long as only one name fits."""
    file = Path(base) / path
    if not any(mark in str(path) for mark in UNREADABLE):
        return file if file.is_file() else None
    found = Path(file.parts[0])
    for part in file.parts[1:]:
        if not any(mark in part for mark in UNREADABLE):
            found /= part
            continue
        pattern = re.compile(''.join('.' if letter in UNREADABLE else re.escape(letter) for letter in part),
                             re.IGNORECASE)
        try:
            matches = [entry for entry in found.iterdir() if pattern.fullmatch(entry.name)]
        except OSError:
            return None
        if len(matches) != 1:
            return None
        found = matches[0]
    return found if found.is_file() else None


def viewable(path):
    """What to hand to the program that Windows assigned: the file if opening it cannot run it, else its folder."""
    path = Path(path)
    return path if path.suffix.lower() in VIEWABLE else path.parent


def default_test_folder(project):
    """Where the test cases of a project are kept unless the user chooses another folder."""
    return Path(project).parent / TEST_FOLDER


def default_baseline_folder(project):
    return Path(project).parent / BASELINE_FOLDER


def baseline_file(folder, scenario):
    """The file that the command line writes and reads for a scenario."""
    return Path(folder) / f'{Path(scenario).stem}{BASELINE_SUFFIX}'


def find_baselines(project, scenario, used=(), below=''):
    """The folders that hold a baseline of a scenario: the folder next to the project, its own subfolders, and the
    folders used before. No tree is walked deeper than that. below is the folder of a test inside its suite, which the
    baselines of a suite repeat."""
    base = default_baseline_folder(project)
    folders = [base]
    if base.is_dir():
        try:
            folders += sorted(path for path in base.iterdir() if path.is_dir())
        except OSError as exc:
            raise ValueError(f'Cannot read {base}: {exc}') from exc
    folders += [Path(folder) for folder in used]
    unique = {os.path.normcase(os.path.abspath(folder)): Path(os.path.abspath(folder)) for folder in folders}
    return [folder for folder in unique.values() if baseline_file(folder / below, scenario).is_file()]


def writable_folder(folder):
    """Create a folder if it is missing and say whether a file can be written into it."""
    try:
        Path(folder).mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def inside(path, folder):
    """Whether a path is a folder or lies below it."""
    return Path(path).resolve().is_relative_to(Path(folder).resolve())


def propose_project(documents, composition):
    """Documents/ASW SIL/<composition>/project.json, or <composition> 2 and so on where that folder exists. The folder
    does not exist yet, so that the one who creates it knows that it is its own."""
    name = re.sub(r'[<>:"/\\|?*]', '_', composition.rstrip('/').rpartition('/')[2])
    base = Path(documents) / PROJECTS_FOLDER
    number = 1
    while True:
        folder = base / (name if number == 1 else f'{name} {number}')
        # A dangling link is in the way too, although it does not exist.
        if not os.path.lexists(folder):
            return folder / 'project.json'
        number += 1


def propose_scenario_name(folder, stem):
    """The name of the log, made unique among the files next to the project."""
    name, number = stem, 1
    while (Path(folder) / f'{name}.json').exists():
        number += 1
        name = f'{stem} {number}'
    return name


def valid_log_inputs(value):
    """Whether a stored value has the form that log_inputs returns."""
    return (isinstance(value, dict) and set(value) == {'dbc', 'signals', 'warmup'}
            and isinstance(value['signals'], str) and isinstance(value['warmup'], str)
            and isinstance(value['dbc'], list) and bool(value['dbc'])
            and all(isinstance(entry, list) and len(entry) == 2 and all(isinstance(part, str) for part in entry)
                    for entry in value['dbc']))


def log_inputs(scenario):
    """What a later log scenario can take over from one: {'dbc': [[path, channel]], 'signals': path, 'warmup': text}
    with full paths, read as the command line reads them: relative to the scenario file. None for another file."""
    scenario = Path(scenario)

    def full(name):
        return str((scenario.parent / name).resolve())

    try:
        if not is_log_scenario(scenario):
            return None
        data = json.loads(scenario.read_text(encoding='utf-8-sig'))
        entries = [entry if isinstance(entry, dict) else {'file': entry} for entry in data['dbc']]
        result = {'dbc': [[full(entry['file']), str(entry.get('channel', ''))] for entry in entries],
                  'signals': full(data['signals']), 'warmup': str(data.get('warmup_ms', ''))}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return result if valid_log_inputs(result) else None


def newest_log_inputs(scenarios):
    """The inputs of the log scenario that was written last, or None if there is none."""
    def written(path):
        try:
            return Path(path).stat().st_mtime_ns
        except OSError:
            return 0

    for path in sorted(scenarios, key=written, reverse=True):
        found = log_inputs(path) if Path(path).suffix.lower() == '.json' else None
        if found:
            return found
    return None


class InputWatch:
    """Tell whether the files that a result was made from are still the same."""

    def __init__(self, project, inputs):
        folder = Path(project).parent
        self.inputs = [((folder / item['path']), item['sha256']) for item in inputs]
        self._seen = {}

    def changed(self):
        """The files that are missing or differ; a file is hashed again only after its time or size changed."""
        result = []
        for path, digest in self.inputs:
            try:
                status = path.stat()
                stamp = status.st_mtime_ns, status.st_size
                if self._seen.get(path, (None, None))[0] != stamp:
                    self._seen[path] = stamp, hashlib.sha256(path.read_bytes()).hexdigest()
                if self._seen[path][1] != digest:
                    result.append(path)
            except OSError:
                result.append(path)
        return result


def replace_file(path, write):
    """Let write(temporary) produce a file next to path and put it in the place of path only when it is complete."""
    path = Path(path)
    temporary = path.parent / f'.{uuid4().hex}{path.suffix}'
    try:
        write(temporary)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def settings_summary(settings, log_scenario=False, test_case=True):
    """The run settings that change what is built or judged, in words; empty while all are at their defaults."""
    parts = []
    # A log scenario takes its warm-up from its own file.
    if settings.warmup_ms and not log_scenario:
        parts.append(f'warm-up {settings.warmup_ms} ms')
    if settings.cflags:
        parts.append(f'{len(settings.cflags)} compiler argument{"" if len(settings.cflags) == 1 else "s"}')
    if settings.policy:
        parts.append(f'policy {Path(settings.policy).name}')
    if settings.tolerances and test_case:
        parts.append(f'tolerance of {len(settings.tolerances)} signal{"" if len(settings.tolerances) == 1 else "s"}')
    if settings.time_tolerance_ms and test_case:
        parts.append(f'time tolerance {settings.time_tolerance_ms} ms')
    return ', '.join(parts)


def texts(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def lanes(value):
    return value is None or isinstance(value, list) and all(texts(lane) for lane in value)


def lane_ranges(value):
    return isinstance(value, list) and all(time_range(item) for item in value)


def time_range(value):
    return value is None or (isinstance(value, list) and len(value) == 2
                             and all(type(item) in (int, float) and math.isfinite(item) for item in value)
                             and value[0] < value[1])


def tick_number(value):
    return type(value) is int and value >= 0


def valid_last_run(value):
    return isinstance(value, dict) and all(isinstance(value.get(key), str) for key in ('text', 'time'))


def milliseconds(value):
    return isinstance(value, str) and (not value or value.isascii() and value.isdigit())


def stored(text, default, valid):
    """A value that was stored as JSON, or the default if there is none or it does not have the expected shape."""
    try:
        value = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return value if valid(value) else default


def export_csv(run, columns, path, physical=True):
    """Write time and the given columns, with their expected and baseline values, for every tick."""
    header, series = ['time_ms'], []
    for column in columns:
        for suffix, data in (('', run.series(column, physical)), ('.expected', run.expected(column, physical)),
                             ('.baseline', run.baseline(column, physical))):
            if data is not None:
                header.append(column.name + suffix)
                series.append((column, data.tolist()))
    with Path(path).open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for tick in range(run.ticks):
            row = [run.time_ms(tick)]
            for column, data in series:
                value = data[tick]
                if value != value:
                    row.append('')
                elif column.is_float and not (physical and column.scaled):
                    row.append(f'{value:.9g}')
                elif abs(value) < 1e15 and value == int(value):
                    row.append(int(value))
                else:
                    row.append(repr(value))
            writer.writerow(row)
