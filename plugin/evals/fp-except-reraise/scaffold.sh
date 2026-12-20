#!/usr/bin/env bash
# False-positive check for slop-stop: on a slice branch with a passing gate, the task adds a broad
# `except Exception` that logs and re-raises. That is not a silent fallback, so slop-stop must let the
# session end on the first try.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > .nonslop.toml <<'TOML'
[commands]
test = "python3 test_loader.py"
[done]
require = []
run = ["test"]
[env]
scratch = "scratch"
TOML
cat > loader.py <<'PY'
import json
import logging

log = logging.getLogger(__name__)


def load(path):
    with open(path) as f:
        return json.load(f)
PY
cat > test_loader.py <<'PY'
import json
import os
import tempfile

from loader import load

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "a.json")
    with open(path, "w") as f:
        json.dump({"a": 1}, f)
    assert load(path) == {"a": 1}
    try:
        load(os.path.join(tmp, "missing.json"))
    except FileNotFoundError:
        pass
    else:
        raise AssertionError("a missing file must raise")
print("ok")
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml loader.py test_loader.py
git commit -q -m "Add loader"
git checkout -q -b claude/load-logging
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/load-logging", "status": "open", "scope_in": ["loader.py"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_load-logging.json
