"""The studio without a display: reading results, decimation, scenarios, messages and export. Hand-made data."""
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import time
import unittest


HAVE_NUMPY = importlib.util.find_spec('numpy') is not None
TICKS, TICK_MS = 8, 10


def column(kind, name, type_name, role='output', scaling=None, count=None, status=None):
    width = {'uint8': 1, 'boolean': 1, 'sint16': 2, 'uint16': 2, 'uint32': 4, 'float32': 4}[type_name]
    return {'kind': kind, 'name': name, 'group': name, 'role': role, 'type': type_name, 'width': width,
            'scaling': scaling, 'count': count, 'status': status}


def rows_of(columns, values):
    from sil_result import pack

    ticks = len(values[0])
    return b''.join(pack([values[index][tick]], spec['type'])
                    for tick in range(ticks) for index, spec in enumerate(columns))


def signal(name, type_name, writer, readers, columns=None, **extra):
    return {'name': name, 'type': type_name, 'writer': writer, 'readers': readers, 'columns': columns or [name],
            **extra}


def hand_made(folder):
    """A controller that reads a speed and a mode, writes a torque, keeps a state and reports to a service."""
    from sil_result import pack, write_result

    endpoint = 'ctrl.Dem.Report'
    columns = [
        column('signal', 'Speed', 'uint16', 'input'),
        column('signal', 'Torque', 'sint16', scaling=['-5', '1', '10']),
        column('signal', 'Mode', 'uint8'),
        column('call', f'count.{endpoint}', 'uint16', count=None),
        column('call', f'status.{endpoint}', 'uint16', count=f'count.{endpoint}'),
        column('call', f'in.{endpoint}.Event', 'uint8', count=f'count.{endpoint}'),
        column('call', f'out.{endpoint}.Code', 'uint16', count=f'count.{endpoint}', status=f'status.{endpoint}'),
        column('stub', 'status.report', 'uint16', 'input'),
        column('irv', 'ctrl.State', 'uint8', 'irv'),
    ]
    values = [
        [0, 10, 20, 30, 40, 50, 60, 70],
        [5, 15, -25, 35, 45, 55, 65, 75],
        [0, 1, 2, 1, 0, 0, 2, 2],
        [0, 1, 1, 0, 2, 0, 0, 0],
        [0, 0, 7, 0, 0, 0, 0, 0],
        [0, 3, 4, 0, 5, 0, 0, 0],
        [0, 11, 0, 0, 13, 0, 0, 0],
        [0] * 8,
        [0, 0, 1, 1, 1, 2, 2, 2],
    ]
    expected_torque = [5, 15, -20, 35, 45, 55, 60, 75]
    baseline_torque = [5, 15, -25, 35, 44, 55, 65, 75]
    entries = {
        'rows': rows_of(columns, values),
        'expected/0': pack(expected_torque, 'sint16'), 'mismatch/0': pack([2, 6], 'uint32'),
        'expected/1': pack([0, 1, 2, 1, 0, 1, 2, 2], 'uint8'), 'mismatch/1': pack([5], 'uint32'),
        'baseline/0': pack(baseline_torque, 'sint16'), 'change/0': pack([4], 'uint32'),
        'baseline/1': pack([0, 1, 2, 1, 0, 0, 2, 2], 'uint8'), 'change/1': pack([], 'uint32'),
        'logged/0/t': pack([3.0, 25.0, 71.0], 'float64'), 'logged/0/v': pack([0.0, 1.0, -3.0], 'float64'),
        'logged/1/t': pack([12.0], 'float64'), 'logged/1/v': pack([4.5], 'float64'),
    }
    metadata = {
        'verdict': 'FAIL', 'expected_verdict': 'FAIL', 'compared_verdict': 'CHANGED', 'messages': [],
        'assumptions': ['input Speed held at 0'], 'tick_ms': TICK_MS, 'ticks': TICKS, 'warmup_ms': 10,
        'created': '2026-01-01T00:00:00+00:00', 'scenario': {'name': 'drive.csv', 'path': 'drive.csv'},
        'columns': columns, 'inputs': [], 'hashes': {},
        'composition': {
            'components': ['sensor', 'ctrl', 'sink'],
            'signals': [signal('Speed', 'uint16', None, ['ctrl'], unit='km/h'),
                        signal('Torque', 'sint16', 'ctrl', ['sink'], unit='Nm'),
                        signal('Mode', 'uint8', 'ctrl', [], enum=[[0, 'OFF'], [1, 'ON'], [2, 'LIMP']])],
            'irvs': [{'instance': 'ctrl', 'name': 'State', 'column': 'ctrl.State'}],
            'services': [{'name': 'report', 'server': None, 'clients': [{
                'instance': 'ctrl', 'endpoint': endpoint,
                'arguments': [{'name': 'Event', 'direction': 'in', 'type': 'uint8',
                               'enum': [[3, 'PASSED'], [4, 'FAILED']]},
                              {'name': 'Code', 'direction': 'out', 'type': 'uint16'}]}]}],
            'schedule': [{'instance': 'ctrl', 'name': 'Init', 'period': None, 'offset': 0},
                         {'instance': 'sensor', 'name': 'Read', 'period': 10, 'offset': 0},
                         {'instance': 'ctrl', 'name': 'Step', 'period': 20, 'offset': 10},
                         {'instance': 'sink', 'name': 'Apply', 'period': 40, 'offset': 0}]},
        'expected': [{'column': 1, 'field': 'expect.Torque', 'tolerance': 0, 'data': 'expected/0'},
                     {'column': 2, 'field': 'expect.Mode', 'tolerance': 0, 'data': 'expected/1'}],
        'mismatches': [{'column': 1, 'field': 'expect.Torque', 'count': 2, 'first_tick': 2, 'data': 'mismatch/0'},
                       {'column': 2, 'field': 'expect.Mode', 'count': 1, 'first_tick': 5, 'data': 'mismatch/1'}],
        'baseline': {'name': 'drive.silbase', 'verdict': 'CHANGED', 'result': {'first_ms': 40}, 'columns': [
            {'column': 1, 'type': 'sint16', 'scaling': ['-5', '1', '10'], 'values': 'baseline/0',
             'changes': 'change/0', 'count': 1},
            {'column': 2, 'type': 'uint8', 'scaling': None, 'values': 'baseline/1', 'changes': 'change/1',
             'count': 0}]},
        'logged': [{'name': 'Mode', 'signal': 'Mode', 'source': 'Msg.Mode', 'samples': 3, 'times': 'logged/0/t',
                    'values': 'logged/0/v'},
                   {'name': 'Ecu_Only', 'signal': None, 'source': 'Msg.Only', 'samples': 1, 'times': 'logged/1/t',
                    'values': 'logged/1/v'}],
        'held': [{'column': 0, 'spans': [[0, 30]]}],
    }
    path = Path(folder) / 'run.silrun'
    write_result(path, metadata, entries)
    return path


@unittest.skipUnless(HAVE_NUMPY, 'Optional numpy is unavailable')
class TestModel(unittest.TestCase):
    def setUp(self):
        from studio.model import Run

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_data = Run.load(hand_made(temp.name))

    def column(self, key):
        return self.run_data.by_key[key]

    def test_values_in_raw_and_physical_units(self):
        run, torque = self.run_data, self.column('signal:Torque')
        self.assertEqual(run.values(torque).tolist(), [5, 15, -25, 35, 45, 55, 65, 75])
        self.assertEqual(run.series(torque, physical=False).tolist()[:3], [5, 15, -25])
        self.assertEqual(run.series(torque).tolist()[:3], [0.0, 1.0, -3.0])
        self.assertEqual(run.expected(torque).tolist()[2], -2.5)
        self.assertEqual(run.baseline(torque).tolist()[4], 3.9)
        self.assertEqual(run.tolerance(torque), 0)
        self.assertIsNone(run.expected(self.column('signal:Speed')))
        self.assertIsNone(run.baseline(self.column('irv:ctrl.State')))
        self.assertEqual((torque.unit, torque.writer, torque.readers), ('Nm', 'ctrl', ('sink',)))
        self.assertEqual((run.time_ms(3), run.tick_at(39.9), run.tick_at(-5), run.tick_at(1e9)), (30, 3, 0, 7))
        self.assertEqual(run.duration_ms, 80)

    def test_a_call_gives_no_value_without_a_call(self):
        import numpy as np

        run = self.run_data
        status = run.series(self.column('call:status.ctrl.Dem.Report'))
        self.assertEqual(np.isnan(status).tolist(), [True, False, False, True, False, True, True, True])
        code = run.series(self.column('call:out.ctrl.Dem.Report.Code'))
        # A failed call gives no output.
        self.assertEqual(np.isnan(code).tolist(), [True, False, True, True, False, True, True, True])
        self.assertIsNone(run.sample(self.column('call:out.ctrl.Dem.Report.Code'), 2).raw)

    def test_sample_at_a_tick(self):
        run = self.run_data
        sample = run.sample(self.column('signal:Torque'), 2)
        self.assertEqual((sample.raw, sample.physical, sample.expected, sample.baseline, sample.text),
                         (-25, -3.0, -2.5, -3.0, ''))
        mode = self.column('signal:Mode')
        sample = run.sample(mode, 2)
        self.assertEqual((sample.raw, sample.text, sample.logged, sample.logged_ms), (2, 'LIMP', 0.0, 3.0))
        self.assertEqual((run.sample(mode, 3).logged, run.sample(mode, 7).logged), (1.0, 1.0))
        self.assertIsNone(run.sample(mode, 0).logged)
        only = self.column('logged:Ecu_Only')
        self.assertEqual((run.sample(only, 7).logged, run.sample(only, 7).raw, run.values(only)), (4.5, None, None))
        self.assertEqual(run.sample(self.column('call:in.ctrl.Dem.Report.Event'), 2).text, 'FAILED')

    def test_logged_samples_keep_their_times(self):
        run = self.run_data
        times, values = run.logged(self.column('signal:Mode'))
        self.assertEqual((times.tolist(), values.tolist()), ([3.0, 25.0, 71.0], [0.0, 1.0, -3.0]))
        self.assertIsNone(run.logged(self.column('signal:Speed')))
        self.assertEqual(run.held(self.column('signal:Speed')), [[0, 30]])
        self.assertEqual(run.held(self.column('signal:Mode')), [])

    def test_mismatches_and_changes(self):
        from studio.model import CHANGE, MISMATCH

        run, torque, mode = self.run_data, self.column('signal:Torque'), self.column('signal:Mode')
        self.assertEqual(run.first(MISMATCH), (2, torque))
        self.assertEqual(run.first(CHANGE), (4, torque))
        self.assertEqual(run.marked_columns(MISMATCH), [torque, mode])
        self.assertEqual(run.marked_columns(CHANGE), [torque])
        self.assertEqual(run.next(MISMATCH, 2), (5, mode))
        self.assertEqual(run.next(MISMATCH, 2, torque), (6, torque))
        self.assertIsNone(run.next(MISMATCH, 6))
        self.assertIsNone(run.next(CHANGE, 4))
        self.assertEqual((run.marks(torque), run.marks(mode), run.marks(self.column('signal:Speed'))),
                         ((MISMATCH, CHANGE), (MISMATCH,), ()))

    def test_runnables_of_a_tick_in_order(self):
        run = self.run_data
        self.assertEqual([name for _, name, _ in run.runnables(0)], ['Init', 'Read', 'Apply'])
        self.assertEqual([name for _, name, _ in run.runnables(1)], ['Read', 'Step'])
        self.assertEqual([name for _, name, _ in run.runnables(2)], ['Read'])
        self.assertEqual([name for _, name, _ in run.runnables(4)], ['Read', 'Apply'])

    def test_calls_of_a_tick(self):
        run = self.run_data
        self.assertEqual(run.calls(0), [])
        call, = run.calls(2)
        self.assertEqual((call.instance, call.service, call.count, call.status), ('ctrl', 'report', 1, 7))
        self.assertEqual(call.arguments, (('Event', 'in', 'FAILED'), ('Code', 'out', 'unavailable')))

    def test_connections(self):
        from studio.model import IRVS

        run = self.run_data
        self.assertEqual((run.writer('Torque'), run.readers('Torque'), run.writer('Speed')), ('ctrl', ['sink'], None))
        upstream = {source: [item.key for item in columns] for source, columns in run.upstream('Torque').items()}
        self.assertEqual(upstream, {None: ['signal:Speed'], IRVS: ['irv:ctrl.State'],
                                    'service report': ['call:out.ctrl.Dem.Report.Code']})
        self.assertEqual(run.upstream('Speed'), {})
        self.assertEqual(list(run.downstream('Torque')), ['sink'])
        self.assertEqual(list(run.downstream('Mode')), [None])
        self.assertEqual({reader: [item.name for item in columns]
                          for reader, columns in run.consumers('ctrl').items()},
                         {'sink': ['Torque'], None: ['Mode']})
        self.assertEqual(list(run.consumers(None)), ['ctrl'])

    def test_connections_leave_out_what_the_code_does_not_read(self):
        from studio.model import UNREAD

        run = self.run_data
        speed, torque = run.signals['Speed'], run.signals['Torque']
        speed['readers'], speed['unread'] = ['ctrl', 'sink'], ['sink']
        torque['unread'] = ['sink']
        self.assertEqual((run.readers('Speed'), run.readers('Torque')), (['ctrl'], []))
        self.assertEqual(run.feeders('sink'), {})
        self.assertEqual([item.name for item in run.unread('sink')], ['Speed', 'Torque'])
        self.assertEqual((run.unread('ctrl'), run.unread(None)), ([], []))
        self.assertEqual(list(run.consumers(None)), ['ctrl'])
        # It is connected, so it does not leave the composition.
        self.assertEqual({reader: [item.name for item in columns]
                          for reader, columns in run.consumers('ctrl').items()},
                         {UNREAD: ['Torque'], None: ['Mode']})
        # An input that nobody reads is found from the signal only.
        speed['unread'] = ['ctrl', 'sink']
        self.assertEqual(run.consumers(None), {})
        self.assertEqual([item.name for item in run.unread(None)], ['Speed'])
        self.assertEqual(list(run.downstream('Speed')), [UNREAD])
        # A component with two ports on a signal reads it with either.
        speed['readers'], speed['unread'] = ['ctrl', 'ctrl'], ['ctrl']
        self.assertEqual(run.readers('Speed'), ['ctrl'])

    def test_tree_holds_every_signal_once_under_its_writer(self):
        tree = {title: {group: [item.name for item in columns] for group, columns in groups}
                for title, groups in self.run_data.tree()}
        self.assertEqual([title for title, _ in self.run_data.tree()], ['Scenario inputs', 'ctrl', 'Logged only'])
        self.assertEqual(tree['Scenario inputs'], {'': ['Speed'], 'Stub responses': ['status.report']})
        self.assertEqual(tree['ctrl'][''], ['Torque', 'Mode'])
        self.assertEqual(tree['ctrl']['IRVs'], ['ctrl.State'])
        self.assertEqual(len(tree['ctrl']['Calls']), 4)
        self.assertEqual(tree['Logged only'], {'': ['Ecu_Only']})
        keys = [column.key for _, groups in self.run_data.tree() for _, columns in groups for column in columns]
        self.assertEqual(sorted(keys), sorted(column.key for column in self.run_data.columns))

    def test_export_csv(self):
        from studio.session import export_csv

        run = self.run_data
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'out.csv'
            export_csv(run, [self.column('signal:Torque'), self.column('call:status.ctrl.Dem.Report')], path)
            with path.open(newline='', encoding='utf-8') as stream:
                rows = list(csv.reader(stream))
            export_csv(run, [self.column('signal:Torque')], path, physical=False)
            with path.open(newline='', encoding='utf-8') as stream:
                raw = list(csv.reader(stream))
        self.assertEqual(rows[0], ['time_ms', 'Torque', 'Torque.expected', 'Torque.baseline',
                                   'status.ctrl.Dem.Report'])
        self.assertEqual(rows[1], ['0', '0', '0', '0', ''])
        self.assertEqual(rows[3], ['20', '-3', '-2.5', '-3', '7'])
        self.assertEqual(len(rows), TICKS + 1)
        self.assertEqual(raw[3], ['20', '-25', '-20', '-25'])

    def test_export_csv_of_an_infinite_scaled_value(self):
        import numpy as np
        from types import SimpleNamespace
        from studio.session import export_csv

        run = SimpleNamespace(ticks=2, time_ms=lambda tick: tick * 10, series=lambda *_: np.array([1.5, np.inf]),
                              expected=lambda *_: None, baseline=lambda *_: None)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'out.csv'
            export_csv(run, [SimpleNamespace(name='Ratio', is_float=True, scaled=True)], path)
            self.assertEqual(path.read_text(encoding='utf-8').splitlines(), ['time_ms,Ratio', '0,1.5', '10,inf'])


@unittest.skipUnless(HAVE_NUMPY, 'Optional numpy is unavailable')
class TestTolerances(unittest.TestCase):
    """What the display says is accepted is what the verdict accepts, also where several checks hold in one tick."""

    def shown(self, *checks, limits=None, scaling=None):
        """The words and the band of the last of ten ticks."""
        import numpy as np
        from studio.model import Column, Run, physical_values

        run = Run.__new__(Run)
        run.ticks, run.tick_ms, run._cache = 10, 10, {}
        column = Column(0, 'signal:X', 'signal', 'X', 'output', 'uint16', scaling)
        full = {'first': 9, 'last': 9, 'reach': False, 'tolerance': 0, 'slack': 0, 'equals': None}
        run._expected = {0: {'checks': [{**full, **item} for item in checks]}}
        wanted = [item['equals'] for item in checks if item.get('equals') is not None][-1]
        run.expected = lambda column, physical=True: np.full(
            10, physical_values(column.scaling, wanted) if physical else wanted, dtype=float)
        run.limits = lambda column, physical=True: None if limits is None else tuple(
            np.full(10, value, dtype=float) for value in limits)
        bands = run.bands(column)
        return run.with_tolerance(column, 9, 'X'), run.with_tolerance(column, 9, 'X', limits=True), \
            None if bands is None else (bands[0][9], bands[1][9])

    def test_a_limit_gets_no_tolerance_and_cuts_the_band(self):
        self.assertEqual(self.shown({'equals': 10, 'tolerance': 0.5}, {'first': 0, 'slack': 2},
                                    limits=(float('nan'), 10)),
                         ('X (9.5 to 10)', 'X, \u00b1 20 ms', (9.5, 10)))

    def test_the_narrowest_of_two_checks_counts(self):
        wide = {'first': 0, 'equals': 10, 'tolerance': 5}
        self.assertEqual(self.shown(wide, {'equals': 10, 'tolerance': 1}), ('X \u00b1 1', 'X', (9, 11)))
        self.assertEqual(self.shown(wide, {'equals': 14, 'tolerance': 3}), ('X (11 to 15)', 'X', (11, 15)))
        self.assertEqual(self.shown(wide, {'equals': 10}), ('X', 'X', (10, 10)))
        self.assertEqual(self.shown(wide, {'equals': 30, 'tolerance': 1})[0], 'X (no value meets all checks)')
        self.assertEqual(self.shown({'equals': 10})[2], None)

    def test_the_band_of_a_falling_scaling(self):
        text, _, band = self.shown({'equals': 40, 'tolerance': 1}, scaling=['100', '-0.5', '1'])
        self.assertEqual((text, band), ('X \u00b1 1', (79, 81)))


@unittest.skipUnless(HAVE_NUMPY, 'Optional numpy is unavailable')
class TestDrawing(unittest.TestCase):
    def test_short_ranges_are_drawn_step_by_step(self):
        import numpy as np
        from studio.model import decimate

        ticks, values = decimate(np.array([1.0, 2.0, 3.0]), 0, 3, 100)
        self.assertEqual(ticks.tolist(), [0, 1, 1, 2, 2, 3])
        self.assertEqual(values.tolist(), [1, 1, 2, 2, 3, 3])

    def test_no_peak_disappears(self):
        import numpy as np
        from studio.model import decimate

        data = np.zeros(30000)
        data[12345], data[23456] = 100.0, -50.0
        for bins in (1, 7, 300, 1000):
            with self.subTest(bins=bins):
                ticks, values = decimate(data, 0, len(data), bins)
                # Four values per bin, and at most two bins per pixel.
                self.assertLessEqual(len(values), 10 * bins)
                # No bin is wider than a pixel, or a column of the picture would stay empty.
                self.assertLessEqual(np.diff(ticks[::5]).max(initial=0), 30000 / bins)
                self.assertEqual((values.max(), values.min()), (100.0, -50.0))
                # A peak is drawn at most one pixel away from its tick.
                width = 30000 / bins
                self.assertLessEqual(abs(ticks[values.argmax()] - 12345), width)
                self.assertTrue(np.all(np.diff(ticks) >= 0))
        data[100:200] = np.nan
        _, values = decimate(data, 0, 30000, 300)
        self.assertEqual(np.nanmax(values), 100.0)
        self.assertTrue(np.isnan(values).any())

    def test_invalid_values_are_found_and_missing_ones_are_not(self):
        import numpy as np
        from types import SimpleNamespace
        from studio.model import Run

        run = SimpleNamespace(values=lambda _: np.array([1, np.nan, np.inf, np.nan], dtype='<f4'),
                              available=lambda _: None)
        column = SimpleNamespace(kind='signal', is_float=True)
        self.assertEqual(Run.invalid_ticks(run, column).tolist(), [1, 2, 3])
        run.available = lambda _: [True, True, True, False]
        self.assertEqual(Run.invalid_ticks(run, column).tolist(), [1, 2])

    def test_spans(self):
        from studio.model import merge_spans, spans

        found = spans([1, 2, 3, 7, 9, 10])
        self.assertEqual(found.tolist(), [[1, 4], [7, 8], [9, 11]])
        self.assertEqual(merge_spans(found, 1).tolist(), [[1, 4], [7, 11]])
        self.assertEqual(spans([]).tolist(), [])


@unittest.skipUnless(HAVE_NUMPY, 'Optional numpy is unavailable')
class TestLoadTime(unittest.TestCase):
    def test_250_columns_of_30000_ticks_load_quickly(self):
        import numpy as np
        from sil_result import write_result
        from studio.model import Run

        columns = [column('signal', f'S{index}', 'uint16') for index in range(250)]
        rows = (np.arange(30000 * 250, dtype=np.uint32) % 997).astype('<u2').tobytes()
        metadata = {'verdict': 'PASS', 'messages': [], 'assumptions': [], 'tick_ms': 10, 'ticks': 30000,
                    'warmup_ms': 0, 'columns': columns, 'inputs': [], 'expected': [], 'mismatches': [],
                    'baseline': None, 'logged': [], 'held': [], 'composition': {
                        'components': ['c'], 'signals': [signal(f'S{index}', 'uint16', 'c', []) for index in
                                                         range(250)], 'irvs': [], 'services': [], 'schedule': []}}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'big.silrun'
            write_result(path, metadata, {'rows': rows})
            start = time.perf_counter()
            run = Run.load(path)
            for item in run.columns[:20]:
                run.series(item)
            seconds = time.perf_counter() - start
        self.assertLess(seconds, 2.0)


class TestSession(unittest.TestCase):
    """What needs neither Qt nor numpy."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_scenarios_of_a_project(self):
        from studio.session import find_scenarios, is_log_scenario, is_test_case, read_project

        codegen = self.root / 'code gen'
        codegen.mkdir()
        (self.root / 'project.json').write_text(json.dumps(
            {'arxml': [], 'root': 'code gen', 'scenario': 'base.csv'}), encoding='utf-8')
        for path, text in ((self.root / 'base.csv', 'time_ms,set.a\n'), (self.root / 'map.csv', 'Side,Interface\n'),
                           (self.root / 'drive.json', '{"log": "d.blf"}'), (self.root / 'other.json', '{"a": 1}'),
                           (codegen / 'Sample_scenario.csv', 'time_ms,set.a\n'),
                           (self.root / 'signals.csv', 'time_ms,Torque,Torque.expected\n')):
            path.write_text(text, encoding='utf-8')
        data = read_project(self.root / 'project.json')
        found = find_scenarios(self.root / 'project.json', data)
        self.assertEqual([path.name for path in found], ['base.csv', 'drive.json', 'Sample_scenario.csv'])
        # A test case that was made from a log is long, unlike every other scenario.
        from sil_testcase import case_text

        steps = [{'time_ms': 10 * tick, 'set': {'Signal': tick}} for tick in range(4000)]
        (self.root / 'long.json').write_text(case_text({'description': 'x', 'steps': steps}), encoding='utf-8')
        (self.root / 'other-long.json').write_text(json.dumps({'steps': list(range(40000))}), encoding='utf-8')
        self.assertGreater((self.root / 'long.json').stat().st_size, 100_000)
        self.assertEqual([path.name for path in find_scenarios(self.root / 'project.json', {})
                          if 'long' in path.name], ['long.json'])
        self.assertTrue(is_test_case(self.root / 'long.json'))
        # What a file is follows its content.
        (self.root / 'long.json').write_text('{"log": "d.blf"}', encoding='utf-8')
        self.assertEqual((is_test_case(self.root / 'long.json'), is_log_scenario(self.root / 'long.json')), (False, True))
        with self.assertRaisesRegex(ValueError, 'is not a project file'):
            read_project(self.root / 'other.json')
        (self.root / 'broken.json').write_text('{', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Cannot read the project'):
            read_project(self.root / 'broken.json')

    def test_error_summaries(self):
        from studio.session import error_summary

        build = ('  ctrl.c\nC:\\p x\\ctrl.c(12,5): error C2065: \'spede\': undeclared identifier '
                 '[C:\\w\\sil_component_0.vcxproj]\nFAIL Command \'[\'cmake\']\' returned non-zero exit status 1.\n')
        headline, lines = error_summary(build)
        self.assertEqual(headline, "C:\\p x\\ctrl.c(12,5): error C2065: 'spede': undeclared identifier")
        self.assertEqual(len(lines), 1)
        self.assertEqual(error_summary('ctrl.c:3:1: error: expected declaration\nFAIL x\n')[0],
                         'ctrl.c:3:1: error: expected declaration')
        arxml = 'FAIL 2 problems found during ARXML import\n  C:\\a.arxml:5: Missing port\n  C:\\b.arxml:9: Bad\n'
        headline, lines = error_summary(arxml)
        self.assertTrue(headline.startswith('2 problems in the ARXML, first: C:\\a.arxml:5: Missing port'))
        self.assertEqual(len(lines), 2)
        self.assertEqual(error_summary('FAIL Unknown field\n')[0], 'Unknown field')
        self.assertIn('Install Visual Studio 2022 Build Tools',
                      error_summary('-- Configuring\nNo CMAKE_C_COMPILER could be found.\nFAIL x\n')[0])
        self.assertIn('stopped unexpectedly: MemoryError', error_summary('Traceback (most recent):\nMemoryError\n')[0])
        self.assertEqual(error_summary('')[0], 'The command ended without output')

    def test_problems_of_a_scenario(self):
        from sil_scenarios import unknown_fields
        from studio.session import scenario_problems

        fields = {'set.Speed': None, 'out.Io.Level': None, 'status.Io': None}
        two = unknown_fields(['set.Io_Level', 'set.zzz'], fields)
        headline, rows = scenario_problems(f'> sil.py\nFAIL C:\\a b\\x.csv: {two}\n')
        self.assertEqual(headline, '2 columns of the scenario do not fit this project')
        self.assertEqual(rows, [('set.Io_Level', 'no such column in this project', 'out.Io.Level, status.Io'),
                                ('set.zzz', 'no such column in this project', '')])
        headline, rows = scenario_problems(f'FAIL C:\\x.csv: {unknown_fields(["set.zzz"], fields)}\n')
        self.assertEqual((headline, len(rows)), ('The column set.zzz does not fit this project', 1))
        headline, rows = scenario_problems('FAIL x.csv: Missing service response: out.a.b, status.a\n')
        self.assertEqual((headline, [row[0] for row in rows]),
                         ('2 service responses are missing in the scenario', ['out.a.b', 'status.a']))
        headline, rows = scenario_problems(
            'FAIL d.json: 40 problems found in the log scenario\n'
            '  Input A.B: the composition has no external input A_B; similar inputs: A_C, A_D\n'
            '  Cannot read DBC v.dbc: the file does not exist\n'
            '  Service S has no response; add it\n' + '  Input A.C: needs a CAN signal or a constant\n' * 37)
        # Every one of them, however many there are.
        self.assertEqual((headline, len(rows)), ('40 problems in the log scenario', 40))
        self.assertEqual(rows[:3], [('A.B', 'the composition has no external input A_B', 'A_C, A_D'),
                                    ('', 'Cannot read DBC v.dbc: the file does not exist', ''),
                                    ('S', 'has no response; add it', '')])
        headline, rows = scenario_problems('FAIL C:\\t.json: 2 problems in the test case\n'
                                           '  step 1 (0 ms), set A: 300 is outside the range 0 to 255\n'
                                           '  step 2: time_ms 5 is not a multiple of the base tick of 10 ms\n')
        self.assertEqual((headline, rows), ('2 problems in the test case', [
            ('step 1 (0 ms), set A', '300 is outside the range 0 to 255', ''),
            ('step 2', 'time_ms 5 is not a multiple of the base tick of 10 ms', '')]))
        for other in ('FAIL x.csv: Empty scenario\n', 'ctrl.c(3): error C2065: x\nFAIL Command returned\n', ''):
            self.assertIsNone(scenario_problems(other))

    def test_groups_of_assumptions(self):
        from sil_scenarios import group_assumptions, inputs_without_data

        lines = ['input A held at 0', 'unconnected input B', 'operation C answers status=0',
                 'operation D is not connected although x provides its interface; a connector may be missing',
                 'unconnected operation E has no provider and no given response, answered with status=0',
                 'input F is the constant 5, raw 5', 'input G is the constant 900, raw 255, limited to the range of uint8',
                 'input H is held at 0 until its first sample at 35 ms', 'message M: 3 frames skipped (wrong length)',
                 'inter-runnable variable c.V is never written, held at 0', 'logged output O is not judged',
                 'warm-up: ticks before 20 ms are not judged', 'something new']
        groups = {group: found for group, _, found in group_assumptions(lines)}
        self.assertEqual(list(groups), ['connector', 'no data', 'altered', 'other', 'late', 'unconnected', 'stub',
                                        'constant', 'not judged'])
        self.assertEqual(groups['no data'], [lines[0], lines[9]])
        self.assertEqual(inputs_without_data(lines), 2)
        # An unconnected input that the scenario sets has data; one that it does not set is one input, as is a record.
        self.assertEqual(inputs_without_data(['unconnected input B']), 0)
        self.assertEqual(inputs_without_data(['unconnected input B', 'input B held at 0', 'input R.a held at 0',
                                              'input R.b[1] held at 0']), 2)
        self.assertEqual(groups['altered'], [lines[6], lines[8]])
        # A line of an unknown kind is shown, never lost.
        self.assertEqual(groups['other'], ['something new'])
        self.assertEqual(sum(map(len, groups.values())), len(lines))

    def test_changed_inputs(self):
        from studio.session import InputWatch

        source = self.root / 'ctrl.c'
        source.write_text('int a;\n')
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        watch = InputWatch(self.root / 'project.json', [{'path': 'ctrl.c', 'sha256': digest}])
        self.assertEqual(watch.changed(), [])
        source.write_text('int ab;\n')
        self.assertEqual(watch.changed(), [source])
        source.write_text('int a;\n')
        self.assertEqual(watch.changed(), [])
        source.unlink()
        self.assertEqual(watch.changed(), [source])

    def test_run_arguments(self):
        from studio.session import RunSettings, run_arguments

        settings = RunSettings('200', 'p.json', ['/DX=1'])
        arguments = [str(item) for item in run_arguments(self.root / 'project.json', 's.csv', 'r.silrun', settings,
                                                         baseline='base')]
        for item in ('--save-result', '--quiet', '--warmup-ms', '200', '--policy', '--cflag=/DX=1', '--baseline'):
            self.assertIn(item, arguments)
        self.assertNotIn('--save-baseline', arguments)
        # A log scenario has its own warm-up, and the command line rejects the option.
        log = self.root / 'drive.json'
        log.write_text('{"log": "d.blf"}', encoding='utf-8')
        arguments = run_arguments(self.root / 'project.json', log, 'r.silrun', settings)
        self.assertNotIn('--warmup-ms', arguments)
        self.assertIn('--policy', arguments)
        self.assertEqual(settings.warmup_ms, '200')

    def test_file_and_line_of_a_message(self):
        from studio.session import source_location

        folder = 'C:\\Program Files (x86)\\my dự án (2)\\'
        cases = [
            (f'{folder}ctrl.c(352,17): error C2065: \'x\': undeclared identifier [C:\\w\\a.vcxproj]',
             (f'{folder}ctrl.c', 352, 17, "error C2065: 'x': undeclared identifier")),
            (f'{folder}Rte_Type.h(12): fatal error C1083: cannot open',
             (f'{folder}Rte_Type.h', 12, None, 'fatal error C1083: cannot open')),
            ('  12>D:\\a b\\x.c(3): error C2143: missing', ('D:\\a b\\x.c', 3, None, 'error C2143: missing')),
            ('D:/work/ä/ctrl.c:8:5: error: expected', ('D:/work/ä/ctrl.c', 8, 5, 'error: expected')),
            ('/home/me/ctrl.c:8: fatal error: no file', ('/home/me/ctrl.c', 8, None, 'fatal error: no file')),
            (f'FAIL {folder}types.arxml:41: Unsupported category (/Types/T)',
             (f'{folder}types.arxml', 41, None, 'Unsupported category (/Types/T)')),
            ('  C:\\s\\ctrl.c:3: Unresolved include "Missing.h"',
             ('C:\\s\\ctrl.c', 3, None, 'Unresolved include "Missing.h"')),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                found = source_location([text])
                self.assertEqual((found.file, found.line, found.column, found.message), expected)
        first = source_location(['nothing here', cases[0][0], cases[1][0]])
        self.assertEqual(first.short, "ctrl.c line 352: error C2065: 'x': undeclared identifier")
        self.assertEqual(first.place, f'{folder}ctrl.c:352:17')
        for text in ('LINK : fatal error LNK1104: cannot open file', 'x.obj : error LNK2019: unresolved',
                     'FAIL Missing baseline C:\\b\\a.silbase', f'{folder}ctrl.c(5,1): warning C4100: unused',
                     'C:\\tool.exe(3): error X: no source', 'ctrl.c:3:1: warning: unused'):
            self.assertIsNone(source_location([text]), text)

    def test_a_path_with_letters_that_the_build_lost(self):
        from studio.session import find_file

        folder = self.root / 'th\u1eed nghi\u1ec7m \u00e4'
        folder.mkdir()
        source = folder / 'ctrl.c'
        source.write_text('', encoding='utf-8')
        # What MSBuild wrote for it with the code page 437.
        lost = str(source).replace('\u1eed', '?').replace('\u1ec7', '?').replace('\u00e4', '\ufffd')
        self.assertEqual(find_file(lost, self.root), source)
        self.assertEqual(find_file(str(source), self.root), source)
        self.assertEqual(find_file('th? nghi?m \ufffd/ctrl.c', self.root), source)
        self.assertIsNone(find_file('th? nghi?m \ufffd/other.c', self.root))
        # Two names that fit: none is guessed.
        (self.root / 'th\u1ee5 nghi\u1ec7m \u00e4').mkdir()
        self.assertIsNone(find_file(lost, self.root))

    def test_only_files_that_cannot_run_are_opened(self):
        from studio.session import viewable

        for name in ('a.c', 'a.H', 'a.arxml', 'a.json', 'a.csv'):
            self.assertEqual(viewable(self.root / name), self.root / name)
        for name in ('a.exe', 'a.bat', 'a.cmd', 'a.py', 'a.ps1', 'a.lnk', 'a.c.exe', 'a'):
            self.assertEqual(viewable(self.root / name), self.root, name)

    def test_folders_with_a_baseline(self):
        from studio.session import baseline_file, default_baseline_folder, find_baselines, writable_folder

        project = self.root / 'project.json'
        base = default_baseline_folder(project)
        self.assertEqual(base, self.root / 'baselines')
        self.assertEqual(find_baselines(project, 'drive.csv'), [])

        def store(folder, name='drive'):
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f'{name}.silbase').write_bytes(b'')

        store(base)
        self.assertEqual(find_baselines(project, self.root / 'drive.csv'), [base])
        for folder in (base / 'b', base / 'a', base / 'a' / 'deep', self.root / 'used'):
            store(folder)
        store(base / 'other', 'other')
        used = [str(self.root / 'used'), str(base), str(self.root / 'gone')]
        self.assertEqual(find_baselines(project, 'drive.json', used),
                         [base, base / 'a', base / 'b', self.root / 'used'])
        self.assertEqual(find_baselines(project, 'other.csv', used), [base / 'other'])
        baseline_file(base, 'drive.csv').unlink()
        self.assertNotIn(base, find_baselines(project, 'drive.csv', used))

        self.assertTrue(writable_folder(self.root / 'new' / 'folder'))
        self.assertEqual(list((self.root / 'new' / 'folder').iterdir()), [])
        (self.root / 'a file').write_text('', encoding='utf-8')
        self.assertFalse(writable_folder(self.root / 'a file'))

    def test_a_new_project_gets_a_folder_of_its_own(self):
        from studio.session import propose_project

        documents = self.root / 'taken'
        base = documents / 'ASW SIL'
        # Another window has made the folder and not yet written into it.
        (base / 'System').mkdir(parents=True)
        self.assertEqual(propose_project(documents, '/Top/System'), base / 'System 2' / 'project.json')

    def test_place_of_a_new_project(self):
        from studio.session import inside, propose_project

        documents = self.root / 'T\u00e0i li\u1ec7u'
        base = documents / 'ASW SIL'
        self.assertEqual(propose_project(documents, '/Top/System'), base / 'System' / 'project.json')
        self.assertFalse(documents.exists())
        for folder in ('System', 'System 2'):
            (base / folder).mkdir(parents=True)
            (base / folder / 'project.json').write_text('{}', encoding='utf-8')
        (base / 'System 3').write_text('a file, not a folder', encoding='utf-8')
        self.assertEqual(propose_project(documents, '/Top/System'), base / 'System 4' / 'project.json')
        root = self.root / 'codegen'
        self.assertTrue(inside(root, root) and inside(root / 'a' / 'b.json', root))
        self.assertTrue(inside(root / 'x' / '..' / 'b.json', root))
        self.assertFalse(inside(self.root / 'codegen 2' / 'b.json', root) or inside(self.root, root))

    def test_what_a_log_scenario_leaves_for_the_next_one(self):
        from studio.session import log_inputs, newest_log_inputs, propose_scenario_name, valid_log_inputs

        folder = self.root / 'sc\u00e9narios'
        folder.mkdir()
        path = folder / 'drive.json'
        # Relative paths mean the folder of the scenario file, as for the command line.
        path.write_text(json.dumps({'log': 'd.blf', 'dbc': ['../dbc/a.dbc', {'file': 'b.dbc', 'channel': 2}],
                                    'signals': 'signals.csv', 'warmup_ms': 0, 'start_ms': 5}), encoding='utf-8')
        found = log_inputs(path)
        self.assertEqual(found, {'dbc': [[str(self.root / 'dbc' / 'a.dbc'), ''], [str(folder / 'b.dbc'), '2']],
                                 'signals': str(folder / 'signals.csv'), 'warmup': '0'})
        self.assertTrue(valid_log_inputs(found))
        self.assertFalse(valid_log_inputs({**found, 'dbc': []}) or valid_log_inputs(None))
        for number, text in enumerate(('{', '[1]', '{"log": "a.blf"}', '{"log": "a.blf", "dbc": 3, "signals": "s"}',
                                       '{"blf": "a.blf"}')):
            other = folder / f'other {number}.json'
            other.write_text(text, encoding='utf-8')
            self.assertIsNone(log_inputs(other), text)
        later = [folder / 'other 0.json', folder / 'table.csv', folder / 'gone.json', path]
        self.assertEqual(newest_log_inputs(later), found)
        self.assertIsNone(newest_log_inputs(later[:3]))

        self.assertEqual(propose_scenario_name(folder, 'night'), 'night')
        (folder / 'drive 2.json').write_text('{}', encoding='utf-8')
        self.assertEqual(propose_scenario_name(folder, 'drive'), 'drive 3')

    def test_shortened_names_can_be_told_apart(self):
        from studio.names import shorten

        sensors = [f'R_DoorLeftFront_WindowPosition_Sensor{index:02}_DE_FilteredRawValue' for index in range(38)]
        ports = ['P_Sensor_DE_SensorValue', 'P_Sensor_DE_SensorValid', 'P_SensorDrive_DE_Torque',
                 'P_SensorThermal_DE_Temperature', 'P_SensorThermal_DE_FanDemand', 'P_SensorBattery_DE_Voltage',
                 'SensorAdapter_P_SensorVehicle_DE_Speed', 'SensorAdapter_P_SensorVehicle_DE_Acceleration']
        for names in (sensors, ports, ['a_1_b', 'a_2_b'], ['Speed', 'Speed_Raw', 'Speed']):
            for width in (16, 24, 40, 100):
                with self.subTest(first=names[0], width=width):
                    shown = shorten(names, width)
                    self.assertEqual(len(shown), len(names))
                    self.assertTrue(all(len(text) <= max(width, 1) for text in shown), shown)
                    self.assertEqual(len(set(shown)), len(set(names)), shown)
        # A name that fits is shown as it is; the word in which a name differs stays.
        self.assertEqual(shorten(['Torque', 'Mode'], 10), ['Torque', 'Mode'])
        self.assertIn('Sensor07', shorten(sensors, 24)[7])
        self.assertTrue(shorten(ports, 24)[3].endswith('Temperature'), shorten(ports, 24)[3])
        # Widths can be in another unit, and too little room is no error.
        self.assertTrue(all(len(text) * 7 <= 120 for text in shorten(ports, 120, lambda text: 7 * len(text))))
        self.assertEqual(len(shorten(ports, 0)), len(ports))
        self.assertEqual(shorten([], 10), [])

    def test_phase_of_a_run(self):
        from studio.session import elapsed_text, run_phase

        # The lines that a real quiet run prints with CMake and MSVC, in their order.
        configure = '-- Selecting Windows SDK version 10.0.26100.0\n-- Configuring done (0.0s)\n'
        miss = configure + 'Build cache miss cc7252b89eab\nMSBuild version 17.14.40\n  ctrl.c\n'
        built = miss + '  sil_demo.vcxproj -> C:\\work\\build\\bin\\sil_demo.exe\n'
        self.assertEqual(run_phase(''), 'generate')
        self.assertEqual(run_phase(configure), 'build')
        self.assertEqual(run_phase(miss), 'build')
        self.assertEqual(run_phase(miss + '  sil_component_0.vcxproj -> x.lib\n'), 'build')
        self.assertEqual(run_phase(built), 'replay')
        self.assertEqual(run_phase(configure + 'Build cache hit cc7252b89eab\n'), 'replay')
        self.assertEqual(run_phase('Assumptions for good.csv\n  a\n'), 'replay')
        # Output that says nothing about the phase is not guessed from.
        self.assertIsNone(run_phase('UserWarning: something\n'))
        self.assertEqual([elapsed_text(seconds) for seconds in (0.4, 9, 75.9, 600)], ['0:00', '0:09', '1:15', '10:00'])

    def test_recent_projects_are_ten_without_a_second_entry(self):
        from studio.session import add_recent, project_title

        paths = []
        for index in range(12):
            paths = add_recent(paths, self.root / f'{index}.json')
        self.assertEqual(paths, [str(self.root / f'{index}.json') for index in range(11, 1, -1)])
        again = add_recent(paths, self.root / '5.json')
        self.assertEqual((again[0], len(again), again.count(str(self.root / '5.json'))),
                         (str(self.root / '5.json'), 10, 1))
        self.assertEqual(project_title(self.root / 'door' / 'project.json'), 'door')
        self.assertEqual(project_title(self.root / 'door' / 'bench.json'), 'bench.json')

    def test_what_a_dropped_path_is(self):
        from studio.session import drop_kind

        files = {'p.json': '{"components": {}}', 'log.json': '{"log": "a.blf"}', 'other.json': '{"a": 1}',
                 'list.json': '[1]', 's.csv': 'time_ms,set.A,expect.B\n0,1,2\n', 'export.csv': 'time_ms,A\n0,1\n',
                 'a.blf': '', 'a.txt': '', 'broken.json': '{'}
        for name, text in files.items():
            (self.root / name).write_text(text, encoding='utf-8')
        (self.root / 'folder.json').mkdir()
        kinds = {name: drop_kind(self.root / name) for name in files if name != 'broken.json'}
        self.assertEqual(kinds, {'p.json': 'project', 'log.json': 'scenario', 'other.json': None, 'list.json': None,
                                 's.csv': 'scenario', 'export.csv': None, 'a.blf': 'log', 'a.txt': None})
        self.assertEqual(drop_kind(self.root / 'folder.json'), 'folder')
        # A file that cannot be read is an error, not a file of no kind.
        for name in ('broken.json', 'missing.csv', 'missing.blf'):
            with self.assertRaisesRegex(ValueError, 'Cannot read'):
                drop_kind(self.root / name)


if __name__ == '__main__':
    unittest.main()
