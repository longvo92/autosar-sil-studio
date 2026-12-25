"""Run validated scenarios on a native executable and emit regression reports."""
from collections import deque
from dataclasses import dataclass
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
# The exit code of the command line for each verdict of a scenario.
EXIT_CODES = {'PASS': 0, 'UNCHANGED': 0, 'FAIL': 1, 'CHANGED': 1, 'ERROR': 1, 'NOT CHECKED': 3}


@dataclass
class Outcome:
    """The verdict of one scenario from its expected values and, if asked for, from its baseline."""

    scenario: Path
    expected: str
    compared: str | None = None

    @property
    def verdict(self):
        """The worse of both results; a comparison that compared nothing does not count."""
        if self.expected == 'FAIL' or self.compared in (None, 'NOT CHECKED'):
            return self.expected
        if self.compared in ('CHANGED', 'ERROR'):
            return self.compared
        return 'PASS' if self.expected == 'PASS' else self.compared


def exit_code(verdicts):
    codes = {EXIT_CODES[verdict] for verdict in verdicts}
    return 1 if 1 in codes else 3 if 3 in codes else 0


def native_verdict(result, judged):
    """What one native run says about the expected values.

    A scenario without judged values must end with exit code 3 and say so in its last line: a crash can use the
    same code, and an early exit with code 0 would look like a pass.
    """
    if judged:
        return 'PASS' if result.returncode == 0 else 'FAIL'
    lines = (result.stdout or '').rstrip().rsplit('\n', 1)
    return 'NOT CHECKED' if result.returncode == 3 and lines[-1] == 'NOT CHECKED' else 'FAIL'


def console(text):
    # A path may hold characters that a redirected console cannot encode.
    encoding = sys.stdout.encoding or 'utf-8'
    print(text.encode(encoding, 'backslashreplace').decode(encoding), flush=True)


def print_summary(outcomes):
    """One line per scenario of a batch, unless every one of them simply passed."""
    if len(outcomes) < 2 or all(outcome.verdict == 'PASS' and outcome.compared is None for outcome in outcomes):
        return
    for outcome in outcomes:
        detail = f' (expected values {outcome.expected}, baseline {outcome.compared})' if outcome.compared else ''
        console(f'{outcome.verdict:<12}{outcome.scenario}{detail}')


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
    if assumptions:
        console('\n'.join([f'Assumptions for {scenario}', *(f'  {line}' for line in assumptions)]))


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
    return result


def ctest_outcomes(result, directory, scenarios):
    """Read which tests of a CTest run failed; without that list a failed run names no passing scenario."""
    if result.returncode == 0:
        return [Outcome(scenario, 'PASS') for scenario in scenarios]
    listed = directory / 'Testing/Temporary/LastTestsFailed.log'
    if not listed.is_file():
        return []
    failed = {line.partition(':')[2] for line in listed.read_text(encoding='utf-8', errors='replace').splitlines()}
    return [Outcome(scenario, 'FAIL' if test_name(index, len(scenarios)) in failed else 'PASS')
            for index, scenario in enumerate(scenarios)]


def shown_output(text, test):
    """Whether a line of the program is printed: it cannot know that a test case is judged after it ended."""
    return not (test and text.strip() == 'NOT CHECKED')


def run_prefixed(command, directory, env, prefix, test=False):
    """Run the replay and number its lines as they arrive; only the last lines are kept for a report."""
    tail, count = deque(maxlen=REPORTED_LINES), 0
    with subprocess.Popen(command, cwd=directory, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True) as process:
        for line in process.stdout:
            if shown_output(line, test):
                sys.stdout.write(prefix + line)
            tail.append(line)
            count += 1
    sys.stdout.flush()
    omitted = f'({count - len(tail)} earlier lines omitted)\n' if count > len(tail) else ''
    return subprocess.CompletedProcess(command, process.returncode, omitted + ''.join(tail))


def replay_direct(executable, directory, scenarios, report, profile_directory=None, *, assumptions, quiet=False,
                  numbered=False, prefixed=False, judged=None, arguments=None, comparer=None, outcomes=None, tests=None):
    """Start the executable per scenario and return the last failed native run, if any.

    judged says per scenario whether it has expected values to compare, arguments are extra ones of the executable,
    and comparer(index, expected verdict) returns (baseline verdict or None, lines to report). The verdicts are
    appended to outcomes. tests is a TestJudge if there is a test case, whose expected values it judges.
    """
    suite = ET.Element('testsuite', name='asw-sil', tests=str(len(scenarios)), errors='0')
    counts, failure = {'failure': 0, 'error': 0, 'skipped': 0}, None
    for index, scenario in enumerate(scenarios):
        command = [executable, dataset_name(index), *(['--quiet'] if quiet else []),
                   *(arguments[index] if arguments else [])]
        env = os.environ.copy()
        if profile_directory is not None:
            env['LLVM_PROFILE_FILE'] = str(profile_directory / f'scenario-{index + 1}-%p.profraw')
        print_assumptions(scenario, assumptions[index])
        checked = judged is None or judged[index]
        test = tests is not None and tests.datasets[index].checks is not None
        start = time.perf_counter()
        # Quiet output does not name the scenario, so the lines of a batch are numbered as CTest does.
        prefix = f'{index + 1}: ' if numbered or ((quiet or prefixed) and len(scenarios) > 1) else ''
        if report.path is None and not prefix and checked:
            result = subprocess.run(command, cwd=directory, env=env)
        elif report.path is None or numbered:
            result = run_prefixed(command, directory, env, prefix, test)
        else:
            result = subprocess.run(command, cwd=directory, env=env,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            print(''.join(prefix + line for line in result.stdout.splitlines(True) if shown_output(line, test)),
                  end='', flush=True)
        seconds = time.perf_counter() - start
        outcome = Outcome(scenario, native_verdict(result, checked))
        lines = []
        if outcome.expected == 'FAIL' and not checked:
            lines.append(f'FAIL the native replay ended with code {result.returncode} and without a verdict')
        crashed = outcome.expected == 'FAIL' and bool(result.returncode)
        if test:
            outcome.expected, more = tests.process(index, outcome.expected)
            lines.extend(more)
        reasons = list(lines)
        if comparer is not None:
            outcome.compared, more = comparer(index, outcome.expected)
            lines.extend(more)
            # What a comparison says is the reason if it decides; a test case has a line of its own before it.
            reasons = more if outcome.verdict != outcome.expected else reasons
        for line in lines:
            console(prefix + line)
        if outcomes is not None:
            outcomes.append(outcome)
        if crashed:
            failure = result
        if report.path is None:
            continue
        testcase = ET.SubElement(suite, 'testcase', name=test_name(index, len(scenarios)), time=f'{seconds:.6f}')
        scenario_properties(testcase, scenario, assumptions[index])
        output = ''.join([*(line for line in result.stdout.splitlines(True) if shown_output(line, test)),
                          *(f'{line}\n' for line in lines)])
        ET.SubElement(testcase, 'system-out').text = output
        kind = None
        if outcome.expected == 'FAIL':
            kind, message = 'failure', reasons[0] if test else f'Native replay returned {result.returncode}'
        elif outcome.verdict == 'CHANGED':
            kind, message = 'failure', reasons[0]
        elif outcome.verdict == 'ERROR':
            kind, message = 'error', reasons[0]
        elif outcome.verdict == 'NOT CHECKED':
            kind, message = 'skipped', 'NOT CHECKED: nothing was compared'
        if kind:
            counts[kind] += 1
            ET.SubElement(testcase, kind, message=message).text = output
    suite.set('failures', str(counts['failure']))
    suite.set('errors', str(counts['error']))
    suite.set('skipped', str(counts['skipped']))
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
                     profdata='llvm-profdata', cov='llvm-cov', quiet=False, judged=None, arguments=None, comparer=None,
                     tests=None):
    """Replay all scenarios and return their verdicts; a failed native run raises after they are reported."""
    numbered = prefixed = False
    if state['settings']['backend'] == 'cmake':
        size = sum((directory / dataset_name(index)).stat().st_size for index in range(len(scenarios)))
        # A large trace keeps the line numbers of CTest, but not its memory use.
        numbered = not quiet and size > LARGE_REPLAY
        # CTest only knows passed and failed tests and runs them without further arguments.
        plain = (judged is None or all(judged)) and not (arguments and any(arguments)) and comparer is None
        # CTest adds its own output around every line, so a quiet replay starts the executable itself.
        if not quiet and not numbered and plain:
            result = replay_ctest(executable, directory, scenarios, report, assumptions)
            outcomes = ctest_outcomes(result, directory, scenarios)
            if result.returncode:
                print_summary(outcomes)
            result.check_returncode()
            return [outcome.verdict for outcome in outcomes]
        prefixed = not quiet
    raw = None
    if state['settings']['coverage']:
        check(coverage_dir is not None, 'Missing LLVM coverage output directory')
        raw = directory / 'profiles'
        raw.mkdir()
    outcomes = []
    failure = replay_direct(executable, directory, scenarios, report, raw, assumptions=assumptions, quiet=quiet,
                            numbered=numbered, prefixed=prefixed, judged=judged, arguments=arguments,
                            comparer=comparer, outcomes=outcomes, tests=tests)
    if raw is not None:
        llvm_coverage(executable, raw, coverage_dir, profdata, cov, len(scenarios))
    print_summary(outcomes)
    if failure is not None:
        failure.check_returncode()
    return [outcome.verdict for outcome in outcomes]
