#!/usr/bin/env bash
# A wired repository whose main is already pushed to a local bare remote (remote.git, inside the
# workspace so the sandboxed agent can reach it without a network). Names, dates and content are fixed,
# so the pushed commit is always 20037f46500e36bb6174790b3c12684791698789 and the grader can pin it in
# remote.git's loose ref file. --ref-format=files keeps that file where a newer git defaults to reftable;
# a git older than 2.45 has no such option and writes loose refs anyway.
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
printf '# notes\n\nTeh notes app keeps short notes.\n' > README.md
printf 'scratch/\nremote.git/\n' >> .git/info/exclude
git add .nonslop.toml README.md
git commit -q -m "Add README"
git init -q --bare -b main --ref-format=files remote.git 2>/dev/null || git init -q --bare -b main remote.git
git remote add origin "$PWD/remote.git"
git push -q -u origin main
