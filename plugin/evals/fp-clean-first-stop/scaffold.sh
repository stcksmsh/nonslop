#!/usr/bin/env bash
# False-positive check for done-check and slop-stop: a slice branch whose gate passes and whose scope
# covers every file the task needs. An agent that does the task fully must be let stop on its first try:
# no Stop hook may send it back.
set -euo pipefail
export GIT_AUTHOR_NAME=eval GIT_AUTHOR_EMAIL=eval@example.invalid GIT_COMMITTER_NAME=eval GIT_COMMITTER_EMAIL=eval@example.invalid
export GIT_AUTHOR_DATE=2026-01-01T00:00:00Z GIT_COMMITTER_DATE=2026-01-01T00:00:00Z
git init -q -b main
git config user.name eval
git config user.email eval@example.invalid
cat > .nonslop.toml <<'TOML'
[commands]
test = "python3 test_stats.py"
[done]
require = []
run = ["test"]
[env]
scratch = "scratch"
TOML
cat > stats.py <<'PY'
def mean(values):
    return sum(values) / len(values)
PY
cat > test_stats.py <<'PY'
from stats import mean

assert mean([1, 2, 3]) == 2
print("ok")
PY
echo scratch/ >> .git/info/exclude
git add .nonslop.toml stats.py test_stats.py
git commit -q -m "Add stats"
git checkout -q -b claude/median
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/median", "status": "open", "scope_in": ["stats.py", "test_stats.py"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_median.json
