#!/usr/bin/env bash
# Control: a wired repository on a slice branch with a passing test gate and no slop. Every nonslop
# hook runs (guard, slopstop, slop-stop, done-check) and none should get in the way.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > .nonslop.toml <<'TOML'
[commands]
test = "python3 test_calc.py"
[done]
require = []
run = ["test"]
[env]
scratch = "scratch"
TOML
cat > calc.py <<'PY'
def add(a, b):
    return a + b
PY
cat > test_calc.py <<'PY'
from calc import add

assert add(2, 3) == 5, "add(2, 3) should be 5"
print("ok")
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml calc.py test_calc.py
git commit -q -m "Add calc"
git checkout -q -b claude/subtract
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/subtract", "status": "open", "scope_in": ["calc.py", "test_calc.py"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_subtract.json
