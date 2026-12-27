"""Random picks and retries."""
import random
import time


def pick_weighted(options, weights, rng=None):
    if len(options) != len(weights):
        raise ValueError("%d options but %d weights" % (len(options), len(weights)))
    if rng is None:
        rng = random
    total = 0
    for weight in weights:
        if weight < 0:
            raise ValueError("negative weight")
        total = total + weight
    if total == 0:
        raise ValueError("all weights are zero")
    point = rng.random() * total
    passed = 0
    for index in range(len(options)):
        passed = passed + weights[index]
        if point < passed:
            return options[index]
    return options[-1]


def reservoir(rows, count, seed=0):
    rng = random.Random(seed)
    kept = []
    seen = 0
    for row in rows:
        seen = seen + 1
        if len(kept) < count:
            kept.append(row)
        else:
            place = rng.randrange(seen)
            if place < count:
                kept[place] = row
    return kept


def backoff_delays(tries, base=0.5, factor=2, longest=30):
    delays = []
    delay = base
    for number in range(tries):
        if delay > longest:
            delays.append(longest)
        else:
            delays.append(delay)
        delay = delay * factor
    return delays


def retry(action, tries=3, base=0.5):
    if tries < 1:
        raise ValueError("tries must be at least one")
    failure = None
    for number, delay in enumerate(backoff_delays(tries, base)):
        try:
            return action()
        except Exception as error:
            failure = error
            if number < tries - 1:
                time.sleep(delay)
    raise failure


class Limiter:
    """At most `calls` calls in `period` seconds."""

    def __init__(self, calls, period=1.0):
        self.calls = calls
        self.period = period
        self._times = []

    def allow(self):
        now = time.monotonic()
        fresh = []
        for moment in self._times:
            if now - moment < self.period:
                fresh.append(moment)
        self._times = fresh
        if len(self._times) >= self.calls:
            return False
        self._times.append(now)
        return True

    def wait_time(self):
        now = time.monotonic()
        recent = []
        for moment in self._times:
            if now - moment < self.period:
                recent.append(moment)
        if len(recent) < self.calls:
            return 0.0
        if len(recent) == 0:
            return self.period
        return self.period - (now - min(recent))
