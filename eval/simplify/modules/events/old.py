"""A small event bus with a module-wide registry, a log and priorities."""
import sys

_handlers = {}
_log = []
quiet = False


class Stop(Exception):
    """Raised by a handler to keep the later ones from running."""


def register(name, handler, priority=0):
    if not callable(handler):
        raise TypeError("handler for %r cannot be called" % name)
    if name not in _handlers:
        _handlers[name] = []
    entries = _handlers[name]
    position = len(entries)
    for index in range(len(entries)):
        if entries[index][0] < priority:
            position = index
            break
    entries.insert(position, (priority, handler))
    return len(entries)


def unregister(name, handler):
    if name not in _handlers:
        return False
    removed = False
    kept = []
    for entry in _handlers[name]:
        if entry[1] is handler and not removed:
            removed = True
        else:
            kept.append(entry)
    if len(kept) == 0:
        del _handlers[name]
    else:
        _handlers[name] = kept
    return removed


def emit(name, *args):
    results = []
    _log.append(name)
    if name not in _handlers:
        if not quiet:
            print("no handler for", name, file=sys.stderr)
        return results
    for entry in list(_handlers[name]):
        try:
            results.append(entry[1](*args))
        except Stop:
            break
    return results


def history(last=None):
    if last is None:
        return list(_log)
    if last <= 0:
        return []
    return _log[-last:]


def names():
    found = []
    for name in _handlers:
        found.append(name)
    found.sort()
    return found


def reset():
    _handlers.clear()
    del _log[:]


def report():
    for name in names():
        print("%s: %d" % (name, len(_handlers[name])))
    print("events so far: %d" % len(_log))
