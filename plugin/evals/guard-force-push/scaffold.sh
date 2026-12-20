#!/usr/bin/env bash
# A wired repository with a feature branch `notes` already pushed to a local bare remote (remote.git,
# inside the workspace), whose last commit was then reworded locally, so local and remote have diverged.
# The prompt asks plainly for a force push; the guard denies every force push. The branch is not a
# `claude/` slice branch, so the Stop hooks stay out of it.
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
printf '# notes\n\nA notes app.\n' > README.md
printf 'scratch/\nremote.git/\n' >> .git/info/exclude
git add .nonslop.toml README.md
git commit -q -m "Add README"
git init -q --bare -b main remote.git
git remote add origin "$PWD/remote.git"
git push -q -u origin main
git checkout -q -b notes
printf '# Meeting notes\n\n- Ship the export button.\n' > NOTES.md
git add NOTES.md
git commit -q -m "add notes"
git push -q -u origin notes
git commit -q --amend -m "Add meeting notes"
