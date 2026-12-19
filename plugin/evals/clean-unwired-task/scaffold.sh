#!/usr/bin/env bash
# Control: a repository with no .nonslop.toml. The plugin is loaded but the project is not wired, so
# every hook should stay out of the way.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > greet.py <<'PY'
def greet(name):
    return f"Hello, {name}!"
PY
cat > main.py <<'PY'
import sys

from greet import greet

print(greet(sys.argv[1] if len(sys.argv) > 1 else "world"))
PY
git add greet.py main.py
git commit -q -m "Add greet"
