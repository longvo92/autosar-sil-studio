"""Where a difference begins: from a signal that differs back through the components that feed it, and on to those that
take it over. Works on a result alone and does not import Qt.

It says only what the comparison shows. A component is called the start if everything that other components gave it was
compared in every tick up to its first difference and matched. If something was not compared, it is only the first one
in which a difference is seen, and what was not compared is named. The inputs that the scenario sets and the answers of
stubs are given: they are the test itself, and the assumptions list what nobody has set.
"""
from dataclasses import dataclass, field

from studio.model import BEFORE, IRVS, MISMATCH, read_order


# STARTS and SEEN as above, LOOP for components that feed each other and differ from the same tick on, PASSED for one that
# got a value that differs already, CLEAN for one whose values match, OPEN for one whose values were not compared.
STARTS, SEEN, LOOP, PASSED, CLEAN, OPEN, GIVEN = 'starts', 'seen', 'loop', 'passed', 'clean', 'open', 'given'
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
        # stages in the order of the way; causes and unjudged are by component.
        self.stages, self.causes, self.unjudged = [], {}, {}
        self._given = {}
        # What a server returns belongs to the server, although a call stands under its client.
        self._servers = {}
        for service in run.composition['services']:
            for client in service['clients'] if service['server'] else ():
                self._servers[client['endpoint']] = service['server']
        # {component: {column that differs: its first tick}}
        self._wrong = {}
        for other in run.marked_columns(self.kind):
            owner = self._owner(other)
            if owner is not None:
                self._wrong.setdefault(owner, {})[other] = int(run.marked_ticks(other, self.kind)[0])
        if self._owner(column) in self._wrong:
            self._build()

    def _owner(self, column):
        """The component that gives a column its value."""
        if column.kind == 'call' and column.name.partition('.')[0] in ('out', 'status'):
            return self._servers.get(column.signal, column.writer)
        return column.writer

    def _first(self, instance):
        return min(self._wrong[instance].values())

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

    def _reached(self, source, column, instance):
        """Whether a wrong value was there before this component gave a wrong one itself."""
        first, tick = self._first(instance), self._wrong.get(source, {}).get(column)
        if tick is None or tick > first:
            return False
        order = [name for name, _, _ in self.run.runnables(tick)]
        return tick < first or read_order(order, self.run.served(tick), source, instance) != BEFORE

    def _build(self):
        run = self.run
        # Components that differ, and for each of them those that gave it a wrong value in time to be the reason.
        causes = self.causes = {instance: list(dict.fromkeys(
            source for source, column in self._inputs(instance) if self._reached(source, column, instance)))
            for instance in self._wrong}
        results = {instance: [other for other, sources in causes.items() if instance in sources] for instance in causes}
        start = self._owner(self.target)
        depth = {start: 0}
        for links, step in ((causes, 1), (results, -1)):
            waiting = [start]
            while waiting:
                instance = waiting.pop(0)
                for other in links[instance]:
                    if other not in depth:
                        depth[other] = depth[instance] + step
                        waiting.append(other)
        path = set(depth)
        states = {instance: self._state(instance) if not causes[instance] else PASSED for instance in path}
        # Components that are the reason of each other, and of which nothing else is.
        states.update({instance: LOOP for instance in path if causes[instance] and all(
            instance in self._before(other) for other in self._before(instance))})
        self.states = states
        origins = [instance for instance, state in states.items() if state in (STARTS, SEEN, LOOP)]
        self.origins = sorted(origins, key=lambda instance: (self._first(instance), -depth[instance]))
        # What the first ones were given, as the background against which they differ.
        given, near = [], {}
        for instance in self.origins:
            for source, columns in run.feeders(instance).items():
                if source is None:
                    given += [column for column in columns if column not in given]
            for source, column in self._inputs(instance):
                if source not in path:
                    near.setdefault(source, [])
                    if column not in near[source]:
                        near[source].append(column)
        if given:
            self._add(None, GIVEN, None, given)
        for source, columns in near.items():
            tick = max(map(self._first, self.origins))
            compared = all(run.compared_until(column, self.kind, tick) for column in columns)
            self._add(source, CLEAN if compared else OPEN, None, columns)
        for instance in sorted(path, key=lambda name: (-depth[name], self._first(name), name)):
            wrong = self._wrong[instance]
            columns = sorted(wrong, key=lambda column: (column is not self.target, wrong[column], column.index))
            self._add(instance, states[instance], self._first(instance), columns)

    def _before(self, instance):
        """All components that can be a reason for what this one gave, through others too."""
        found, waiting = set(), [instance]
        while waiting:
            new = [other for other in self.causes[waiting.pop()] if other not in found]
            found.update(new)
            waiting += new
        return found

    def _add(self, instance, state, tick, columns):
        self.stages.append(Stage(instance, state, tick, columns[:SHOWN_COLUMNS], len(columns[SHOWN_COLUMNS:])))

    def _state(self, instance):
        """Of a component that differs although nothing that it was given did so before."""
        tick = self._first(instance)
        silent = [column for _, column in self._inputs(instance)
                  if not self.run.compared_until(column, self.kind, tick)]
        self.unjudged[instance] = silent
        return SEEN if silent else STARTS

    def stage_of(self, instance):
        return next((stage for stage in self.stages if stage.instance == instance), None)

    def sentence(self):
        if not self.stages:
            return f'{self.target.label} is written by no component of this composition.'
        first = self.origins[0]
        time, state = self.run.time_ms(self._first(first)), self.states[first]
        if state == LOOP:
            names = ', '.join(sorted(self._before(first)))
            return f'The first difference is at {time} ms. {names} feed each other, so the values do not tell which one ' \
                'is the reason.'
        if state == SEEN:
            silent = self.unjudged[first]
            names = ', '.join(column.label for column in silent[:NAMED])
            more = len(silent) - NAMED
            return f'{first} is the first component in which a difference is seen, at {time} ms. What it was given was ' \
                f'not compared in every tick up to there: {names}{f" and {more} more" if more > 0 else ""}.'
        warmup = f', the warm-up of {self.run.metadata["warmup_ms"]} ms left out' if self.run.metadata['warmup_ms'] else ''
        given = f'What other components gave it matches up to there{warmup}' if self._inputs(first) else \
            'It reads nothing from other components'
        others = len([name for name in self.origins if name != first])
        also = f' {others} other component{"s" if others > 1 else ""} on this path differ{"" if others > 1 else "s"} ' \
            'without a reason in the inputs.' if others else ''
        return f'The difference starts in {first} at {time} ms. {given}.{also}'
