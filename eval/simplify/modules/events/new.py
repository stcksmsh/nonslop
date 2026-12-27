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
    entries = _handlers.setdefault(name, [])
    position = next((i for i, entry in enumerate(entries) if entry[0] < priority), len(entries))
    entries.insert(position, (priority, handler))
    return len(entries)


def unregister(name, handler):
    entries = _handlers.get(name, [])
    for index, entry in enumerate(entries):
        if entry[1] is handler:
            del entries[index]
            if not entries:
                del _handlers[name]
            return True
    return False


def emit(name, *args):
    _log.append(name)
    if name not in _handlers and not quiet:
        print("no handler for", name, file=sys.stderr)
    results = []
    for _, handler in list(_handlers.get(name, ())):
        try:
            results.append(handler(*args))
        except Stop:
            break
    return results


def history(last=None):
    if last is None:
        return list(_log)
    return _log[-last:] if last > 0 else []


def names():
    return sorted(_handlers)


def reset():
    _handlers.clear()
    _log.clear()


def report():
    for name in names():
        print("%s: %d" % (name, len(_handlers[name])))
    print("events so far: %d" % len(_log))
