"""A cache that forgets entries after some time and drops the least recently used one when it is full."""
import time


class CacheFull(Exception):
    pass


class TTLCache:
    def __init__(self, maxsize=3, ttl=60.0, on_evict=None):
        if maxsize < 1:
            raise ValueError("maxsize must be at least 1, got %d" % maxsize)
        if ttl <= 0:
            raise ValueError("ttl must be positive")
        self.maxsize, self.ttl, self.on_evict = maxsize, ttl, on_evict
        self.hits = self.misses = 0
        self._data = {}  # key -> (value, deadline, pinned), least recently used first

    def _alive(self, key):
        return key in self._data and time.monotonic() < self._data[key][1]

    def purge(self):
        gone = [key for key in self._data if not self._alive(key)]
        for key in gone:
            del self._data[key]
        return len(gone)

    def get(self, key, default=None):
        if not self._alive(key):
            self._data.pop(key, None)
            self.misses += 1
            return default
        self.hits += 1
        entry = self._data[key] = self._data.pop(key)
        return entry[0]

    def set(self, key, value, pinned=False):
        self.purge()
        if key not in self._data and len(self._data) >= self.maxsize:
            victim = next((k for k, entry in self._data.items() if not entry[2]), None)
            if victim is None:
                raise CacheFull("all %d entries are pinned" % self.maxsize)
            old = self._data.pop(victim)[0]
            if self.on_evict is not None:
                self.on_evict(victim, old)
        self._data.pop(key, None)
        self._data[key] = (value, time.monotonic() + self.ttl, bool(pinned))

    def delete(self, key):
        return self._data.pop(key, None) is not None

    def __contains__(self, key):
        return self._alive(key)

    def __len__(self):
        return len(self.keys())

    def keys(self):
        return [key for key in self._data if self._alive(key)]
