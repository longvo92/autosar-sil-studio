"""Where a difference begins, on hand-made results: what is compared, what is not, loops, servers and the order."""
from pathlib import Path
import random
import tempfile
import unittest

from tests.test_studio_model import HAVE_NUMPY, column, rows_of, signal


TICKS = 10


def result(folder, components, signals, wrong=(), compared=None, order=None, against='expected', services=(),
           calls=(), warmup=0):
    """signals are (name, writer, readers); wrong is {name: first wrong tick}; compared the names that are compared,
    all by default; order the components in the order in which they run in every tick."""
    from sil_result import pack, write_result
    from studio.model import Run

    wrong = dict(wrong)
    columns = [column('signal', name, 'uint16', 'output' if writer else 'input') for name, writer, _ in signals]
    columns += [column('call', name, 'uint16') for name in calls]
    names = [item['name'] for item in columns]
    values = [[5 + (name in wrong and tick >= wrong[name]) for tick in range(TICKS)] for name in names]
    entries, marks, sides = {'rows': rows_of(columns, values)}, [], []
    for index, item in enumerate(columns):
        name = item['name']
        if item['role'] == 'input' or compared is not None and name not in compared:
            continue
        ticks = [tick for tick in range(wrong.get(name, TICKS), TICKS)]
        entries[f'side/{index}'] = pack([5] * TICKS, 'uint16')
        entries[f'mark/{index}'] = pack(ticks, 'uint32')
        if against == 'expected':
            sides.append({'column': index, 'field': f'expect.{name}', 'tolerance': 0, 'data': f'side/{index}'})
            if ticks:
                marks.append({'column': index, 'field': f'expect.{name}', 'count': len(ticks), 'first_tick': ticks[0],
                              'data': f'mark/{index}'})
        else:
            sides.append({'column': index, 'type': 'uint16', 'scaling': None, 'values': f'side/{index}',
                          'changes': f'mark/{index}', 'count': len(ticks)})
    expected = against == 'expected'
    if expected:
        for item in sides:
            if not any(mark['column'] == item['column'] for mark in marks):
                entries.pop(f'mark/{item["column"]}')
    metadata = {
        'verdict': 'FAIL' if expected else 'NOT CHECKED', 'expected_verdict': 'FAIL' if expected else 'NOT CHECKED',
        'compared_verdict': None if expected else 'CHANGED', 'messages': [], 'assumptions': [], 'tick_ms': 10,
        'ticks': TICKS, 'warmup_ms': warmup, 'created': '2026-01-01T00:00:00+00:00',
        'scenario': {'name': 'a.csv', 'path': 'a.csv'}, 'columns': columns, 'inputs': [], 'hashes': {},
        'composition': {
            'components': list(components), 'irvs': [], 'services': list(services),
            'signals': [signal(name, 'uint16', writer, readers) for name, writer, readers in signals],
            'schedule': [{'instance': name, 'name': 'Run', 'period': 10, 'offset': 0}
                         for name in order or components]},
        'expected': sides if expected else [], 'mismatches': marks,
        'baseline': None if expected else {'name': 'a.silbase', 'verdict': 'CHANGED', 'result': {}, 'columns': sides},
        'logged': [], 'held': []}
    path = Path(folder) / 'run.silrun'
    write_result(path, metadata, entries)
    return Run.load(path)


CHAIN = (('In', None, ['a']), ('A', 'a', ['b']), ('B', 'b', ['c']), ('C', 'c', []))


@unittest.skipUnless(HAVE_NUMPY, 'Optional numpy is unavailable')
class TestTrace(unittest.TestCase):
    def trace(self, target, *args, **options):
        from studio.trace import Trace

        with tempfile.TemporaryDirectory() as folder:
            run = result(folder, *args, **options)
        return Trace(run, run.by_key[f'signal:{target}'])

    def states(self, trace):
        return [(stage.instance, stage.state) for stage in trace.stages]

    def test_the_start_is_the_first_component_with_good_inputs(self):
        for target in ('B', 'C'):
            trace = self.trace(target, 'abc', CHAIN, {'B': 3, 'C': 3})
            self.assertEqual(self.states(trace), [('a', 'clean'), ('b', 'starts'), ('c', 'passed')], target)
            self.assertIn('starts in b at 30 ms. What other components gave it matches', trace.sentence())
        self.assertEqual([column.name for column in trace.stage_of('a').columns], ['A'])
        trace = self.trace('C', 'abc', CHAIN, {'A': 1, 'B': 3, 'C': 3})
        self.assertEqual(self.states(trace), [(None, 'given'), ('a', 'starts'), ('b', 'passed'), ('c', 'passed')])
        self.assertIn('reads nothing from other components', trace.sentence())

    def test_a_later_wrong_input_is_not_the_reason(self):
        trace = self.trace('C', 'abc', CHAIN, {'B': 5, 'C': 3})
        self.assertEqual(self.states(trace), [('b', 'late'), ('c', 'starts')])

    def test_what_was_not_compared_is_never_called_good(self):
        trace = self.trace('C', 'abc', CHAIN, {'C': 3}, compared={'C'})
        self.assertEqual(self.states(trace), [('b', 'open'), ('c', 'seen')])
        self.assertNotIn('starts', trace.sentence())
        self.assertIn('not compared in every tick up to there: B', trace.sentence())
        trace = self.trace('C', 'abc', CHAIN, {'C': 3}, warmup=20)
        self.assertIn('matches up to there, the warm-up of 20 ms left out', trace.sentence())

    def test_the_order_of_a_tick_decides_whether_a_value_arrived(self):
        # c runs before b, so what b writes in tick 3 reaches c in tick 4.
        trace = self.trace('C', 'abc', CHAIN, {'B': 3, 'C': 3}, order='acb')
        self.assertEqual(self.states(trace), [('b', 'late'), ('c', 'starts')])
        trace = self.trace('C', 'abc', CHAIN, {'B': 3, 'C': 4}, order='acb')
        self.assertEqual((trace.stage_of('b').state, trace.stage_of('c').state), ('starts', 'passed'))

    def test_a_loop_ends_and_names_its_members(self):
        loop = (('In', None, ['c']), ('A', 'a', ['b']), ('B', 'b', ['a', 'd']), ('C', 'c', ['d']), ('D', 'd', []))
        # Every runnable runs twice, so that the order rules nothing out.
        trace = self.trace('D', 'abcd', loop, {'A': 2, 'B': 2, 'D': 4}, order='ababcd')
        self.assertEqual((trace.stage_of('a').state, trace.stage_of('b').state, trace.stage_of('d').state),
                         ('loop', 'loop', 'passed'))
        self.assertIn('a, b feed each other', trace.sentence())
        # Another start on the way hides no loop.
        trace = self.trace('D', 'abcd', loop, {'A': 2, 'B': 2, 'C': 1, 'D': 4}, order='ababcd')
        self.assertEqual((trace.stage_of('a').state, trace.stage_of('c').state), ('loop', 'starts'))
        # What nobody compared may be the reason of a loop.
        fed = (('A', 'a', ['b']), ('B', 'b', ['a']), ('C', 'c', ['a']))
        trace = self.trace('B', 'abc', fed, {'A': 2, 'B': 2}, order='cabab', compared={'A', 'B'})
        self.assertEqual(trace.stage_of('c').state, 'open')
        self.assertIn('not compared: C', trace.sentence())
        # A loop with a reason from outside is not the start.
        loop = (('A', 'a', ['b']), ('B', 'b', ['a']), ('C', 'c', ['a']))
        trace = self.trace('B', 'abc', loop, {'A': 2, 'B': 2, 'C': 1}, order='cabab')
        self.assertEqual(self.states(trace)[0], ('c', 'starts'))
        self.assertEqual({trace.stage_of('a').state, trace.stage_of('b').state}, {'passed'})

    def test_each_output_has_its_own_reason(self):
        signals = (('Z', 'a', ['b']), ('X', 'b', []), ('Y', 'b', []))
        # X is a fault of b; Y differs only after a wrong input, but b was wrong before as well.
        trace = self.trace('Y', 'ab', signals, {'X': 1, 'Z': 5, 'Y': 6})
        self.assertEqual(self.states(trace), [('a', 'starts'), ('b', 'starts')])
        self.assertIn('begin in 2 components on this way: b at 10 ms, a at 50 ms', trace.sentence())
        trace = self.trace('X', 'ab', signals, {'X': 1, 'Z': 5, 'Y': 6})
        self.assertEqual(self.states(trace), [('a', 'late'), ('b', 'starts')])
        # A later fault of the same component is no reason.
        trace = self.trace('Y', 'ab', signals, {'X': 8, 'Z': 5, 'Y': 6})
        self.assertEqual(self.states(trace), [('a', 'starts'), ('b', 'passed')])

    def test_no_component_that_differs_is_called_matching(self):
        signals = (('S', 's', ['a', 'b']), ('A', 'a', ['b']), ('B', 'b', []))
        generator = random.Random(4)
        for _ in range(60):
            wrong = {name: generator.randrange(TICKS) for name in 'SAB' if generator.random() < 0.7}
            compared = {name for name in 'SAB' if name in wrong or generator.random() < 0.6}
            order = ''.join(generator.sample('sab', 3))
            for target in wrong:
                trace = self.trace(target, 'sab', signals, wrong, compared=compared, order=order)
                self.assertTrue(trace.origins)
                for stage in trace.stages:
                    if stage.state == 'clean':
                        self.assertFalse([c.name for c in stage.columns if c.name in wrong or c.name not in compared])
                    if stage.state == 'starts':
                        given = {'s': '', 'a': 'S', 'b': 'SA'}[stage.instance]
                        self.assertTrue(all(name in compared for name in given), (wrong, compared, order))
                        self.assertFalse([name for name in given if wrong.get(name, TICKS) < stage.tick])

    def test_against_a_baseline(self):
        trace = self.trace('C', 'abc', CHAIN, {'B': 3, 'C': 3}, against='baseline')
        self.assertEqual(self.states(trace), [('a', 'clean'), ('b', 'starts'), ('c', 'passed')])
        trace = self.trace('C', 'abc', CHAIN, {'C': 3}, against='baseline', compared={'C'})
        self.assertEqual(trace.stage_of('c').state, 'seen')

    def test_calls_carry_a_difference_to_and_from_a_server(self):
        signals = (('A', 'client', []), ('S', 'server', []))
        services = [{'name': 'get', 'server': 'server', 'clients': [{
            'instance': 'client', 'endpoint': 'client.R.Get',
            'arguments': [{'name': 'X', 'direction': 'in', 'type': 'uint16'},
                          {'name': 'Y', 'direction': 'out', 'type': 'uint16'}]}]}]
        calls = ('count.client.R.Get', 'status.client.R.Get', 'in.client.R.Get.X', 'out.client.R.Get.Y')
        options = {'services': services, 'calls': calls, 'against': 'baseline'}
        trace = self.trace('A', ('client', 'server'), signals, {'out.client.R.Get.Y': 2, 'A': 3}, **options)
        self.assertEqual((trace.stage_of('server').state, trace.stage_of('client').state), ('starts', 'passed'))
        trace = self.trace('S', ('client', 'server'), signals, {'in.client.R.Get.X': 2, 'S': 3}, **options)
        self.assertEqual((trace.stage_of('client').state, trace.stage_of('server').state), ('starts', 'passed'))
        # Without a baseline nobody compares what a call carries.
        options.update(against='expected', compared={'S'})
        trace = self.trace('S', ('client', 'server'), signals, {'S': 3}, **options)
        self.assertEqual(trace.stage_of('server').state, 'seen')


if __name__ == '__main__':
    unittest.main()
