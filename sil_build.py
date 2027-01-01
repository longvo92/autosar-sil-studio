"""Persist generated projects, build native artifacts and reuse verified build cache entries."""
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
import zipfile

from sil_codegen import generate_code, load_manifest
from sil_contract import ReplayField, SourceGroup, check
from sil_headers import STANDARD_HEADERS
from sil_model import parse_composition
from sil_scenarios import hash_file, read_json
from sil_sources import NATIVE_SUFFIXES, explicit_paths, follow
from sil_symbols import Unit, check_isolated, plan_isolation, rename_header


WINDOWS = os.name == 'nt'
VS_CMAKE = r'Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
ENV_KEYS = ('PATH', 'CC', 'CFLAGS', 'LDFLAGS', 'INCLUDE', 'LIB', 'LIBPATH', 'CPATH', 'C_INCLUDE_PATH',
            'CMAKE_GENERATOR', 'CMAKE_GENERATOR_PLATFORM', 'CMAKE_GENERATOR_TOOLSET',
            'CMAKE_GENERATOR_INSTANCE', 'CMAKE_TOOLCHAIN_FILE', 'WindowsSDKVersion', 'SDKROOT')


def visual_studio_cmake():
    """Return the CMake shipped with the latest Visual Studio or Build Tools, if vswhere reports one."""
    program_files = os.environ.get('ProgramFiles(x86)')
    if not program_files:
        return None
    command = [str(Path(program_files) / 'Microsoft Visual Studio/Installer/vswhere.exe'),
               '-latest', '-products', '*', '-utf8', '-find', VS_CMAKE]
    try:
        output = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                encoding='utf-8', errors='replace', check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    return next((line.strip() for line in output.splitlines() if Path(line.strip()).is_file()), None)


@lru_cache(maxsize=None)
def find_cmake():
    """Locate CMake on PATH, then in Visual Studio; a failed lookup is not cached."""
    found = shutil.which('cmake') or (visual_studio_cmake() if WINDOWS else None)
    if not found:
        advice = ('Install "C++ CMake tools for Windows" with Visual Studio Build Tools, or add cmake to PATH.'
                  if WINDOWS else 'Install CMake or add it to PATH.')
        raise ValueError(f'CMake was not found. {advice}')
    # Native commands run inside the generated project, so a relative PATH entry would not resolve there.
    return os.path.abspath(found)


def find_ctest():
    """Return the CTest that belongs to the selected CMake."""
    cmake = Path(find_cmake())
    ctest = cmake.with_name('ctest' + cmake.suffix)
    check(ctest.is_file(), f'CTest was not found next to {cmake}')
    return str(ctest)


def hash_data(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def atomic_json(path, data):
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(data, stream, indent=2)
        stream.write('\n')
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def native_inputs(directory, work):
    for parent, children, names in os.walk(directory):
        folder = Path(parent)
        children[:] = [name for name in children if name not in ('.git', '__pycache__')
                       and (folder / name).resolve() != work]
        for name in names:
            path = folder / name
            if path.suffix.lower() in NATIVE_SUFFIXES:
                yield path


def uses_folders(cfg):
    """Whether a project takes files from a root or codegen folders, which may lie outside its own folder."""
    specs = [spec for key in ('instances', 'components') if isinstance(cfg.get(key), dict)
             for spec in cfg[key].values() if isinstance(spec, dict)]
    return (('arxml' in cfg or 'components' in cfg)
            and ('root' in cfg or 'codegen' in cfg
                 or any({'codegen', 'includes', 'shared_sources'} & spec.keys() for spec in specs)))


def used_files(project, settings):
    """Return the ARXML files an import reads and the C files a build reaches, without walking whole trees."""
    files = set()
    # The model validates the manifest first, so that a defect is reported and never just left out.
    model = parse_composition(load_manifest(project, files), project)
    extra = [folder for folder in explicit_paths(settings['cflags']) if folder.is_dir()]
    for component in model.components:
        reached = follow([*component.sources, *component.shared], [*component.includes, *extra],
                         {*STANDARD_HEADERS, 'Rte_Type.h', component.header})
        files.update(reached.files, reached.candidates)
    return files


def arxml_files(project, cfg):
    for name in cfg.get('arxml', []):
        path = (project.parent / name).resolve()
        if path.is_dir():
            yield from (member for member in path.iterdir() if member.suffix.lower() == '.arxml')
        else:
            yield path


def input_files(project, work, settings):
    """Return the files that decide what is generated and built."""
    files = {project}
    cfg = read_json(project)
    if settings['policy']:
        files.add(Path(settings['policy']))
    if uses_folders(cfg):
        files.update(used_files(project, settings))
    else:
        files.update(arxml_files(project, cfg))
        files.update(native_inputs(project.parent, work))
    for path in explicit_paths([*settings['cflags'], *settings['ldflags']]):
        if path.is_file():
            files.add(path)
        else:
            files.update(native_inputs(path, work))
    # Follow literal quoted includes, including headers shared outside the project tree.
    pending = [path for path in files if path.suffix.lower() in NATIVE_SUFFIXES]
    while pending:
        source = pending.pop()
        for name in re.findall(r'^\s*#\s*include\s*"([^"\r\n]+)"', source.read_text(encoding='utf-8-sig', errors='replace'), re.MULTILINE):
            header = (source.parent / name).resolve()
            if header.is_file() and header not in files and work not in header.parents:
                files.add(header)
                pending.append(header)
    return files


def input_hash(project, work, settings):
    return hash_data({str(path): hash_file(path) for path in sorted(input_files(project, work, settings))})


def code_hash(directory, files):
    return hash_data({name: hash_file(directory / name) for name in files})


def initialize_workspace(work, project):
    check(work != project.parent and work not in project.parents,
          'Work directory cannot contain the project manifest')
    work.mkdir(parents=True, exist_ok=True)
    marker = work / 'workspace.json'
    if marker.exists():
        check(read_json(marker) == {'project': str(project)}, 'Work directory belongs to a different project')
    else:
        check(not any(work.iterdir()), 'Work directory must be empty or initialized by SIL')
        atomic_json(marker, {'project': str(project)})


@contextmanager
def workspace_lock(work):
    check((work / 'workspace.json').is_file(), 'SIL work directory has not been generated')
    with (work / 'workspace.lock').open('a+b') as stream:
        if stream.tell() == 0:
            stream.write(b'0')
            stream.flush()
        stream.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError(f'SIL work directory is already in use: {work}') from exc
        yield


def group_state(group):
    state = {'sources': [str(source) for source in group.sources], 'include_dir': group.include_dir}
    if group.foreign:
        state.update(includes=[str(folder) for folder in group.includes], foreign=True)
    if group.name:
        state.update(name=group.name, shared=list(group.shared))
    return state


def generate_workspace(project, work, settings):
    initialize_workspace(work, project)
    policy = Path(settings['policy']) if settings['policy'] else None
    inputs = input_hash(project, work, settings)
    with tempfile.TemporaryDirectory(prefix='generation-', dir=work) as folder:
        candidate = Path(folder).resolve()
        generated, tick, default, files = generate_code(project, candidate, policy, settings['cflags'],
                                                        settings['ldflags'], settings.get('debug', False))
        check(inputs == input_hash(project, work, settings), 'Project inputs changed during generation')
        payload = {'version': 1, 'project': str(project), 'inputs': inputs, 'settings': settings,
                   'code': code_hash(candidate, files), 'files': files, 'tick': tick, 'default': default,
                   'assumptions': generated.assumptions, 'quiet': True,
                   # Version 2 of the native runtime takes a warm-up, records values and can end as NOT CHECKED.
                   'runtime': 2, 'model': generated.model, 'tolerances': generated.tolerances,
                   'fields': [[name, asdict(field)] for name, field in generated.fields.items()],
                   'groups': [group_state(group) for group in generated.groups]}
        if generated.debug:
            payload['debug'] = generated.debug
        generation = hash_data(payload)
        # Keep MSBuild's nested object and tracking paths below legacy MAX_PATH limits.
        # The full generation digest remains in metadata and the code hash is verified.
        destination = work / f'g-{generation[:24]}'
        if destination.exists():
            check(code_hash(destination, files) == payload['code'], 'Generated source files were modified')
        else:
            check(candidate.parent == destination.resolve().parent == work, 'Invalid generation directory')
            candidate.rename(destination)
        state = {**payload, 'id': generation}
        atomic_json(work / 'generation.json', state)
    return state


def source_directory(work, state):
    compact = work / f'g-{state["id"][:24]}'
    # Retained workspaces from earlier versions remain replayable.
    legacy = work / f'generated-{state["id"]}'
    return compact if compact.exists() or not legacy.exists() else legacy


def native_executable(work, state):
    return work / f'native-{state["id"]}' / 'sil_demo.exe'


def verify_generation(work, state):
    payload = {key: value for key, value in state.items() if key != 'id'}
    check(state['version'] == 1 and hash_data(payload) == state['id'], 'Invalid generation metadata')
    project = Path(state['project'])
    check(input_hash(project, work, state['settings']) == state['inputs'],
          'Project inputs changed; regenerate before building or replaying')
    check(code_hash(source_directory(work, state), state['files']) == state['code'],
          'Generated sources changed; regenerate before building or replaying')


def load_generation(work, project=None):
    state = read_json(work / 'generation.json')
    if project is not None:
        check(str(project) == state['project'], 'Work directory belongs to a different project')
    verify_generation(work, state)
    return state


def replay_fields(state):
    return {name: ReplayField(**spec) for name, spec in state['fields']}


def git_notes(state):
    """Say which generated code git ignores: a pull or checkout never updates it, so it may be old without a sign.

    The code outside a repository, or without git, gives no note.
    """
    sources = [source for group in source_groups(state) if group.foreign for source in group.sources]
    try:
        folder = Path(os.path.commonpath([source.parent for source in sources]))
        done = subprocess.run(['git', 'check-ignore', '--stdin', '-z'], cwd=folder,
                              input='\0'.join(map(str, sources)).encode(), stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL)
    except (OSError, ValueError):
        # No git, no generated code or folders on several drives.
        return []
    ignored = [Path(name) for name in done.stdout.decode(errors='replace').split('\0') if name]
    if done.returncode or not ignored:
        return []
    newest = max(source.stat().st_mtime for source in sources)
    return [f'git ignores {len(ignored)} of {len(sources)} generated source files in {folder}, so a pull does not '
            f'update them; the newest is from {datetime.fromtimestamp(newest):%Y-%m-%d %H:%M}']


def source_groups(state):
    return [SourceGroup([Path(source) for source in group['sources']], group['include_dir'],
                        tuple(map(Path, group.get('includes', ()))), group.get('foreign', False),
                        group.get('name', ''), tuple(group.get('shared', ())))
            for group in state['groups']]


def check_prototypes(state, root, clang):
    flags = ['-std=c11', '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
             '-Werror=strict-prototypes', '-Werror=int-conversion']
    for group in [*source_groups(state), SourceGroup([root / 'main.c'])]:
        includes = ['-I', root / group.include_dir] if group.include_dir else []
        folders = [argument for folder in group.includes for argument in ('-I', folder)]
        for source in group.sources:
            if Path(clang).stem.lower() == 'clang-tidy':
                command = [clang, source, '--checks=-*,clang-analyzer-core.CallAndMessage',
                           '--warnings-as-errors=clang-diagnostic-*', '--', *flags, *includes, '-I', root, *folders]
            else:
                command = [clang, '-fsyntax-only', *flags, *includes, '-I', root, *folders, source]
            subprocess.run(command, cwd=root, check=True)


def executable_identity(executable):
    resolved = shutil.which(str(executable))
    check(resolved, f'Compiler or build tool unavailable: {executable}')
    path = Path(resolved).resolve()
    return {'path': str(path), 'sha256': hash_file(path)}


def cmake_identity(directory):
    cache = {}
    for line in (directory / 'CMakeCache.txt').read_text(encoding='utf-8', errors='replace').splitlines():
        if line.startswith(('CMAKE_C_FLAGS', 'CMAKE_EXE_LINKER_FLAGS', 'CMAKE_GENERATOR', 'CMAKE_BUILD_TYPE',
                            'CMAKE_C_COMPILER:', 'CMAKE_C_COMPILER_TARGET', 'CMAKE_VS_WINDOWS_TARGET_PLATFORM_VERSION',
                            'CMAKE_C_STANDARD_LIBRARIES', 'CMAKE_SYSTEM_VERSION', 'CMAKE_TOOLCHAIN_FILE')):
            key, _, value = line.partition('=')
            cache[key] = value
    compiler_files = list((directory / 'CMakeFiles').glob('*/CMakeCCompiler.cmake'))
    check(compiler_files, 'CMake did not identify a C compiler')
    compiler_file = max(compiler_files, key=lambda path: path.stat().st_mtime_ns)
    compiler_info = compiler_file.read_text(encoding='utf-8')
    # The compiler file records the selected compiler path and version, including MSVC.
    compiler = next((line.split('"')[1] for line in compiler_info.splitlines()
                     if line.startswith('set(CMAKE_C_COMPILER "')), None)
    check(compiler, 'Missing configured C compiler')
    return {'cmake': executable_identity(find_cmake()), 'compiler': executable_identity(compiler),
            'compiler_info': compiler_info, 'cache': cache}


def cache_key(state, identity, root):
    environment = {key: os.environ.get(key) for key in ENV_KEYS}
    toolchain = environment['CMAKE_TOOLCHAIN_FILE']
    if toolchain and Path(toolchain).is_file():
        environment['CMAKE_TOOLCHAIN_FILE'] = [toolchain, hash_file(Path(toolchain))]
    # Instrumented LLVM binaries contain generated source paths.
    coverage_root = str(root) if state['settings']['coverage'] else None
    return hash_data({'generation': state['id'], 'identity': identity, 'environment': environment,
                      'platform': [platform.system(), platform.machine()], 'coverage_root': coverage_root})


def publish_binary(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        shutil.copyfile(source, tmp)
        tmp.chmod(0o755)
        os.replace(tmp, destination)
    finally:
        tmp.unlink(missing_ok=True)


def restore_cache(cache, key, destination):
    """Return the symbol report of a restored executable, or None without a usable entry."""
    if cache is None or not (cache / f'{key}.zip').is_file():
        return None
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with zipfile.ZipFile(cache / f'{key}.zip') as archive:
            metadata = json.loads(archive.read('metadata.json'))
            report = json.loads(archive.read('symbols.json')) if 'symbols.json' in archive.namelist() else {}
            with archive.open('program') as source, tmp.open('wb') as output:
                shutil.copyfileobj(source, output)
        if metadata != {'key': key, 'sha256': hash_file(tmp)}:
            return None
        tmp.chmod(0o755)
        os.replace(tmp, destination)
        return report
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return None
    finally:
        tmp.unlink(missing_ok=True)


def save_cache(cache, key, executable, report):
    if cache is None:
        return
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with zipfile.ZipFile(tmp, 'w') as archive:
            archive.write(executable, 'program')
            archive.writestr('metadata.json', json.dumps({'key': key, 'sha256': hash_file(executable)}))
            archive.writestr('symbols.json', json.dumps(report))
        os.replace(tmp, cache / f'{key}.zip')
    finally:
        tmp.unlink(missing_ok=True)


def rename_path(directory, index):
    return directory / 'rename' / f'{index}.h'


def set_renames(path, text, objects):
    """Write a changed rename header and delete the objects that depend on it.

    Without their objects the sources are compiled again. Time stamps alone are not enough, because MSBuild does
    not track files below the temporary folder.
    """
    if path.is_file() and path.read_text(encoding='utf-8') == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    for _, obj in objects:
        obj.unlink(missing_ok=True)
    path.write_text(text, encoding='utf-8')


def isolation_units(state):
    """Return the positions of the groups whose globals can collide; a single group cannot."""
    positions = [index for index, group in enumerate(state['groups']) if 'name' in group]
    return positions if len(positions) > 1 else []


def isolate_symbols(state, directory, objects, compile_groups):
    """Compile the components, rename the globals that several of them define and compile those again.

    objects returns the (source, object) pairs of one group; compile_groups compiles the named group positions.
    """
    positions = isolation_units(state)
    if not positions:
        compile_groups([index for index, group in enumerate(state['groups']) if group['include_dir'] is not None])
        return {}
    for index in positions:
        set_renames(rename_path(directory, index), '', objects(index))
    compile_groups(positions)
    units = []
    for index in positions:
        group = state['groups'][index]
        kind, number = group['include_dir'].split('/')
        component = kind == 'components'
        units.append(Unit(group['name'], component, f'sil_{"c" if component else "s"}{number}_', objects(index),
                          tuple(positions.index(shared) for shared in group['shared'])))
    renames, report = plan_isolation(units)
    renamed = [index for index, names in zip(positions, renames) if names]
    if renamed:
        for index, names in zip(positions, renames):
            set_renames(rename_path(directory, index), rename_header(names), objects(index))
        compile_groups(renamed)
        check_isolated(units)
    return report


def publish_symbols(work, report):
    """Print what a build isolated and keep the full list in the work directory."""
    if not report.get('isolated') and not report.get('direct'):
        return
    atomic_json(work / 'symbols.json', report)
    if report['isolated']:
        print(f'Isolated {len(report["isolated"])} global symbols that several components define; '
              'the list is in symbols.json of the work directory', flush=True)
    for use in report['direct']:
        print(f'component {use["user"]} uses {use["symbol"]} of component {use["owner"]} directly, '
              'outside the RTE', flush=True)


def cmake_objects(state, root, index):
    lists = root / 'build/objects'
    # A single-configuration generator may use another build type than the requested one.
    folders = [lists / 'Debug'] if (lists / 'Debug').is_dir() else [path for path in lists.iterdir() if path.is_dir()]
    listing = (folders[0] if len(folders) == 1 else lists) / f'{index}.txt'
    paths = [Path(line) for line in listing.read_text(encoding='utf-8').splitlines() if line]
    sources = state['groups'][index]['sources']
    # CMake lists the objects in the order of the sources of the target.
    check(len(paths) == len(sources), f'Expected {len(sources)} objects in {listing}')
    return list(zip(sources, paths))


def direct_plan(state, root, output):
    """Return the compile steps as (group position, source, object, command) and the link command."""
    settings = state['settings']
    compiler = settings['compiler'] or 'gcc'
    warnings = [compiler, '-std=c11', '-Wall', '-Wextra']
    flags = [*warnings, '-Werror', *settings['cflags']]
    # Warnings in generated application code must not stop the build; an undeclared function must.
    foreign_flags = [*warnings, '-Werror=implicit-function-declaration', *settings['cflags']]
    link_flags = settings['ldflags'].copy()
    if settings['coverage']:
        for target in (flags, foreign_flags):
            target.extend(['-fprofile-instr-generate', '-fcoverage-mapping'])
        link_flags.append('-fprofile-instr-generate')
    steps, link_inputs = [], []
    groups = source_groups(state)
    if not WINDOWS and any(group.foreign for group in groups):
        link_flags.append('-lm')
    for index, group in enumerate(groups):
        if group.include_dir is None:
            link_inputs.extend(group.sources)
        else:
            folders = [argument for folder in group.includes for argument in ('-I', folder)]
            rename = ['-include', rename_path(root, index)] if group.name else []
            for source in group.sources:
                obj = root / f'component-{len(link_inputs)}.o'
                steps.append((index, source, obj,
                              [*(foreign_flags if group.foreign else flags), *rename, '-I', root / group.include_dir,
                               '-I', root, *folders, '-c', source, '-o', obj]))
                link_inputs.append(obj)
    return steps, [*flags, '-I', root, root / 'main.c', *link_inputs, *link_flags, '-o', output]


def direct_commands(state, root, output):
    steps, link = direct_plan(state, root, output)
    return [*(command for *_, command in steps), link]


def build_direct(state, root, output):
    steps, link = direct_plan(state, root, output)

    def compile_groups(positions):
        for index, _, _, command in steps:
            if index in positions:
                subprocess.run(command, cwd=root, check=True)

    def objects(position):
        return [(source, obj) for index, source, obj, _ in steps if index == position]

    # Every compile command of a named group includes its header, also when nothing can collide.
    for index, group in enumerate(state['groups']):
        if 'name' in group:
            set_renames(rename_path(root, index), '', objects(index))
    report = isolate_symbols(state, root, objects, compile_groups)
    subprocess.run(link, cwd=root, check=True)
    return report


def build_cmake(state, root, cmake):
    build = [cmake, '--build', 'build', '--config', 'Debug']
    report = {}
    if isolation_units(state):
        report = isolate_symbols(state, root / 'build', lambda index: cmake_objects(state, root, index),
                                 lambda _: subprocess.run([*build, '--target', 'sil_objects'], cwd=root, check=True))
    subprocess.run(build, cwd=root, check=True)
    return report


def build_workspace(work, state, cache=None, prototype_tool=None):
    verify_generation(work, state)
    # A failed or interrupted build must not leave the previous success marker valid.
    (work / 'build.json').unlink(missing_ok=True)
    (work / 'symbols.json').unlink(missing_ok=True)
    root = source_directory(work, state)
    settings = state['settings']
    # Report a missing CMake before any native tool runs.
    cmake = find_cmake() if settings['backend'] == 'cmake' else None
    if prototype_tool:
        check_prototypes(state, root, prototype_tool)
    destination = native_executable(work, state)
    if settings['backend'] == 'cmake':
        configure = [cmake, '-S', '.', '-B', 'build']
        if settings['compiler']:
            configure.append(f'-DCMAKE_C_COMPILER={settings["compiler"]}')
        subprocess.run(configure, cwd=root, check=True)
        identity = cmake_identity(root / 'build')
        key = cache_key(state, identity, root)
        output = root / 'build/bin' / ('sil_demo.exe' if os.name == 'nt' else 'sil_demo')
    else:
        identity = {'compiler': executable_identity(settings['compiler'] or 'gcc')}
        key = cache_key(state, identity, root)
        output = root / 'sil_demo.exe'
    report = restore_cache(cache, key, destination)
    if report is not None:
        print(f'Build cache hit {key[:12]}', flush=True)
    else:
        if cache is not None:
            print(f'Build cache miss {key[:12]}', flush=True)
        report = (build_cmake(state, root, cmake) if settings['backend'] == 'cmake'
                  else build_direct(state, root, output))
        check(output.is_file(), f'Native build did not produce {output}')
        verify_generation(work, state)
        publish_binary(output, destination)
        save_cache(cache, key, destination, report)
    publish_symbols(work, report)
    verify_generation(work, state)
    atomic_json(work / 'build.json', {'generation': state['id'], 'key': key, 'sha256': hash_file(destination)})
    return destination


def load_executable(work, state):
    verify_generation(work, state)
    build = read_json(work / 'build.json')
    executable = native_executable(work, state)
    check(build['generation'] == state['id'] and executable.is_file(), 'Missing or stale native build')
    check(hash_file(executable) == build['sha256'], 'Native executable changed; build again')
    return executable
