"""Debug here: build, find the last access to a target up to a chosen time and describe a VS Code session for it."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from sil_build import (atomic_json, build_workspace, native_executable, replay_fields, source_directory, source_groups,
                       verify_generation)
from sil_contract import check
from sil_debug_code import LOCATE_VARIABLE, STOP_VARIABLE, WORKSPACE
from sil_scenarios import hash_file, prepare_replay, read_json, scenario_paths


LAST_ACCESS = re.compile(r'^ASW_SIL_DEBUG_LAST ([0-9]+|none)$', re.MULTILINE)
KINDS = {'signal': 'writes', 'irv': 'writes', 'call': 'calls', 'runnable': 'runs'}


def find_target(targets, name):
    """Return the target of a name, which can carry its kind: irv:Controller.State."""
    kind, separator, rest = name.partition(':')
    if separator and kind in KINDS:
        name = rest
    else:
        kind = None
    found = [target for target in targets if kind in (None, target['kind'])
             and (name == target['name'] or name.startswith((target['name'] + '.', target['name'] + '['))
                  and target['kind'] != 'runnable')]
    exact = [target for target in found if target['name'] == name]
    found = exact or found
    check(found, f'Nothing to debug has the name {name}')
    check(len(found) == 1, f'Ambiguous name {name}; use one of '
                           + ', '.join(f'{target["kind"]}:{target["name"]}' for target in found))
    target = found[0]
    check(target['instance'] is not None,
          f'{target["name"]} is an input that the scenario sets; no component writes it. '
          'Debug a runnable that reads it')
    return target


def keep_dataset(folder, dataset):
    """Move the dataset to a name of its content: a paused program still has the one of the last run open."""
    kept = folder / f'{hashlib.sha256(dataset.read_bytes()).hexdigest()[:16]}.bin'
    if not kept.exists():
        shutil.move(dataset, kept)
    return kept


def debug_executable(work, state):
    """Return the debug program and build only what is missing; a paused program cannot be replaced.

    build.json knows the last build only. Every debug program keeps its own marker, so that going back to an earlier
    state of the sources finds the program that a debugger may still hold open.
    """
    verify_generation(work, state)
    executable = native_executable(work, state)
    marker = executable.with_name('debug.json')
    symbols = source_directory(work, state) / 'build/bin/sil_demo.pdb'
    if marker.is_file() and executable.is_file() and symbols.is_file() \
            and read_json(marker) == {'sha256': hash_file(executable)}:
        return executable
    marker.unlink(missing_ok=True)
    try:
        build_workspace(work, state)
    except subprocess.CalledProcessError:
        print('The debug build failed. If the normal build works, look for a component that declares an RTE API itself '
              'or uses its name without calling it; a debug build supports direct calls only', flush=True)
        raise
    atomic_json(marker, {'sha256': hash_file(executable)})
    return executable


def replay_command(executable, dataset):
    # A recorded replay goes on after a failed check, so that later ticks can be reached as well.
    return [str(executable), str(dataset), '--quiet', '--record', 'NUL']


def last_access(command, folder, stop):
    """Replay once without stopping; return the last time up to the chosen one, None without an access.

    A program that ends without its report has crashed. That is a reason to debug it, so the chosen time stays.
    """
    environment = {**os.environ, STOP_VARIABLE: stop, LOCATE_VARIABLE: '1'}
    result = subprocess.run(command, cwd=folder, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, errors='replace')
    found = LAST_ACCESS.findall(result.stdout)
    if not found:
        print(f'The replay ended early with code {result.returncode}; the program stops at the chosen time if it '
              'gets there', flush=True)
        return int(stop.split()[-1])
    return None if found[-1] == 'none' else int(found[-1])


def workspace_file(work, state, target, command, stop):
    """Describe the debug session for VS Code, outside the source folders."""
    root = source_directory(work, state)
    groups = source_groups(state)
    position = next(index for index, group in enumerate(groups) if group.name == target['instance'])
    group = groups[position]
    sources = [*group.sources, *(source for shared in group.shared for source in groups[shared].sources)]
    folders = list(dict.fromkeys(source.parent for source in sources))
    return {
        'folders': [{'path': folder.as_posix()} for folder in folders],
        'settings': {
            'C_Cpp.default.includePath': [folder.as_posix() for folder in (root / group.include_dir, root,
                                                                           *group.includes)],
            'C_Cpp.default.cStandard': 'c11'},
        'extensions': {'recommendations': ['ms-vscode.cpptools']},
        'launch': {'version': '0.2.0', 'configurations': [{
            'name': f'{target["name"]} at {stop.split()[-1]} ms', 'type': 'cppvsdbg', 'request': 'launch',
            'program': Path(command[0]).as_posix(), 'args': [Path(command[1]).as_posix(), *command[2:]],
            'cwd': (work / 'debug').as_posix(), 'console': 'internalConsole',
            'environment': [{'name': STOP_VARIABLE, 'value': stop}]}]}}


def prepare_debug(work, state, scenario, name, time_ms):
    """Build, find the access to stop at and write the VS Code workspace; return its path."""
    folder = work / 'debug'
    folder.mkdir(exist_ok=True)
    workspace = folder / WORKSPACE
    # A failure must not leave the session of an earlier request behind.
    workspace.unlink(missing_ok=True)
    target = find_target(state['debug'], name)
    scenario = scenario_paths(scenario, None, state['default'])
    check(len(scenario) == 1, '--debug takes one scenario')
    with tempfile.TemporaryDirectory(prefix='replay-', dir=work) as replay:
        replay = Path(replay)
        data, = prepare_replay(scenario, replay, replay_fields(state), state['tick'], model=state['model'],
                               require_expected=False)
        last = (data.ticks - 1) * state['tick']
        check(time_ms <= last, f'The scenario ends at {last} ms')
        dataset = keep_dataset(folder, next(replay.iterdir()))
    executable = debug_executable(work, state)
    command = replay_command(executable, dataset)
    numbers = f'{target["target"]} {target["component"]} {target["event"]}'
    located = last_access(command, folder, f'{numbers} {time_ms}')
    verb = KINDS[target['kind']]
    access = 'uses the RTE in' if target['kind'] == 'runnable' else verb
    check(located is not None, f'{target["instance"]} never {access} {target["name"]} up to {time_ms} ms')
    atomic_json(workspace, workspace_file(work, state, target, command, f'{numbers} {located}'))
    note = '' if located == time_ms else f', the last time up to {time_ms} ms'
    print(f'{target["instance"]} {verb} {target["name"]} at {located} ms{note}')
    print(f'Open {workspace} in VS Code and press F5', flush=True)
    return workspace
