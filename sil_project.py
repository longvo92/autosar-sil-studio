"""Create the project file of the Embedded Coder output below one root folder, with a proposed schedule."""
import json
import os
from pathlib import Path
import sys

from sil_arxml import (COMPOSITION, ITEM_ERRORS, ArxmlError, ArxmlErrors, Importer, Index, Problems, Skip, add_file,
                       import_arxml, read_xml)
from sil_composition import generate_composition
from sil_contract import check
from sil_folders import SKIPPED, SUFFIX, component_types
from sil_types import AUTOMATIC


ELEMENT = 'EOC-EXECUTABLE-ENTITY-REF'


def find_compositions(root):
    """Return the compositions of the ARXML exports below the root as {path: {folder: node}}.

    Codegen, stub, shared and report folders hold copies or other files and are not searched.
    """
    def stop(error):
        raise error

    found = {}
    for parent, children, names in os.walk(root, onerror=stop):
        children[:] = sorted(name for name in children
                             if name.lower() not in SKIPPED and not name.endswith(SUFFIX))
        for name in sorted(names):
            if name.lower().endswith('.arxml'):
                for path, node in component_types(read_xml(Path(parent) / name), (COMPOSITION,)):
                    found.setdefault(path, {})[Path(parent)] = node
    return found


def choose_composition(compositions, root, requested):
    """Return the composition path and the folder of its export."""
    check(compositions, f'No composition ARXML export below {root}')
    if requested is None:
        nested = set()
        for folders in compositions.values():
            for node in folders.values():
                for prototype in node.items('COMPONENTS'):
                    ref = prototype.one('TYPE-TREF', required=False)
                    if ref:
                        nested.add(ref.text())
        candidates = sorted(set(compositions) - nested)
        check(len(candidates) == 1, 'Name the composition with --composition; candidates: '
                                    f'{", ".join(candidates or sorted(compositions))}')
        requested, = candidates
    check(requested in compositions, f'No composition {requested} below {root}; found: '
                                     f'{", ".join(sorted(compositions))}')
    folders = sorted(compositions[requested])
    check(len(folders) == 1, f'Several folders contain composition {requested}: '
                             f'{", ".join(folder.relative_to(root).as_posix() for folder in folders)}')
    return requested, folders[0]


def list_compositions(root):
    """The composition paths below the root, those that no other one contains first."""
    check(root.is_dir(), f'Invalid root folder {root}')
    compositions = find_compositions(root)
    check(compositions, f'No composition ARXML export below {root}')
    nested = set()
    for folders in compositions.values():
        for node in folders.values():
            for prototype in node.items('COMPONENTS'):
                ref = prototype.one('TYPE-TREF', required=False)
                if ref:
                    nested.add(ref.text())
    return sorted(compositions, key=lambda path: (path in nested, path))


def read_events(path, cfg, base):
    """Return the files, their index and, per leaf instance in composition order, its events and runnables.

    A component with a problem has no events here; the import of the finished project reports the problem.
    """
    files = []
    problems = Problems(path, files)
    for name in cfg['arxml']:
        problems.attempt(add_file, base, name, files)
    index = Index(files, problems)
    importer = Importer(index, cfg, path, problems, base, set())
    problems.raise_found()
    problems.attempt(importer.instantiate, index.nodes[cfg['composition']], (), ())
    instances = {}
    for instance, (scope, component) in importer.leaves.items():
        try:
            scheduled = importer.behavior(component, scope)[0]
        except (Skip, *ITEM_ERRORS):
            continue
        chain = tuple(importer.prototypes[scope[:length]].path for length in range(1, len(scope) + 1))
        runnables = {runnable.path for behavior in component.items('INTERNAL-BEHAVIORS')
                     for runnable in behavior.items('RUNNABLES')}
        events = [(name, entry, node.one('START-ON-EVENT-REF').text()) for name, (entry, node) in scheduled.items()]
        instances[instance] = (chain, runnables, events)
    return files, index, instances


def constrained_instances(element, base_composition, index, instances):
    """Return the instances that one element of an execution order constraint names, and its runnable."""
    runnable = index.resolve(element.one('EXECUTABLE-REF'), ('RUNNABLE-ENTITY',)).path
    matching = [instance for instance, (_, runnables, _) in instances.items() if runnable in runnables]
    iref = element.one('COMPONENT-IREF', required=False)
    if iref:
        target = tuple(node.content.strip() for node in iref.children if node.tag.endswith('COMPONENT-REF'))

        def named(chain):
            if chain[-len(target):] != target:
                return False
            # The reference starts in the base composition of the constraint.
            return base_composition is None or chain[-len(target)].rpartition('/')[0] == base_composition

        matching = [instance for instance in matching if target and named(instances[instance][0])]
    return matching, runnable, iref is not None


def order_graph(index, instances, problems):
    """Return {(instance, runnable): successors} of all execution order constraints."""
    elements = {}

    def add(element, base_composition):
        if element.tag != ELEMENT:
            element.fail(f'Unsupported execution order element {element.tag}')
        matching, runnable, explicit = constrained_instances(element, base_composition, index, instances)
        # An element outside the composition still passes the order on from its predecessors.
        keys = [(instance, runnable) for instance in matching] or [('', element.path)]
        elements[element] = keys, explicit

    for root in index.roots:
        for constraint in root.descendants('EXECUTION-ORDER-CONSTRAINT'):
            base = constraint.one('BASE-COMPOSITION-REF', required=False)
            for element in constraint.items('ORDERED-ELEMENTS'):
                problems.attempt(add, element, base.text() if base else None)

    graph, sources = {}, {}

    def connect(element, keys, explicit):
        for container in ('SUCCESSOR-REFS', 'DIRECT-SUCCESSOR-REFS'):
            for ref in element.items(container):
                target = index.resolve(ref, (ELEMENT,))
                if target not in elements:
                    continue
                successors, target_explicit = elements[target]
                for key in keys:
                    for successor in successors:
                        # Without instance references both sides belong to one instance of the component.
                        if explicit or target_explicit or key[0] == successor[0]:
                            graph.setdefault(key, {})[successor] = None
                            sources.setdefault((key, successor), element)

    for element, (keys, explicit) in elements.items():
        problems.attempt(connect, element, keys, explicit)
    return graph, sources


def reachable(graph, sources, problems):
    """Return everything each node must precede; a cycle is a problem of the constraint that closes it."""
    reach = {}
    for start in graph:
        if start in reach:
            continue
        # A depth first search without recursion; active keeps the path from the start in order.
        stack, active = [(start, iter(graph[start]))], {start: None}
        while stack:
            node, successors = stack[-1]
            successor = next(successors, None)
            if successor is None:
                reach[node] = {later for item in graph.get(node, ()) for later in (item, *reach.get(item, ()))}
                stack.pop()
                del active[node]
            elif successor in active:
                path = list(active)
                names = ' -> '.join(f'{instance}.{runnable.rpartition("/")[2]}' if instance else runnable
                                    for instance, runnable in [*path[path.index(successor):], successor])
                problems.add(sources[node, successor].error(f'Execution order constraints form a cycle: {names}'))
            elif successor not in reach:
                active[successor] = None
                stack.append((successor, iter(graph.get(successor, ()))))
    return reach


def propose_schedule(instances, reach):
    """Return (instance, event, entry, reason): init events, constrained periodic events, then the others."""
    events = [(instance, name, entry, runnable)
              for instance, (_, _, scheduled) in instances.items() for name, entry, runnable in scheduled]
    initial = [(instance, name, entry, 'proposal: composition order')
               for instance, name, entry, _ in events if entry['event'] == 'init']
    periodic = [event for event in events if event[2]['event'] == 'periodic']
    keys = [(instance, runnable) for instance, _, _, runnable in periodic]
    # Positions of the periodic events that the constraints put after each one.
    after = [{other for other, key in enumerate(keys) if key in reach.get(keys[position], ())}
             for position in range(len(keys))]
    constrained = {position for position in range(len(keys)) if after[position]}.union(*after)

    def default(position):
        return periodic[position][2]['period_ms'], position

    order, pending = [], set(constrained)
    while pending:
        ready = [position for position in pending if not any(position in after[other] for other in pending)]
        # A cycle leaves nothing ready; it has been reported, and no file is written.
        position = min(ready or pending, key=default)
        order.append(position)
        pending.remove(position)

    def label(position):
        return f'{periodic[position][0]}.{periodic[position][1]}'

    schedule = list(initial)
    for index, position in enumerate(order):
        earlier = [other for other in order[:index] if position in after[other]]
        reason = (f'timing ARXML: after {label(earlier[-1])}' if earlier
                  else f'timing ARXML: before {label(min(after[position], key=order.index))}')
        schedule.append((*periodic[position][:3], reason))
    for position in sorted(set(range(len(periodic))) - constrained, key=default):
        schedule.append((*periodic[position][:3], 'proposal: shorter period first, then composition order'))
    return schedule


def open_operations(manifest):
    """Write out the response of unconnected operations without results; return the services answered with zeros."""
    automatic = []
    for name, service in manifest['services'].items():
        if 'server' in service:
            continue
        instance, member = service['clients'][0].split('.', 1)
        outputs = [argument[0] for argument in manifest['components'][instance]['cs'][member]['arguments']
                   if argument[1] != 'in']
        if service.get('unconnected') and not outputs:
            service['default'] = {'status': 0}
        else:
            automatic.append((name, outputs))
    return automatic


def relative_root(root, folder):
    try:
        return Path(os.path.relpath(root, folder)).as_posix()
    except ValueError:
        # Another drive has no relative path.
        return root.as_posix()


def report_lines(path, cfg, schedule, responses, automatic):
    lines = [f'Created {path}', f'Composition {cfg["composition"]} from {", ".join(cfg["arxml"])}',
             'Proposed schedule; check every line that says proposal before you rely on a result:']
    width = max((len(f'{instance}.{name}') for instance, name, _, _ in schedule), default=0)
    for order, (instance, name, entry, reason) in enumerate(schedule):
        period = f'{entry["period_ms"]} ms' if 'period_ms' in entry else 'init'
        lines.append(f'  {order:>3}  {period:<8} {f"{instance}.{name}":<{width}}  {reason}')
    if responses:
        lines.append('Answered with status 0, because the operation is unconnected and returns no data:')
        lines.extend(f'  {name}' for name in responses)
    if automatic:
        lines.append('Answered with status 0 and zero data, because nothing in the composition provides the operation; '
                     'set other values with "responses" here, or out. and status. columns:')
        lines.extend(f'  {name}' + (f' (OUT: {", ".join(outputs)})' if outputs else '') for name, outputs in automatic)
    return lines


def create_project(path, root, composition=None, include_dirs=(), report=None):
    """Write a new project file that imports without problems; never replace an existing file.

    report receives the proposed schedule with its reasons and the responses as JSON.
    """
    check(not path.exists(), f'File already exists: {path}')
    check(path.parent.is_dir(), f'Folder does not exist: {path.parent}')
    check(root.is_dir(), f'Invalid root folder {root}')
    composition, folder = choose_composition(find_compositions(root), root, composition)
    cfg = {'root': relative_root(root, path.parent), 'arxml': [folder.relative_to(root).as_posix()],
           'composition': composition, 'codegen': ['.'], 'schedule': []}
    files, index, instances = read_events(path, cfg, root)
    problems = Problems(path, files)
    schedule = propose_schedule(instances, reachable(*order_graph(index, instances, problems), problems))
    cfg['schedule'] = [{'instance': instance, 'event': name, 'order': order}
                       for order, (instance, name, _, _) in enumerate(schedule)]
    manifest = None
    try:
        manifest = import_arxml(cfg, path)
    except ArxmlErrors as exc:
        for error in exc.errors:
            problems.add(error)
    except ArxmlError as exc:
        problems.add(exc)
    problems.raise_found()

    automatic = open_operations(manifest)
    responses = {name: service['default'] for name, service in manifest['services'].items()
                 if service.get('default', AUTOMATIC) != AUTOMATIC}
    if responses:
        cfg['responses'] = responses
    # The same checks as before a build: the composition model and the includes of the generated code.
    generate_composition(manifest, path, include_dirs)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(cfg, stream, indent=2)
        stream.write('\n')
    if report is not None:
        entries = [{'order': order, 'instance': instance, 'event': name, 'period_ms': entry.get('period_ms'),
                    'reason': reason} for order, (instance, name, entry, reason) in enumerate(schedule)]
        report.write_text(json.dumps({'project': str(path), 'composition': composition, 'schedule': entries,
                                      'responses': list(responses), 'automatic': automatic}, indent=2) + '\n',
                          encoding='utf-8')
    text = '\n'.join(report_lines(path, cfg, schedule, responses, automatic))
    encoding = sys.stdout.encoding or 'utf-8'
    print(text.encode(encoding, 'backslashreplace').decode(encoding))
