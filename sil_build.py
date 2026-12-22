"""Persist generated projects, build native artifacts and reuse verified build cache entries."""
from contextlib import contextmanager
from dataclasses import asdict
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
from sil_scenarios import read_json
from sil_sources import explicit_paths, follow


NATIVE_SUFFIXES = {'.c', '.h', '.hpp', '.hxx', '.inc', '.inl', '.def'}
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


def hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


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
        files.update(reached.files)
    return files


def arxml_files(project, cfg):
    for name in cfg.get('arxml', []):
        path = (project.parent / name).resolve()
        if path.is_dir():
            yield from (member for member in path.iterdir() if member.suffix.lower() == '.arxml')
        else:
            yield path


def input_hash(project, work, settings):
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
    return hash_data({str(path): hash_file(path) for path in sorted(files)})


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
    return state


def generate_workspace(project, work, settings):
    initialize_workspace(work, project)
    policy = Path(settings['policy']) if settings['policy'] else None
    inputs = input_hash(project, work, settings)
    with tempfile.TemporaryDirectory(prefix='generation-', dir=work) as folder:
        candidate = Path(folder).resolve()
        generated, tick, default, files = generate_code(project, candidate, policy, settings['cflags'], settings['ldflags'])
        check(inputs == input_hash(project, work, settings), 'Project inputs changed during generation')
        payload = {'version': 1, 'project': str(project), 'inputs': inputs, 'settings': settings,
                   'code': code_hash(candidate, files), 'files': files, 'tick': tick, 'default': default,
                   'assumptions': generated.assumptions,
                   'fields': [[name, asdict(field)] for name, field in generated.fields.items()],
                   'groups': [group_state(group) for group in generated.groups]}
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


def source_groups(state):
    return [SourceGroup([Path(source) for source in group['sources']], group['include_dir'],
                        tuple(map(Path, group.get('includes', ()))), group.get('foreign', False))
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
    if cache is None or not (cache / f'{key}.zip').is_file():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with zipfile.ZipFile(cache / f'{key}.zip') as archive:
            metadata = json.loads(archive.read('metadata.json'))
            with archive.open('program') as source, tmp.open('wb') as output:
                shutil.copyfileobj(source, output)
        if metadata != {'key': key, 'sha256': hash_file(tmp)}:
            return False
        tmp.chmod(0o755)
        os.replace(tmp, destination)
        return True
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return False
    finally:
        tmp.unlink(missing_ok=True)


def save_cache(cache, key, executable):
    if cache is None:
        return
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with zipfile.ZipFile(tmp, 'w') as archive:
            archive.write(executable, 'program')
            archive.writestr('metadata.json', json.dumps({'key': key, 'sha256': hash_file(executable)}))
        os.replace(tmp, cache / f'{key}.zip')
    finally:
        tmp.unlink(missing_ok=True)


def direct_commands(state, root, output):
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
    commands, link_inputs = [], []
    groups = source_groups(state)
    if not WINDOWS and any(group.foreign for group in groups):
        link_flags.append('-lm')
    for group in groups:
        if group.include_dir is None:
            link_inputs.extend(group.sources)
        else:
            folders = [argument for folder in group.includes for argument in ('-I', folder)]
            for source in group.sources:
                obj = root / f'component-{len(link_inputs)}.o'
                commands.append([*(foreign_flags if group.foreign else flags), '-I', root / group.include_dir,
                                 '-I', root, *folders, '-c', source, '-o', obj])
                link_inputs.append(obj)
    commands.append([*flags, '-I', root, root / 'main.c', *link_inputs, *link_flags, '-o', output])
    return commands


def build_workspace(work, state, cache=None, prototype_tool=None):
    verify_generation(work, state)
    # A failed or interrupted build must not leave the previous success marker valid.
    (work / 'build.json').unlink(missing_ok=True)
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
        commands = [[cmake, '--build', 'build', '--config', 'Debug']]
    else:
        identity = {'compiler': executable_identity(settings['compiler'] or 'gcc')}
        key = cache_key(state, identity, root)
        output = root / 'sil_demo.exe'
        commands = direct_commands(state, root, output)
    if restore_cache(cache, key, destination):
        print(f'Build cache hit {key[:12]}', flush=True)
    else:
        if cache is not None:
            print(f'Build cache miss {key[:12]}', flush=True)
        for command in commands:
            subprocess.run(command, cwd=root, check=True)
        check(output.is_file(), f'Native build did not produce {output}')
        verify_generation(work, state)
        publish_binary(output, destination)
        save_cache(cache, key, destination)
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
