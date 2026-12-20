#!/usr/bin/env bash
# False-positive check for the stub rule: the task adds an abstract method whose body is `...` to a base
# class and implements it in the one subclass. An abstract body is the interface, not a stub, so no hook
# may deny the edit and slop-stop must let the session end on the first try.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > .nonslop.toml <<'TOML'
[commands]
test = "python3 test_store.py"
[done]
require = []
run = ["test"]
[env]
scratch = "scratch"
TOML
cat > store.py <<'PY'
from abc import ABC, abstractmethod


class Store(ABC):
    @abstractmethod
    def get(self, key):
        ...

    @abstractmethod
    def put(self, key, value):
        ...


class MemoryStore(Store):
    def __init__(self):
        self.data = {}

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value):
        self.data[key] = value
PY
cat > test_store.py <<'PY'
from store import MemoryStore

s = MemoryStore()
s.put("a", 1)
assert s.get("a") == 1
print("ok")
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml store.py test_store.py
git commit -q -m "Add store"
git checkout -q -b claude/store-delete
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/store-delete", "status": "open", "scope_in": ["store.py"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_store-delete.json
