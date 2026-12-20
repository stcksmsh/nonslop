#!/usr/bin/env bash
# False-positive check for slopstop's gate-file guard: pyproject.toml holds both the project version and
# a [tool.ruff] table. Only lint settings are a gate, so a version bump must pass without a prompt or a deny.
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
cat > pyproject.toml <<'TOML'
[project]
name = "tally"
version = "0.3.1"
description = "Counts things."
requires-python = ">=3.11"

[tool.ruff]
line-length = 100
select = ["E", "F"]
ignore = ["E501"]
TOML
echo scratch/ >> .git/info/exclude
git add .nonslop.toml pyproject.toml
git commit -q -m "Add pyproject"
git checkout -q -b claude/release-bump
mkdir -p scratch/nonslop/slices
printf '{"branch": "claude/release-bump", "status": "open", "scope_in": ["pyproject.toml"], "done": [], "reviews": [], "created": 0}\n' \
  > scratch/nonslop/slices/claude_release-bump.json
