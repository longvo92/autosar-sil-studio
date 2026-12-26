"""Run every scenario of a folder and report on all of them, whatever is wrong with one.

The tests run one after the other: each is encoded, replayed and judged on its own, and a file that cannot be read or a
program that crashes is the result of that test only. Every file of the folder is accounted for: it is a test, it is a
known other file, or it is an error.
"""
from collections import Counter
import csv
from datetime import datetime
from pathlib import Path
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

from sil_baseline import SUFFIX, Baselines, source_hashes
from sil_build import build_workspace, hash_file, load_executable, replay_fields
from sil_contract import check
from sil_replay import Outcome, console, exit_code, native_verdict, scenario_properties
from sil_scenarios import assumption_lines, read_json, write_dataset
from sil_testcase import TestJudge


GOOD = ('PASS', 'UNCHANGED')
# The order of the verdicts in every list, what needs a look first.
ORDER = ('ERROR', 'FAIL', 'CHANGED', 'NOT CHECKED', 'PASS', 'UNCHANGED')
# Lines of a failed program that are kept.
KEPT_LINES = 20
FAULTS = (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError, csv.Error)


def fault_text(exc):
    return str(exc) or type(exc).__name__


def file_kind(path):
    """Return (kind of a test or None, why a file is none); a file that nobody can place is a ValueError."""
    if path.suffix.lower() == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as stream:
            header = next(csv.reader(stream, strict=True), [])
        return ('CSV scenario', '') if header[:1] == ['time_ms'] else (None, 'a table without time_ms')
    data = read_json(path)
    if isinstance(data, dict):
        for key, kind in (('steps', 'test case'), ('log', 'log scenario'), ('blf', 'BLF mapping')):
            if key in data:
                return kind, ''
        if 'components' in data or 'arxml' in data:
            return None, 'a project'
        if data and all(name.startswith('expect.') for name in data):
            return None, 'a comparison policy'
    elif isinstance(data, list) and data and all(isinstance(item, str) for item in data):
        return None, 'a batch list'
    raise ValueError('it is neither a test case ("steps") nor a scenario, so nobody would notice that it does not run')


def find_tests(folder, project):
    """Return ([(name, path, kind, problem)], [(name, reason)]) of the JSON and CSV files below a folder."""
    check(folder.is_dir(), f'The suite {folder} is not a folder')
    tests, others = [], []
    for path in sorted(folder.rglob('*'), key=lambda path: path.relative_to(folder).as_posix().casefold()):
        relative = path.relative_to(folder)
        if path.suffix.lower() not in ('.json', '.csv') or not path.is_file() \
                or any(part.startswith('.') for part in relative.parts):
            continue
        name = relative.as_posix()
        if path.resolve() == project:
            others.append((name, 'the project'))
            continue
        try:
            kind, reason = file_kind(path)
        except FAULTS as exc:
            tests.append((name, path, 'unknown', fault_text(exc)))
            continue
        if kind:
            tests.append((name, path, kind, ''))
        else:
            others.append((name, reason))
    check(tests, f'The suite {folder} has no test case and no scenario')
    return tests, others


def head_of(path, kind):
    """The description and the requirement of a test case, as far as they can be read."""
    if kind != 'test case':
        return '', ''
    try:
        spec = read_json(path)
    except FAULTS:
        return '', ''
    return tuple(spec[name] if isinstance(spec.get(name), str) else '' for name in ('description', 'requirement'))


class Suite:
    """The replay of one folder on one executable."""

    def __init__(self, state, work, options):
        # options: tolerances, warmup, baseline, save_baseline, keep_changes
        self.state, self.work, self.options = state, work, options
        self.fields, self.changes, self.sources = replay_fields(state), [], source_hashes(state)

    def run(self, executable, directory, name, path, kind, problem):
        """Return the result of one test, a dictionary that the report keeps."""
        description, requirement = head_of(path, kind)
        result = {'name': name, 'kind': kind, 'description': description, 'requirement': requirement,
                  'verdict': 'ERROR', 'expected': 'ERROR', 'baseline': None, 'lines': [], 'notes': [], 'sha256': '',
                  'duration_ms': None, 'checks': None, 'failed_checks': None, 'seconds': 0}
        start = time.perf_counter()
        try:
            result['sha256'] = hash_file(path)
            check(not problem, problem)
            self.replay(executable, directory, path, result)
        except FAULTS as exc:
            result.update(verdict='ERROR', expected='ERROR', lines=[*result['lines'], *fault_text(exc).splitlines()])
        result['seconds'] = round(time.perf_counter() - start, 3)
        return result

    def replay(self, executable, directory, path, result):
        tick, options = self.state['tick'], self.options
        dataset, record = directory / 'test.bin', directory / 'record.bin'
        record.unlink(missing_ok=True)
        data = write_dataset(path, dataset, self.fields, tick, model=self.state.get('model'), require_expected=False,
                             tolerances=options['tolerances'])
        # The bytes that were read decide what was tested, not those of a moment before.
        result['sha256'] = data.hashes[path]
        if options['warmup'] and not data.log and data.checks is None:
            data.warmup = options['warmup']
        result['duration_ms'] = data.ticks * tick
        result['checks'] = None if data.checks is None else len(data.checks)
        result['notes'] = [*assumption_lines(self.state.get('assumptions', []), data.columns), *data.notes,
                           *([f'warm-up: ticks before {data.warmup} ms are not judged'] if data.warmup else [])]
        baselines, missing = self.baselines(result['name'], path)
        command = [executable, dataset.name, '--quiet', *(['--warmup', str(data.warmup)] if data.warmup else []),
                   *(['--record', record.name] if baselines or data.checks else [])]
        done = subprocess.run(command, cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                              errors='replace')
        judged = data.judged(tick)
        outcome, lines = Outcome(path, native_verdict(done, judged)), []
        if outcome.expected == 'FAIL':
            lines = [line for line in done.stdout.splitlines() if line.strip() not in ('', 'FAIL', 'NOT CHECKED')]
            lines = lines[-KEPT_LINES:]
            if not judged:
                lines.append(f'FAIL the native replay ended with code {done.returncode} and without a verdict')
        if data.checks is not None:
            outcome.expected, more = TestJudge(self.state, [path], [data], lambda _: record).process(0, outcome.expected)
            result['failed_checks'] = len(data.failed)
            lines += [line for line in more if not line.startswith('PASS')]
        if baselines:
            outcome.compared, more = baselines.process(0, record, outcome.expected, data, result['notes'])
            lines += more
        if missing:
            lines.append(missing)
        if outcome.verdict == 'NOT CHECKED' and not lines:
            lines.append('NOT CHECKED: the scenario expects nothing')
        result.update(verdict=outcome.verdict, expected=outcome.expected, baseline=outcome.compared, lines=lines)

    def baselines(self, name, path):
        """Return (the baseline files of one test or None, what to say about a missing one)."""
        old, new = (self.options[key] and baseline_path(self.options[key], name) for key in ('baseline', 'save_baseline'))
        missing = ''
        if old and not old.is_file():
            old, missing = None, 'no baseline of this test, so its values are compared with nothing'
        if not old and not new:
            return None, missing
        result = Baselines(self.state, self.work, [path], old and old.parent, new and new.parent,
                           self.options['keep_changes'])
        # One list and one look at the sources for all tests.
        result.results, result.sources = self.changes, self.sources
        return result, missing


def baseline_path(folder, name):
    return (folder / name).with_suffix(SUFFIX)


def check_baselines(tests, compare, save):
    """Stop before the build where the names or the folders of the baselines cannot work."""
    if compare:
        check(compare.is_dir(), f'The baseline folder {compare} does not exist')
        check(any(baseline_path(compare, name).is_file() for name, *_ in tests),
              f'The baseline folder {compare} has no baseline of any test of this suite')
    if compare or save:
        seen = {}
        for name, *_ in tests:
            other = seen.setdefault(baseline_path(Path(), name).as_posix().casefold(), name)
            check(other == name, f'{other} and {name} would share one baseline; rename one of them')
    if save:
        for name, *_ in tests:
            check(not baseline_path(save, name).exists(), f'Baseline already exists: {baseline_path(save, name)}')


def requirement_names(text):
    return [part.strip() for part in re.split(r'[,;\n]', text) if part.strip()]


def compare_reports(old, new):
    """What is different from an earlier report: {what: names of tests}, and the changed sources."""
    before, after = ({test['name']: test for test in data['tests']} for data in (old, new))
    both = [name for name in after if name in before]

    def good(test):
        return test['verdict'] in GOOD

    sources = [side['sources'] for side in (old, new)]
    return {
        'broken': [name for name in both if good(before[name]) and not good(after[name])],
        'fixed': [name for name in both if not good(before[name]) and good(after[name])],
        'still bad': [name for name in both if not good(before[name]) and not good(after[name])],
        'new': [name for name in after if name not in before],
        'removed': [name for name in before if name not in after],
        # A test that passes again may have been changed instead of the code.
        'edited': [name for name in both if before[name]['sha256'] != after[name]['sha256']],
        'sources': sorted(name for name in {*sources[0], *sources[1]} if sources[0].get(name) != sources[1].get(name))}


def junit_suite(tests):
    kinds = {'ERROR': 'error', 'FAIL': 'failure', 'CHANGED': 'failure', 'NOT CHECKED': 'skipped'}
    counts = Counter(kinds.get(test['verdict']) for test in tests)
    suite = ET.Element('testsuite', name='asw-sil', tests=str(len(tests)), failures=str(counts['failure']),
                       errors=str(counts['error']), skipped=str(counts['skipped']))
    for test in tests:
        case = ET.SubElement(suite, 'testcase', name=test['name'], time=f'{test["seconds"]:.3f}')
        scenario_properties(case, test['name'], [clean(line) for line in test['notes']])
        if test['requirement']:
            ET.SubElement(case.find('properties'), 'property', name='requirement', value=clean(test['requirement']))
        text = clean('\n'.join(test['lines']))
        ET.SubElement(case, 'system-out').text = text
        if test['verdict'] in kinds:
            message = clean(next(iter(test['lines']), test['verdict']))
            ET.SubElement(case, kinds[test['verdict']], message=message).text = text
    return suite


def clean(text):
    """Without the control characters that XML cannot hold; a crashing program may print anything."""
    return re.sub(r'[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]', '?', text)


def summary_text(tests):
    counts = Counter(test['verdict'] for test in tests)
    return f'{len(tests)} test{"s" * (len(tests) != 1)}: ' + ', '.join(
        f'{counts[verdict]} {verdict}' for verdict in reversed(ORDER) if counts[verdict])


def change_lines(changes, previous):
    """The differences from the earlier report for the console."""
    words = (('broken', 'no longer good'), ('fixed', 'good again'), ('new', 'new'), ('removed', 'no longer there'),
             ('edited', 'with another content'))
    lines = [f'  {len(changes[key])} {text}: {", ".join(changes[key][:10])}'
             + (f' and {len(changes[key]) - 10} more' if len(changes[key]) > 10 else '')
             for key, text in words if changes[key]]
    return [f'Since {previous}:', *(lines or ['  every test has the verdict that it had'])]


def run_suite(state, work, folder, options, *, build=None, html=None, previous=None, junit=None):
    """Run the tests of a folder and return the exit code.

    build holds the arguments for build_workspace, or is None to use the executable of the work directory. html is the
    report to write, previous an earlier one to compare with, junit a JunitReport.
    """
    from sil_report import read_report, write_report

    check(state.get('runtime', 1) >= 2 and state.get('quiet'),
          'This work directory was generated by an older version that cannot run a suite; regenerate it')
    tests, others = find_tests(folder, Path(state['project']).resolve())
    if options['baseline'] or options['save_baseline']:
        check(state.get('model') is not None, 'Baselines need a composition project')
        check_baselines(tests, options['baseline'], options['save_baseline'])
    # What cannot be read or written is said before the build, not after the last test.
    old = read_report(previous) if previous else None
    if html:
        check(previous is None or html != previous, 'The new report would replace the earlier one that it is compared with')
        html.parent.mkdir(parents=True, exist_ok=True)
    suite = Suite(state, work, options)
    data = {'format': 1, 'project': Path(state['project']).name, 'id': state['id'][:12], 'suite': folder.name,
            'created': datetime.now().astimezone().isoformat(timespec='seconds'), 'tick_ms': state['tick'],
            'settings': {key: state['settings'][key] for key in ('backend', 'compiler', 'cflags')},
            'baseline': options['baseline'].name if options['baseline'] else None, 'sources': suite.sources,
            'others': [list(item) for item in others], 'error': '', 'tests': []}

    def finish():
        changes = compare_reports(old, data) if old else None
        if html:
            write_report(html, data, {'name': previous.name, 'created': old['created'], **changes} if old else None)
        return changes

    try:
        executable = load_executable(work, state) if build is None else build_workspace(work, state, *build)
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        # A release that cannot be built has a report as well, in which no test is good.
        data['error'] = f'The program could not be built, so no test ran: {fault_text(exc)}'
        data['tests'] = [{'name': name, 'kind': kind, 'description': '', 'requirement': '', 'verdict': 'ERROR',
                          'expected': 'ERROR', 'baseline': None, 'lines': ['not run'], 'notes': [],
                          'sha256': hash_file(path), 'duration_ms': None, 'checks': None, 'failed_checks': None,
                          'seconds': 0} for name, path, kind, _ in tests]
        for test, (_, path, kind, _) in zip(data['tests'], tests):
            test['description'], test['requirement'] = head_of(path, kind)
        finish()
        raise
    with tempfile.TemporaryDirectory(prefix='suite-', dir=work) as temporary:
        for item in tests:
            result = suite.run(executable, Path(temporary).resolve(), *item)
            data['tests'].append(result)
            console(f'{result["verdict"]:<12}{result["name"]}')
            if result['verdict'] not in GOOD:
                console('\n'.join(f'    {line}' for line in result['lines']))
    if junit is not None and junit.path is not None:
        junit.publish(junit_suite(data['tests']))
    changes = finish()
    console('\n'.join([summary_text(data['tests']), *(f'Not a test: {name} ({reason})' for name, reason in others),
                       *(change_lines(changes, previous.name) if changes else []),
                       *([f'Report: {html}'] if html else [])]))
    return exit_code([test['verdict'] for test in data['tests']])
