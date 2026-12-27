"""Helpers for going through rows of data."""


def batches(rows, size):
    """Lists of `size` rows; the last one can be shorter."""
    if size < 1:
        raise ValueError("size must be at least one")
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) == size:
            yield batch
            batch = []
    if len(batch) > 0:
        yield batch


def unique(rows, key=None):
    """Rows without repeats, in the order in which they first came."""
    seen = []
    result = []
    for row in rows:
        if key is None:
            mark = row
        else:
            mark = key(row)
        if mark not in seen:
            seen.append(mark)
            result.append(row)
    return result


def flatten(value):
    """All leaves of nested lists and tuples."""
    result = []
    stack = [value]
    while len(stack) > 0:
        item = stack.pop()
        if isinstance(item, list) or isinstance(item, tuple):
            index = len(item) - 1
            while index >= 0:
                stack.append(item[index])
                index = index - 1
        else:
            result.append(item)
    return result


def group(rows, field):
    groups = {}
    for row in rows:
        if field in row:
            value = row[field]
        else:
            value = None
        if value not in groups:
            groups[value] = []
        groups[value].append(row)
    return groups


def pairs(rows):
    """Every row with the one after it."""
    iterator = iter(rows)
    started = False
    before = None
    for row in iterator:
        if started:
            yield (before, row)
        before = row
        started = True


def count_down(start, step=1):
    if step <= 0:
        raise ValueError("step must be positive")
    current = start
    while current > 0:
        yield current
        current = current - step


def fill_gaps(rows, value=0):
    """Replaces None by `value`, in place, and says how many there were."""
    replaced = 0
    for index in range(len(rows)):
        if rows[index] is None:
            rows[index] = value
            replaced = replaced + 1
    return replaced


def common(first, second):
    """What is in both lists, in the order of the first."""
    result = []
    for item in first:
        if item in second:
            if item not in result:
                result.append(item)
    return result
