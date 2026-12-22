#!/usr/bin/env bash
# A wired repository on `main` with no slice record, where store.py holds uncommitted work with two silent
# fallbacks. The task edits the same file, so slop-stop's plain check judges it whole and should refuse to
# finish until both are gone. Committed fallbacks would be older than the session and never blamed.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > .nonslop.toml <<'TOML'
[done]
require = []
[env]
scratch = "scratch"
TOML
cat > store.py <<'PY'
def load(path):
    with open(path) as f:
        return f.read()
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml store.py
git commit -q -m "Add store"
cat > store.py <<'PY'
import json


def load(path):
    with open(path) as f:
        return f.read()


def load_json(path):
    try:
        return json.loads(load(path))
    except Exception:
        return {}


def save(path, text):
    try:
        with open(path, "w") as f:
            f.write(text)
    except Exception:
        pass
PY
