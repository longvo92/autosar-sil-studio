"""What the window needs around the command line, without Qt: folders, arguments, scenarios and messages."""
import csv
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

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

    def arguments(self):
        result = []
        if self.warmup_ms:
            result += ['--warmup-ms', self.warmup_ms]
        if self.policy:
            result += ['--policy', self.policy]
        result += [f'--cflag={flag}' for flag in self.cflags]
        return result


def run_arguments(project, scenario, result, settings, *, baseline=None, save_baseline=None):
    """The arguments of one run of the command line."""
    folder = project_folder(project)
    if Path(scenario).suffix.lower() == '.json' and is_log_scenario(Path(scenario)):
        # It takes its warm-up from its own file; the command line rejects the option.
        settings = RunSettings('', settings.policy, settings.cflags)
    if settings.policy and not Path(settings.policy).is_absolute():
        # A relative path means the project folder, not wherever the application was started.
        settings = RunSettings(settings.warmup_ms, str(Path(project).parent / settings.policy), settings.cflags)
    arguments = [project, '--work-dir', folder / 'w', '--cache-dir', folder / 'c', '--scenario', scenario,
                 '--save-result', result, '--quiet', *settings.arguments()]
    if baseline:
        arguments += ['--baseline', baseline]
    if save_baseline:
        arguments += ['--save-baseline', save_baseline]
    return arguments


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


def open_vscode(program, workspace):
    """Open a workspace, in its window if it is already open."""
    # Set inside a terminal of VS Code, this would make the program run as plain Node.js.
    environment = {name: value for name, value in os.environ.items() if name.upper() != 'ELECTRON_RUN_AS_NODE'}
    subprocess.Popen([str(program), str(workspace)], env=environment, stdin=subprocess.DEVNULL,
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


def is_scenario_data(data):
    return isinstance(data, dict) and ('log' in data or 'blf' in data)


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
            return 'scenario' if is_scenario_header(csv_header(path)) else None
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
        raise ValueError(f'{path} is not a project file')
    return data


def is_log_scenario(path):
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and 'log' in data


def is_scenario(path):
    """Whether a file in a project or codegen folder looks like a scenario."""
    try:
        if path.suffix.lower() == '.csv':
            return is_scenario_header(csv_header(path))
        if path.suffix.lower() == '.json':
            if path.stat().st_size > 100_000:
                return False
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
