"""Shorten the names of one list so that they can still be told apart. No Qt.

Names of a component often share their start and their end and differ somewhere in the middle, so cutting the middle
away would make them look the same. What is kept here is the word in which a name first differs from its closest
neighbor, then as much of its end and of its start as there is room for.
"""
from collections import defaultdict


ELLIPSIS = '\u2026'


def shared_start(first, second):
    """The number of characters that two names have in common at their start."""
    return next((index for index, (a, b) in enumerate(zip(first, second)) if a != b), min(len(first), len(second)))


def word(name, position):
    """(start, end) of the part between underscores that holds a position."""
    position = min(position, len(name) - 1)
    end = name.find('_', position + 1)
    return name.rfind('_', 0, position) + 1, len(name) if end < 0 else end


def joined(name, ranges):
    """The given ranges of a name, with an ellipsis for everything between them."""
    kept = []
    for start, end in sorted(part for part in ranges if part[1] > part[0]):
        # A gap of one character would be no shorter as an ellipsis.
        if kept and start <= kept[-1][1] + 1:
            kept[-1][1] = max(kept[-1][1], end)
        else:
            kept.append([start, end])
    if kept[0][0] <= 1:
        kept[0][0] = 0
    if kept[-1][1] >= len(name) - 1:
        kept[-1][1] = len(name)
    text = ELLIPSIS.join(name[start:end] for start, end in kept)
    return (ELLIPSIS if kept[0][0] else '') + text + (ELLIPSIS if kept[-1][1] < len(name) else '')


def kept(name, position, count, other=None):
    """About count characters of a name: the word at position first, then its end and its start. other is a second
    position that has to stay visible."""
    start, end = word(name, position)
    if count <= end - start:
        first = max(start, min(position - count // 2, end - count))
        return joined(name, [(first, first + count)])
    ranges = [(start, end)]
    rest = count - (end - start)
    if other is not None and not start <= other < end:
        low, high = word(name, other)
        high = min(high, low + max(rest, 1)) if other - low < max(rest, 1) else other + 1
        low = max(low, high - max(rest, 1))
        ranges.append((low, high))
        rest = max(rest - (high - low), 0)
    tail = (3 * rest + 4) // 5
    return joined(name, [*ranges, (len(name) - tail, len(name)), (0, rest - tail)])


def cut(name, position, width, measure, other=None):
    """The longest form of kept() that is not wider than width."""
    if measure(name) <= width:
        return name
    low, high, best = 1, len(name) - 1, ELLIPSIS
    while low <= high:
        count = (low + high) // 2
        text = kept(name, position, count, other)
        if measure(text) <= width:
            best, low = text, count + 1
        else:
            high = count - 1
    return best


def shorten(names, width, measure=len):
    """The names as they are shown in one list, in the order given. measure returns the width of a text. Names that
    differ stay different as long as the width allows it."""
    if all(measure(name) <= width for name in names):
        return list(names)
    order = sorted(set(names))
    # Where a name differs from the one that starts most like it, which is a neighbor in the sorted list.
    parting = {name: max((shared_start(name, other) for other in order[max(index - 1, 0):index]
                          + order[index + 1:index + 2]), default=0) for index, name in enumerate(order)}
    shown = {name: cut(name, parting[name], width, measure) for name in order}
    alike = defaultdict(list)
    for name, text in shown.items():
        alike[text].append(name)
    for group in alike.values():
        if len(group) > 1:
            # They still look the same: each also shows where the first two of them part.
            other = min(shared_start(first, second) for first, second in zip(group, group[1:]))
            for name in group:
                shown[name] = cut(name, parting[name], width, measure, other)
    return [shown[name] for name in names]
