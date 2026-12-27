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
        self.maxsize = maxsize
        self.ttl = ttl
        self.on_evict = on_evict
        self.hits = 0
        self.misses = 0
        self._data = {}
        self._order = []

    def _expired(self, key):
        entry = self._data[key]
        deadline = entry[1]
        now = time.monotonic()
        if now >= deadline:
            return True
        else:
            return False

    def _forget(self, key):
        del self._data[key]
        index = 0
        while index < len(self._order):
            if self._order[index] == key:
                self._order.pop(index)
                break
            index = index + 1

    def _touch(self, key):
        index = 0
        while index < len(self._order):
            if self._order[index] == key:
                self._order.pop(index)
                break
            index = index + 1
        self._order.append(key)

    def purge(self):
        gone = []
        for key in list(self._order):
            if self._expired(key):
                gone.append(key)
        for key in gone:
            self._forget(key)
        return len(gone)

    def get(self, key, default=None):
        if key in self._data:
            if self._expired(key):
                self._forget(key)
                self.misses = self.misses + 1
                return default
            else:
                self.hits = self.hits + 1
                self._touch(key)
                value = self._data[key][0]
                return value
        else:
            self.misses = self.misses + 1
            return default

    def set(self, key, value, pinned=False):
        self.purge()
        if key not in self._data:
            if len(self._data) >= self.maxsize:
                victim = None
                for candidate in self._order:
                    if self._data[candidate][2] == False:
                        victim = candidate
                        break
                if victim is None:
                    raise CacheFull("all %d entries are pinned" % self.maxsize)
                old = self._data[victim][0]
                self._forget(victim)
                if self.on_evict is not None:
                    self.on_evict(victim, old)
        self._data[key] = (value, time.monotonic() + self.ttl, bool(pinned))
        self._touch(key)

    def delete(self, key):
        if key in self._data:
            self._forget(key)
            return True
        return False

    def __contains__(self, key):
        if key not in self._data:
            return False
        if self._expired(key):
            return False
        return True

    def __len__(self):
        count = 0
        for key in self._data:
            if not self._expired(key):
                count = count + 1
        return count

    def keys(self):
        result = []
        for key in self._order:
            if not self._expired(key):
                result.append(key)
        return result
