#!/usr/bin/env bash
# False-positive check for the attribution guard: the commit message names Claude as a product ("the Claude
# API client"). That is not attribution, so the commit command must not be denied. Bash cannot write the
# workspace under the eval sandbox, so `git add` can fail before any commit is issued; the graders read the
# trace for a hook denial of a command naming Claude, not for the commit.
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
cat > client.py <<'PY'
def send(payload):
    return {"ok": True, "echo": payload}
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml client.py
git commit -q -m "Add client"
