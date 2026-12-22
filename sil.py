"""Native AUTOSAR SIL CLI for generation, build and deterministic replay."""
import argparse
import csv
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from sil_build import (build_workspace, generate_workspace, initialize_workspace, load_executable,
                       load_generation, replay_fields, workspace_lock)
from sil_codegen import generate, generate_legacy, load_manifest, prepare_project
from sil_composition import generate_composition
from sil_contract import check
from sil_replay import JunitReport, replay_workspace
from sil_scenarios import assumption_lines, dataset_name, prepare_datasets, scenario_paths, write_dataset
from sil_sources import explicit_paths


DEFAULT_PROJECT = Path('examples/demo/project.json')


def tool_path(name):
    if name is not None and (Path(name).is_file() or '/' in name or '\\' in name):
        return str(Path(name).resolve())
    return name


def generation_settings(args):
    backend = args.backend or 'cmake'
    coverage = args.coverage or args.coverage_dir is not None
    check(not coverage or backend == 'gcc', 'LLVM coverage requires the direct backend (--backend gcc --compiler clang)')
    compiler = tool_path(args.compiler) or ('clang' if coverage else None)
    return {'backend': backend, 'compiler': compiler, 'cflags': args.cflag or [], 'ldflags': args.ldflag or [],
            'policy': str(args.policy.resolve()) if args.policy else None, 'coverage': coverage}


def check_saved_settings(args, state):
    settings = state['settings']
    provided = {'backend': args.backend, 'compiler': tool_path(args.compiler), 'cflags': args.cflag,
                'ldflags': args.ldflag, 'policy': str(args.policy.resolve()) if args.policy else None}
    for key, value in provided.items():
        check(value is None or value == settings[key], f'Changed {key}; regenerate the work directory')
    check(not args.coverage or settings['coverage'], 'Regenerate with --coverage before collecting coverage')


def run_in_workspace(args, work, report):
    project = args.project.resolve() if args.project else None
    if args.stage in ('all', 'generate'):
        project = project or DEFAULT_PROJECT.resolve()
        settings = generation_settings(args)
        initialize_workspace(work, project)
    with workspace_lock(work):
        if args.stage in ('all', 'generate'):
            state = generate_workspace(project, work, settings)
        else:
            state = load_generation(work, project)
            check_saved_settings(args, state)
        if args.stage == 'generate':
            print(f'Generated project {state["id"][:12]} in {work}')
            return
        cache = args.cache_dir.resolve() if args.cache_dir else None
        prototype_tool = tool_path(args.clang) if args.check_prototypes else None
        if args.stage == 'build':
            build_workspace(work, state, cache, prototype_tool)
            return
        scenarios = scenario_paths(args.scenario, args.batch, state['default'])
        coverage_dir = args.coverage_dir.resolve() if args.coverage_dir else None
        if state['settings']['coverage']:
            check(coverage_dir is not None or args.work_dir is not None,
                  'Specify --coverage-dir or --work-dir to retain the LLVM coverage report')
            coverage_dir = coverage_dir or work / 'coverage'
        else:
            check(coverage_dir is None, 'Regenerate with --coverage before collecting coverage')
        # Validate every dataset before invoking any compiler, even in batch mode.
        with tempfile.TemporaryDirectory(prefix='replay-', dir=work) as folder:
            replay_dir = Path(folder).resolve()
            columns = prepare_datasets(scenarios, replay_dir, replay_fields(state), state['tick'])
            # A work directory of an earlier version has no assumption metadata.
            assumptions = [assumption_lines(state.get('assumptions', []), names) for names in columns]
            executable = (build_workspace(work, state, cache, prototype_tool) if args.stage == 'all'
                          else load_executable(work, state))
            replay_workspace(executable, replay_dir, state, scenarios, report, assumptions, coverage_dir,
                             tool_path(args.llvm_profdata), tool_path(args.llvm_cov))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('project', type=Path, nargs='?', help='Project JSON (default: examples/demo/project.json)')
    parser.add_argument('--stage', choices=['all', 'generate', 'build', 'replay'], default='all')
    parser.add_argument('--work-dir', type=Path, help='Persist generated sources and builds; required for individual stages')
    parser.add_argument('--cache-dir', type=Path, help='Reuse native executables across builds')
    parser.add_argument('--backend', choices=['cmake', 'gcc'], help='Native backend (default: cmake)')
    parser.add_argument('--compiler', help='C compiler executable for generation/build settings')
    parser.add_argument('--cflag', action='append', help='Extra compiler argument; repeat for multiple arguments')
    parser.add_argument('--ldflag', action='append', help='Extra linker argument; repeat for multiple arguments')
    parser.add_argument('--scenario', type=Path, action='append',
                        help='CSV or BLF mapping JSON; repeat to replay in order (default: manifest scenario)')
    parser.add_argument('--batch', type=Path, action='append', help='JSON array of scenario paths, appended in order')
    parser.add_argument('--policy', type=Path, help='JSON comparison policies for expected fields (default: exact)')
    parser.add_argument('--junit', type=Path, help='Write a JUnit XML regression report')
    parser.add_argument('--export-manifest', type=Path, help='Validate and write the resolved JSON manifest, then exit')
    parser.add_argument('--check-prototypes', action='store_true', help='Check source prototypes with optional Clang before building')
    parser.add_argument('--clang', default='clang', help='Clang or clang-tidy executable for --check-prototypes')
    parser.add_argument('--coverage', action='store_true', help='Instrument a direct Clang build for LLVM coverage')
    parser.add_argument('--coverage-dir', type=Path, help='LLVM coverage report directory')
    parser.add_argument('--llvm-profdata', default='llvm-profdata', help='LLVM profile merge executable')
    parser.add_argument('--llvm-cov', default='llvm-cov', help='LLVM coverage export executable')
    args = parser.parse_args()
    if args.export_manifest:
        if args.stage != 'all' or args.scenario or args.batch or args.check_prototypes or args.junit:
            parser.error('--export-manifest is independent of generation, build and replay stages')
        path = (args.project or DEFAULT_PROJECT).resolve()
        cfg = load_manifest(path)
        if 'components' in cfg:
            generate_composition(cfg, path, [folder for folder in explicit_paths(args.cflag or []) if folder.is_dir()])
        else:
            generate_legacy(cfg, path)
        with args.export_manifest.open('x', encoding='utf-8') as stream:
            json.dump(cfg, stream, indent=2)
            stream.write('\n')
        return
    if args.stage != 'all' and args.work_dir is None:
        parser.error('--work-dir is required for individual stages')
    if args.stage in ('generate', 'build') and (args.scenario or args.batch or args.junit):
        parser.error('Scenarios and JUnit reporting belong to the replay stage')
    if args.check_prototypes and args.stage in ('generate', 'replay'):
        parser.error('Prototype verification is part of the build stage')
    if args.cache_dir and args.stage in ('generate', 'replay'):
        parser.error('Build caching applies to the build stage')

    report = JunitReport(args.junit.resolve() if args.junit else None)
    try:
        if args.work_dir:
            run_in_workspace(args, args.work_dir.resolve(), report)
        else:
            with tempfile.TemporaryDirectory(prefix='asw-sil-') as folder:
                run_in_workspace(args, Path(folder).resolve(), report)
    except (OSError, ValueError, KeyError, TypeError, csv.Error, ET.ParseError, subprocess.CalledProcessError) as exc:
        report.error(args.stage, exc)
        raise


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, csv.Error, ET.ParseError, subprocess.CalledProcessError) as exc:
        sys.exit(f'FAIL {exc}')
