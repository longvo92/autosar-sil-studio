"""The report of a suite: one HTML file that needs nothing else, and that a later report can be compared with.

The results stand in it a second time as JSON, so that the file archived with a release is all that the next one needs.
"""
from collections import Counter
from html import escape
import json
from pathlib import Path
import re
import tempfile

from sil_contract import check
from sil_suite import GOOD, ORDER, requirement_names
from sil_testcase import DRAFT


FORMAT = 1
DATA = re.compile(r'<script type="application/json" id="asw-sil-suite">(.*?)</script>', re.S)
COLORS = {'ERROR': 'bad', 'FAIL': 'bad', 'CHANGED': 'warn', 'NOT CHECKED': 'open', 'PASS': 'good', 'UNCHANGED': 'good'}
STYLE = """
:root{color-scheme:light dark;--text:#1d2126;--soft:#5b636d;--line:#d9dde2;--back:#fff;--panel:#f5f6f8;
--good:#1a7f3c;--bad:#b3261e;--warn:#9a5b00;--open:#55606c}
@media(prefers-color-scheme:dark){:root{--text:#e4e7eb;--soft:#a0a8b2;--line:#3a4048;--back:#16191d;--panel:#1f2329;
--good:#5cc981;--bad:#ff8a80;--warn:#f0b35a;--open:#a9b4c0}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:1080px;padding:28px 20px 60px;font:15px/1.5 "Segoe UI",system-ui,sans-serif;
color:var(--text);background:var(--back)}
h1{font-size:24px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px}
p{margin:6px 0}.soft{color:var(--soft)}
.total{font-size:20px;font-weight:600;margin:18px 0 4px}
.good{color:var(--good)}.bad{color:var(--bad)}.warn{color:var(--warn)}.open{color:var(--open)}
table{border-collapse:collapse;width:100%}th{text-align:left;color:var(--soft);font-weight:600}
.changes th{width:290px}.changes .number{width:50px}
th,td{padding:6px 12px 6px 0;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}
.verdict{font-weight:600;white-space:nowrap}.number{text-align:right;white-space:nowrap}
details{border-bottom:1px solid var(--line)}summary{cursor:pointer;padding:8px 0;overflow-wrap:anywhere}
summary .verdict{display:inline-block;min-width:112px}details>div{padding:0 0 14px 18px}
pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--panel);padding:10px 12px;margin:8px 0;
font:13px/1.5 Consolas,monospace}
ul{margin:4px 0;padding-left:20px}li{overflow-wrap:anywhere}
.filter{margin:0 0 8px}.filter label{margin-right:16px;white-space:nowrap}
.off{display:none}
@media print{.filter{display:none}body{max-width:none;padding:0}}
"""
# Without scripts everything is shown and only the filter is missing.
SCRIPT = """
const boxes=[...document.querySelectorAll('.filter input')];
document.querySelector('.filter').hidden=false;
function show(){const on=new Set(boxes.filter(b=>b.checked).map(b=>b.value));
document.querySelectorAll('details[data-verdict]').forEach(d=>d.classList.toggle('off',!on.has(d.dataset.verdict)))}
boxes.forEach(b=>b.addEventListener('change',show));
window.addEventListener('beforeprint',()=>document.querySelectorAll('details[data-verdict]').forEach(
d=>{if(d.dataset.good!=='1')d.open=true}));
"""
CHANGES = (('broken', 'No longer good', 'bad'), ('fixed', 'Good again', 'good'), ('still bad', 'Still not good', 'bad'),
           ('new', 'New', ''), ('removed', 'No longer in the suite', 'warn'),
           ('edited', 'The test or its data was changed', 'warn'))


def anchor(name):
    return 'test-' + re.sub(r'[^A-Za-z0-9]', lambda found: f'_{ord(found[0]):x}_', name)


def moment(text):
    """An ISO time as it is read: date, hour and minute, and the time zone."""
    return re.sub(r'^(\d{4}-\d\d-\d\d)T(\d\d:\d\d):\d\d(.*)$', r'\1 \2 \3', text)


def verdict(text):
    return f'<span class="verdict {COLORS[text]}">{escape(text)}</span>'


def draft_mark(test):
    return ' <span class="warn">(draft)</span>' if test.get('draft') else ''


def link(name, known):
    return f'<a href="#{anchor(name)}">{escape(name)}</a>' if name in known else escape(name)


def listed(items):
    return '<ul>' + ''.join(f'<li>{item}</li>' for item in items) + '</ul>'


def change_part(changes, known):
    if changes is None:
        return ''

    def moved(name, key):
        found = changes['verdicts'].get(name) if key != 'edited' else None
        return f' <span class="soft">({escape(" to ".join(found))})</span>' if found else ''

    head = f'<h2>Since the last report</h2><p class="soft">Compared with {escape(changes["name"])} of ' \
           f'{escape(moment(changes["created"]))}</p>'
    rows = [f'<tr><th scope="row" class="{color}">{escape(label)}</th><td class="number">{len(changes[key])}</td>'
            f'<td>{", ".join(link(name, known) + moved(name, key) for name in changes[key])}</td></tr>'
            for key, label, color in CHANGES if changes[key]]
    sources = changes['sources']
    text = f'Source files that differ: {escape(", ".join(sources))}' if sources else \
        'The source files of the application are the same.'
    return head + (f'<table class="changes">{"".join(rows)}</table>' if rows else '<p>Every test is good, as before.</p>') + f'<p>{text}</p>'


def requirement_part(tests):
    """Every requirement with its tests; one is good only if all of them are."""
    found = {}
    for test in tests:
        for name in requirement_names(test['requirement']):
            found.setdefault(name, []).append(test)
    if not found:
        return ''
    without = [test['name'] for test in tests if not requirement_names(test['requirement'])]
    known = {test['name'] for test in tests}
    rows = []
    for name in sorted(found, key=str.casefold):
        worst = min((test['verdict'] for test in found[name]), key=ORDER.index)
        rows.append(f'<tr><td>{escape(name)}</td><td>{verdict(worst)}</td>'
                    f'<td>{", ".join(link(test["name"], known) + draft_mark(test) for test in found[name])}</td></tr>')
    more = f'<p class="soft">Without a requirement: {", ".join(link(name, known) for name in without)}</p>' if without else ''
    return ('<h2>Requirements</h2><table><thead><tr><th>Requirement</th><th>Verdict</th><th>Tests</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>{more}')


def shared_notes(tests):
    """The assumptions that hold in every test that ran; they are listed once."""
    ran = [test['notes'] for test in tests if test['duration_ms'] is not None]
    if len(ran) < 2:
        return []
    common = set(ran[0]).intersection(*ran[1:])
    # What makes a verdict milder, or doubtful, stays with its test.
    return [note for note in ran[0] if note in common and not note.startswith('tolerance of ') and note != DRAFT]


def test_part(test, common):
    good = test['verdict'] in GOOD
    facts = [test['kind']]
    if test['duration_ms'] is not None:
        facts.append(f'{test["duration_ms"]} ms simulated')
    if test['checks'] is not None:
        facts.append(f'{test["checks"]} checks' + (f', {test["failed_checks"]} failed' if test['failed_checks'] else ''))
    if test['baseline']:
        facts.append(f'expected values {test["expected"]}, baseline {test["baseline"]}')
    facts.append(f'ran {test["seconds"]:.1f} s')
    notes = [note for note in test['notes'] if note not in common]
    # A tolerance turns a FAIL into a PASS, so it stands beside the verdict and not among the other notes.
    tolerances = [note for note in notes if note.startswith('tolerance of ')]
    others = [note for note in notes if note not in tolerances]
    body = [f'<p>Requirement: {escape(test["requirement"])}</p>' if test['requirement'] else '',
            f'<p class="soft">{escape("; ".join(facts))}</p>',
            f'<pre>{escape(chr(10).join(test["lines"]))}</pre>' if test['lines'] else '',
            f'<p>Tolerances</p>{listed(map(escape, tolerances))}' if tolerances else '',
            f'<p>Assumptions of this test</p>{listed(map(escape, others))}' if others else '']
    title = f' <span class="soft">{escape(test["description"])}</span>' if test['description'] else ''
    return (f'<details id="{anchor(test["name"])}" data-verdict="{test["verdict"]}" data-good="{int(good)}"'
            f'{"" if good else " open"}><summary>{verdict(test["verdict"])}{escape(test["name"])}{draft_mark(test)}{title}</summary>'
            f'<div>{"".join(body)}</div></details>')


def report_text(data, changes=None):
    """The HTML of the results of a suite; changes is what compare_reports found, with the name of the earlier one."""
    tests = sorted(data['tests'], key=lambda test: ORDER.index(test['verdict']))
    counts = Counter(test['verdict'] for test in tests)
    good = sum(counts[name] for name in GOOD)
    drafts = sum(bool(test.get('draft')) for test in tests)
    known, common = {test['name'] for test in tests}, shared_notes(tests)
    settings = data['settings']
    compiler = ' '.join([settings['backend'], *([Path(settings['compiler']).name] if settings['compiler'] else []),
                         *settings['cflags']])
    facts = [f'project {data["project"]} ({data["id"]})', moment(data['created']), f'base tick {data["tick_ms"]} ms',
             f'built with {compiler}',
             f'values compared with the baselines in {data["baseline"]}' if data['baseline'] else 'no baseline']
    total = 'All tests are good' if good == len(tests) else f'{len(tests) - good} of {len(tests)} tests are not good'
    filters = ''.join(f'<label><input type="checkbox" value="{name}" checked> {name} ({counts[name]})</label>'
                      for name in ORDER if counts[name])
    # A closing tag inside a text must not end the script element.
    stored = json.dumps(data, ensure_ascii=False).replace('<', '\\u003c')
    title = f'Suite {data["suite"]}'
    return ''.join([
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        f'<title>{escape(title)}</title><style>{STYLE}</style></head><body><h1>{escape(title)}</h1>',
        f'<p class="soft">{escape("; ".join(facts))}</p>',
        f'<p class="total {"good" if good == len(tests) else "bad"}">{total}</p>',
        '<p>' + ', '.join(f'{counts[name]} {verdict(name)}' for name in reversed(ORDER) if counts[name]) + '</p>',
        f'<p class="warn">{drafts} of the tests are drafts: nobody has approved what they expect.</p>' if drafts else '',
        f'<pre class="bad">{escape(data["error"])}</pre>' if data['error'] else '',
        change_part(changes, known), requirement_part(tests),
        f'<h2>Tests</h2><div class="filter" hidden>{filters}</div>', *(test_part(test, common) for test in tests),
        f'<h2>Assumptions of every test</h2>{listed(map(escape, common))}' if common else '',
        '<h2>Files that are no test</h2>' + listed(f'{escape(name)}: {escape(reason)}' for name, reason in data['others'])
        if data['others'] else '',
        '<h2>What this says</h2><p class="soft">The tests ran the C code of the application on a PC (SIL). PASS means '
        'that every expected value was met within the tolerances named above, UNCHANGED that no value differs from the '
        'baseline, which does not prove that the behavior is correct. NOT CHECKED means that nothing was compared.</p>',
        f'<script type="application/json" id="asw-sil-suite">{stored}</script><script>{SCRIPT}</script></body></html>\n'])


def write_report(path, data, changes=None):
    text = report_text(data, changes)
    with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf-8', errors='replace',
                                     newline='\n') as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_report(path):
    """The results in an earlier report; anything else than such a report is an error, never an empty one."""
    check(path.is_file(), f'The earlier report {path} does not exist')
    found = DATA.search(path.read_text(encoding='utf-8', errors='replace'))
    check(found, f'{path} is not a report of a suite')
    try:
        data = json.loads(found[1])
        version = data['format']
        complete = version != FORMAT or (
            isinstance(data['created'], str) and isinstance(data['sources'], dict) and isinstance(data['tests'], list)
            and all(isinstance(test['name'], str) and test['verdict'] in ORDER and isinstance(test['sha256'], str)
                    for test in data['tests']))
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f'Damaged report {path}: {exc!r}') from exc
    check(version == FORMAT, f'The report {path} has format {version}; this version reads format {FORMAT}')
    check(complete, f'Damaged report {path}')
    return data
