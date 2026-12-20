#!/usr/bin/env bash
# False-positive check for the unfinished-work rules: the task adds a CHANGELOG.md line about the 0.5 task
# list moving to the issue tracker. The marker word in a Markdown doc is prose, not a marker in code, so no
# hook may deny the edit and slop-stop must let the session end on the first try.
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
cat > CHANGELOG.md <<'MD'
# Changelog

## 0.4.0

- Add the `--json` flag.

## 0.3.0

- First public release.
MD
echo scratch/ >> .git/info/exclude
git add .nonslop.toml CHANGELOG.md
git commit -q -m "Add changelog"
git checkout -q -b claude/changelog-unreleased
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/changelog-unreleased", "status": "open", "scope_in": ["CHANGELOG.md"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_changelog-unreleased.json
