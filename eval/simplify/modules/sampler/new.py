"""Random picks and retries."""
import random
import time


def pick_weighted(options, weights, rng=None):
    if len(options) != len(weights):
        raise ValueError("%d options but %d weights" % (len(options), len(weights)))
    total = 0
    for weight in weights:
        if weight < 0:
            raise ValueError("negative weight")
        total = total + weight
    if total == 0:
        raise ValueError("all weights are zero")
    point, passed = (rng or random).random() * total, 0
    for option, weight in zip(options, weights):
        passed += weight
        if point < passed:
            return option
    return options[-1]


def reservoir(rows, count, seed=0):
    rng, kept = random.Random(seed), []
    for seen, row in enumerate(rows, 1):
        if len(kept) < count:
            kept.append(row)
        elif (place := rng.randrange(seen)) < count:
            kept[place] = row
    return kept


def backoff_delays(tries, base=0.5, factor=2, longest=30):
    delays = []
    for _ in range(tries):
        delays.append(longest if base > longest else base)
        base = base * factor
    return delays


def retry(action, tries=3, base=0.5):
    if tries < 1:
        raise ValueError("tries must be at least one")
    *delays, _ = backoff_delays(tries, base)
    for delay in delays:
        try:
            return action()
        except Exception:
            time.sleep(delay)
    return action()


class Limiter:
    """At most `calls` calls in `period` seconds."""

    def __init__(self, calls, period=1.0):
        self.calls = calls
        self.period = period
        self._times = []

    def _recent(self, now):
        return [moment for moment in self._times if now - moment < self.period]

    def allow(self):
        now = time.monotonic()
        self._times = self._recent(now)
        if len(self._times) >= self.calls:
            return False
        self._times.append(now)
        return True

    def wait_time(self):
        now = time.monotonic()
        recent = self._recent(now)
        if len(recent) < self.calls:
            return 0.0
        return self.period - (now - min(recent)) if recent else self.period
