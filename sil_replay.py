"""Run validated scenarios on a native executable and emit regression reports."""
from collections import deque
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

from sil_build import find_ctest
from sil_codegen import cmake_quote
from sil_contract import check
from sil_scenarios import dataset_name


# Dataset bytes above which the trace is too large for CTest, which holds the whole output of a test in memory
# (about 500 MB of trace for 18 MB of data).
LARGE_REPLAY = 4 * 1024 * 1024
# Lines of a large trace that its JUnit report keeps; a failure is always at the end.
REPORTED_LINES = 1000


class JunitReport:
    def __init__(self, path):
        self.path = path
        self.published = False
        self.failed = False

    def publish(self, suite):
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            ET.ElementTree(suite).write(tmp, encoding='utf-8', xml_declaration=True)
            os.replace(tmp, self.path)
            self.published = True
            self.failed = bool(suite.findall('.//failure') or suite.findall('.//error'))
        finally:
            tmp.unlink(missing_ok=True)

    def error(self, stage, error):
        if self.path is None or self.failed:
            return
        if self.published:
            suite = ET.parse(self.path).getroot()
            suite.set('tests', str(int(suite.get('tests', '0')) + 1))
            suite.set('errors', str(int(suite.get('errors', '0')) + 1))
        else:
            suite = ET.Element('testsuite', name='asw-sil', tests='1', failures='0', errors='1')
        testcase = ET.SubElement(suite, 'testcase', name=stage)
        ET.SubElement(testcase, 'error', message=str(error)).text = str(error)
        self.publish(suite)


def test_name(index, count):
    return 'replay' if count == 1 else f'replay_{index + 1}'


def scenario_properties(testcase, scenario, assumptions):
    properties = testcase.find('properties')
    if properties is None:
        properties = ET.SubElement(testcase, 'properties')
    ET.SubElement(properties, 'property', name='scenario', value=str(scenario))
    for line in assumptions:
        ET.SubElement(properties, 'property', name='assumption', value=line)


def print_assumptions(scenario, assumptions):
    if not assumptions:
        return
    text = '\n'.join([f'Assumptions for {scenario}', *(f'  {line}' for line in assumptions)])
    # A scenario path may hold characters that a redirected console cannot encode.
    encoding = sys.stdout.encoding or 'utf-8'
    print(text.encode(encoding, 'backslashreplace').decode(encoding), flush=True)


def replay_ctest(executable, directory, scenarios, report, assumptions):
    lines = []
    for index, _ in enumerate(scenarios):
        name = test_name(index, len(scenarios))
        lines.extend([f'add_test({name} {cmake_quote(executable.as_posix())} {cmake_quote(dataset_name(index))})',
                      f'set_tests_properties({name} PROPERTIES WORKING_DIRECTORY {cmake_quote(directory.as_posix())})'])
    (directory / 'CTestTestfile.cmake').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    command = [find_ctest(), '--test-dir', str(directory), '-C', 'Debug', '--parallel', '1', '--no-tests=error', '-V']
    raw_report = directory / 'junit.xml'
    if report.path is not None:
        command.extend(['--output-junit', str(raw_report)])
    # One CTest run replays every scenario, so their assumptions precede it.
    for scenario, lines in zip(scenarios, assumptions):
        print_assumptions(scenario, lines)
    result = subprocess.run(command, cwd=directory)
    if report.path is not None:
        if raw_report.is_file():
            suite = ET.parse(raw_report).getroot()
            cases = {case.get('name'): case for case in suite.findall('.//testcase')}
            check(len(cases) == len(scenarios), 'Incomplete CTest JUnit report')
            for index, scenario in enumerate(scenarios):
                name = test_name(index, len(scenarios))
                check(name in cases, f'Missing JUnit result for {name}')
                scenario_properties(cases[name], scenario, assumptions[index])
            report.publish(suite)
        else:
            result.check_returncode()
            raise ValueError('CTest did not produce a JUnit report')
    result.check_returncode()


def run_prefixed(command, directory, env, prefix):
    """Run the replay and number its lines as they arrive; only the last lines are kept for a report."""
    tail, count = deque(maxlen=REPORTED_LINES), 0
    with subprocess.Popen(command, cwd=directory, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True) as process:
        for line in process.stdout:
            sys.stdout.write(prefix + line)
            tail.append(line)
            count += 1
    sys.stdout.flush()
    omitted = f'({count - len(tail)} earlier lines omitted)\n' if count > len(tail) else ''
    return subprocess.CompletedProcess(command, process.returncode, omitted + ''.join(tail))


def replay_direct(executable, directory, scenarios, report, profile_directory=None, *, assumptions, quiet=False,
                  numbered=False):
    suite = ET.Element('testsuite', name='asw-sil', tests=str(len(scenarios)), errors='0')
    failures, failure = 0, None
    for index, scenario in enumerate(scenarios):
        command = [executable, dataset_name(index), *(['--quiet'] if quiet else [])]
        env = os.environ.copy()
        if profile_directory is not None:
            env['LLVM_PROFILE_FILE'] = str(profile_directory / f'scenario-{index + 1}-%p.profraw')
        print_assumptions(scenario, assumptions[index])
        start = time.perf_counter()
        # Quiet output does not name the scenario, so the lines of a batch are numbered as CTest does.
        prefix = f'{index + 1}: ' if numbered or (quiet and len(scenarios) > 1) else ''
        if report.path is None and not prefix:
            result = subprocess.run(command, cwd=directory, env=env)
        elif report.path is None or numbered:
            result = run_prefixed(command, directory, env, prefix)
        else:
            result = subprocess.run(command, cwd=directory, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(''.join(prefix + line for line in result.stdout.splitlines(True)), end='', flush=True)
        if report.path is not None:
            testcase = ET.SubElement(suite, 'testcase', name=test_name(index, len(scenarios)),
                                     time=f'{time.perf_counter() - start:.6f}')
            scenario_properties(testcase, scenario, assumptions[index])
            ET.SubElement(testcase, 'system-out').text = result.stdout
            if result.returncode:
                ET.SubElement(testcase, 'failure', message=f'Native replay returned {result.returncode}').text = result.stdout
        if result.returncode:
            failures += 1
            failure = result
    suite.set('failures', str(failures))
    report.publish(suite)
    return failure


def llvm_coverage(executable, profile_directory, output, profdata, cov, scenario_count):
    profiles = sorted(profile_directory.glob('*.profraw'))
    for i in range(scenario_count):
        check(any(profile.name.startswith(f'scenario-{i+1}-') and profile.stat().st_size for profile in profiles),
              f'Missing LLVM coverage profile for scenario {i+1}')
    merged = profile_directory / 'coverage.profdata'
    subprocess.run([profdata, 'merge', '-sparse', *profiles, '-o', merged], check=True)
    exported, summary = profile_directory / 'coverage.json', profile_directory / 'coverage.txt'
    with exported.open('w', encoding='utf-8') as stream:
        subprocess.run([cov, 'export', executable, f'-instr-profile={merged}'], stdout=stream, check=True)
    with summary.open('w', encoding='utf-8') as stream:
        subprocess.run([cov, 'report', executable, f'-instr-profile={merged}'], stdout=stream, check=True)
    from sil_scenarios import read_json
    data = read_json(exported)
    check(data.get('type') == 'llvm.coverage.json.export' and data.get('data'), 'Missing LLVM coverage data')
    output.mkdir(parents=True, exist_ok=True)
    for artifact in (merged, exported, summary):
        shutil.copyfile(artifact, output / artifact.name)


def replay_workspace(executable, directory, state, scenarios, report, assumptions, coverage_dir=None,
                     profdata='llvm-profdata', cov='llvm-cov', quiet=False):
    numbered = False
    if state['settings']['backend'] == 'cmake':
        size = sum((directory / dataset_name(index)).stat().st_size for index in range(len(scenarios)))
        # A large trace keeps the line numbers of CTest, but not its memory use.
        numbered = not quiet and size > LARGE_REPLAY
        # CTest adds its own output around every line, so a quiet replay starts the executable itself.
        if not quiet and not numbered:
            replay_ctest(executable, directory, scenarios, report, assumptions)
            return
    raw = None
    if state['settings']['coverage']:
        check(coverage_dir is not None, 'Missing LLVM coverage output directory')
        raw = directory / 'profiles'
        raw.mkdir()
    failure = replay_direct(executable, directory, scenarios, report, raw, assumptions=assumptions, quiet=quiet,
                            numbered=numbered)
    if raw is not None:
        llvm_coverage(executable, raw, coverage_dir, profdata, cov, len(scenarios))
    if failure is not None:
        failure.check_returncode()
