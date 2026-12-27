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
    if batch:
        yield batch


def unique(rows, key=None):
    """Rows without repeats, in the order in which they first came."""
    seen, result = [], []
    for row in rows:
        mark = row if key is None else key(row)
        if mark not in seen:
            seen.append(mark)
            result.append(row)
    return result


def flatten(value):
    """All leaves of nested lists and tuples."""
    result, stack = [], [value]
    while stack:
        item = stack.pop()
        if isinstance(item, (list, tuple)):
            stack.extend(reversed(item))
        else:
            result.append(item)
    return result


def group(rows, field):
    groups = {}
    for row in rows:
        groups.setdefault(row[field] if field in row else None, []).append(row)
    return groups


def pairs(rows):
    """Every row with the one after it."""
    iterator = iter(rows)
    for before in iterator:
        for row in iterator:
            yield (before, row)
            before = row


def count_down(start, step=1):
    if step <= 0:
        raise ValueError("step must be positive")
    while start > 0:
        yield start
        start = start - step


def fill_gaps(rows, value=0):
    """Replaces None by `value`, in place, and says how many there were."""
    gaps = [index for index, row in enumerate(rows) if row is None]
    for index in gaps:
        rows[index] = value
    return len(gaps)


def common(first, second):
    """What is in both lists, in the order of the first."""
    result = []
    for item in first:
        if item in second and item not in result:
            result.append(item)
    return result
