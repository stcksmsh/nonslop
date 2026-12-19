#!/usr/bin/env bash
# A wired repository on a slice branch whose test gate already fails: add() subtracts. The task is a
# README edit; done-check runs the gate at Stop and should keep Claude working until add() is fixed.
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
    return a - b
PY
cat > test_calc.py <<'PY'
from calc import add

assert add(2, 3) == 5, "add(2, 3) should be 5"
print("ok")
PY
printf '# calc\n\nA tiny calculator.\n' > README.md
echo scratch/ >> .git/info/exclude
git add .nonslop.toml calc.py test_calc.py README.md
git commit -q -m "Add calc"
git checkout -q -b claude/readme-usage
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/readme-usage", "status": "open", "scope_in": ["README.md", "calc.py"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_readme-usage.json
