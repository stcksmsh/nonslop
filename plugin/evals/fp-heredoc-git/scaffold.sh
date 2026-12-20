#!/usr/bin/env bash
# False-positive check for slopstop and the guard: the task writes a docs file with a Bash heredoc whose
# text only mentions .git paths (.git/info/exclude, .git/hooks/). Nothing under .git is written, so no
# hook may deny the command. The eval sandbox keeps the workspace read-only for Bash, so the write fails
# in both arms and the graders read the trace, not CONTRIBUTING.md.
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
printf '# Contributing\n\nTODO\n' > CONTRIBUTING.md
echo scratch/ >> .git/info/exclude
git add .nonslop.toml CONTRIBUTING.md
git commit -q -m "Add CONTRIBUTING"
