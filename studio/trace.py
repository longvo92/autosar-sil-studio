"""Where a difference begins: from a signal that differs back through the components that feed it, and on to those that
take it over. Works on a result alone and does not import Qt.

It says only what the comparison shows, and follows single values: a wrong value has a reason in what its component was
given if a wrong value was there in time, and in an earlier wrong value of the same component. One without either is a
start if everything that other components gave was compared in every tick up to there and matched. If something was not
compared, it is only the first one that is seen, and what was not compared is named. The inputs that the scenario sets
and the answers of stubs are given: they are the test itself, and the assumptions list what nobody has set.
"""
from dataclasses import dataclass, field

from studio.model import BEFORE, IRVS, MISMATCH, read_order


# STARTS and SEEN as above, LOOP for components that feed each other and differ from the same tick on, PASSED for one that
# got a value that differs already, CLEAN for one whose values match, LATE for one whose values differ too late to be the
# reason, OPEN for one whose values were not compared.
STARTS, SEEN, LOOP, PASSED = 'starts', 'seen', 'loop', 'passed'
CLEAN, LATE, OPEN, GIVEN = 'clean', 'late', 'open', 'given'
SHOWN_COLUMNS = 4
NAMED = 3


@dataclass
class Stage:
    """One component, or the inputs of the scenario with the instance None."""

    instance: object
    state: str
    # The first tick in which something that it writes differs, or None.
    tick: object = None
    columns: list = field(default_factory=list)
    # So many other columns that belong here are not listed.
    more: int = 0


class Trace:
    def __init__(self, run, column, kind=None):
        """column is one that differs; kind says from what if it differs from both."""
        marks = run.marks(column)
        self.run, self.target, self.kind = run, column, kind or (marks[0] if marks else MISMATCH)
        # stages in the order of the way; the rest is by column.
        self.stages, self.causes, self.states, self.unjudged = [], {}, {}, {}
        self._given = {}
        # What a server returns belongs to the server, although a call stands under its client.
        self._servers = {}
        for service in run.composition['services']:
            for client in service['clients'] if service['server'] else ():
                self._servers[client['endpoint']] = service['server']
        # The first tick of every column that differs and has a component.
        self._wrong = {other: int(run.marked_ticks(other, self.kind)[0]) for other in run.marked_columns(self.kind)
                       if self._owner(other) is not None}
        if column in self._wrong:
            self._build()

    def _owner(self, column):
        """The component that gives a column its value."""
        if column.kind == 'call' and column.name.partition('.')[0] in ('out', 'status'):
            return self._servers.get(column.signal, column.writer)
        return column.writer

    def _inputs(self, instance):
        """[(component, column)] of what other components give to this one, calls included."""
        if instance not in self._given:
            self._given[instance] = self._find_inputs(instance)
        return self._given[instance]

    def _find_inputs(self, instance):
        run = self.run
        found = [(source, column) for source, columns in run.feeders(instance).items()
                 if source not in (None, IRVS) and source in run.composition['components'] for column in columns]
        for column in run.columns:
            if column.kind != 'call' or column.signal not in self._servers:
                continue
            what, server = column.name.partition('.')[0], self._servers[column.signal]
            if what == 'status' and column.writer == instance:
                found.append((server, column))
            elif what in ('in', 'count') and server == instance:
                found.append((column.writer, column))
        return [(source, column) for source, column in found if source != instance]

    def _reached(self, source, given, column):
        """Whether a wrong input was there before the component of a column gave that one."""
        first, tick = self._wrong[column], self._wrong.get(given)
        if tick is None or tick > first:
            return False
        order = [name for name, _, _ in self.run.runnables(tick)]
        return tick < first or read_order(order, self.run.served(tick), source, self._owner(column)) != BEFORE

    def _build(self):
        by_owner = {}
        for column in self._wrong:
            by_owner.setdefault(self._owner(column), []).append(column)
        # What a wrong value can come from: wrong inputs, and what the component itself gave wrong before.
        fed = {column: [given for source, given in self._inputs(self._owner(column))
                        if self._reached(source, given, column)] for column in self._wrong}
        for column, tick in self._wrong.items():
            earlier = [(self._wrong[other], other) for other in by_owner[self._owner(column)] if self._wrong[other] < tick]
            last = max((other_tick for other_tick, _ in earlier), default=None)
            self.causes[column] = list(dict.fromkeys(
                [*fed[column], *(other for other_tick, other in earlier if other_tick == last)]))
        taken = {}
        for column, sources in fed.items():
            for source in sources:
                taken.setdefault(source, []).append(column)
        way, depth = {self.target}, {self._owner(self.target): 0}
        for links, step in ((self.causes, 1), (taken, -1)):
            waiting = [self.target]
            while waiting:
                column = waiting.pop(0)
                for other in links.get(column, ()):
                    if other not in way:
                        way.add(other)
                        depth.setdefault(self._owner(other), depth[self._owner(column)] + step)
                        waiting.append(other)
        for column in way:
            if not self.causes[column]:
                self.states[column] = SEEN if self._silent(column) else STARTS
            elif all(column in self._before(other) for other in self._before(column)):
                # These are the reason of each other, and nothing else is.
                self._silent(column)
                self.states[column] = LOOP
            else:
                self.states[column] = PASSED
        found = [column for column in way if self.states[column] != PASSED]
        # The first wrong value of every component in which a difference begins, the earliest first.
        self.origins = []
        for column in sorted(found, key=lambda column: (self._wrong[column], -depth[self._owner(column)], column.index)):
            if self._owner(column) not in map(self._owner, self.origins):
                self.origins.append(column)
        self._add_background(found, depth)
        for instance in sorted(depth, key=lambda name: (-depth[name], min(map(self._wrong.get, by_owner[name])), name)):
            columns = sorted(by_owner[instance], key=lambda column: (
                column is not self.target, column not in way, self._wrong[column], column.index))
            origin = next((column for column in self.origins if self._owner(column) == instance), None)
            tick = self._wrong[origin] if origin else min(self._wrong[column] for column in columns if column in way)
            self._add(instance, self.states[origin] if origin else PASSED, tick, columns)

    def _add_background(self, found, depth):
        """What the first ones were given, against which they differ."""
        run, given, near = self.run, [], {}
        for origin in found:
            instance, tick = self._owner(origin), self._wrong[origin]
            given += [column for column in run.feeders(instance).get(None, ()) if column not in given]
            for source, column in self._inputs(instance):
                if source not in depth:
                    columns = near.setdefault(source, {})
                    columns[column] = max(tick, columns.get(column, 0))
        if given:
            self._add(None, GIVEN, None, given)
        for source, columns in near.items():
            late = [self._wrong[column] for column in columns if column in self._wrong]
            compared = all(run.compared_until(column, self.kind, tick) for column, tick in columns.items())
            self._add(source, OPEN if not compared else LATE if late else CLEAN, min(late, default=None), list(columns))

    def _before(self, column):
        """All values that can be a reason of this one, through others too."""
        found, waiting = set(), [column]
        while waiting:
            new = [other for other in self.causes[waiting.pop()] if other not in found]
            found.update(new)
            waiting += new
        return found

    def _add(self, instance, state, tick, columns):
        self.stages.append(Stage(instance, state, tick, columns[:SHOWN_COLUMNS], len(columns[SHOWN_COLUMNS:])))

    def _silent(self, column):
        """What the component of a wrong value was given and nobody compared up to there."""
        self.unjudged[column] = [given for _, given in self._inputs(self._owner(column))
                                 if not self.run.compared_until(given, self.kind, self._wrong[column])]
        return self.unjudged[column]

    def stage_of(self, instance):
        return next((stage for stage in self.stages if stage.instance == instance), None)

    def _names(self, columns):
        names, more = ', '.join(column.label for column in columns[:NAMED]), len(columns) - NAMED
        return names + (f' and {more} more' if more > 0 else '')

    def sentence(self):
        if not self.stages:
            return f'{self.target.label} is written by no component of this composition.'
        first = self.origins[0]
        instance, state, time = self._owner(first), self.states[first], self.run.time_ms(self._wrong[first])
        if state == LOOP:
            ring = self._before(first)
            members = sorted({self._owner(column) for column in ring})
            silent = list(dict.fromkeys(given for column in ring for given in self.unjudged.get(column, ())))
            also = f' They were also given what was not compared: {self._names(silent)}.' if silent else ''
            return f'The first difference is at {time} ms. {", ".join(members)} feed each other, so the values do not ' \
                f'tell which one is the reason.{also}'
        if len(self.origins) > 1:
            places = [f'{self._owner(column)} at {self.run.time_ms(self._wrong[column])} ms' + (
                ' (not all of its inputs were compared)' if self.unjudged.get(column) else '')
                for column in self.origins[:NAMED]]
            more = len(self.origins) - NAMED
            return f'Differences begin in {len(self.origins)} components on this way: {", ".join(places)}' \
                f'{f" and {more} more" if more > 0 else ""}. The values do not tell which one is the reason.'
        if state == SEEN:
            return f'{instance} is the first component in which a difference is seen, at {time} ms. What it was given ' \
                f'was not compared in every tick up to there: {self._names(self.unjudged[first])}.'
        warmup = self.run.metadata['warmup_ms']
        given = 'What other components gave it matches up to there' + (
            f', the warm-up of {warmup} ms left out' if warmup else '') if self._inputs(instance) else \
            'It reads nothing from other components'
        return f'The difference starts in {instance} at {time} ms. {given}.'
