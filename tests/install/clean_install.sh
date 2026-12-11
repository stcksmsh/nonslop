#!/usr/bin/env bash
# Install nonslop the way README.md "Install" says, in a fresh container with no
# host config and no credentials, then wire a toy repository the way /nonslop:wire
# does without a model: `nonslop init --from <draft>`, `nonslop doctor`, commit, push.
# Needs docker and network. Not part of tests/run_all.py or CI.
# Usage: tests/install/clean_install.sh [image]   (default node:22-bookworm-slim)
set -euo pipefail

image="${1:-node:22-bookworm-slim}"

# The quoted heredoc expands inside the container, not here.
docker run -i --rm "$image" bash -euo pipefail -s <<'INSIDE'
export DEBIAN_FRONTEND=noninteractive DISABLE_AUTOUPDATER=1
echo "== base"
apt-get update -qq >/dev/null
apt-get install -y -qq --no-install-recommends git python3 ca-certificates >/dev/null
python3 --version
git --version
echo "node $(node --version)"
npm install -g --silent @anthropic-ai/claude-code >/dev/null
claude --version
ls -A ~/.claude 2>/dev/null || echo "no ~/.claude"

echo "== step 1, as in README.md"
claude plugin install nonslop --marketplace stcksmsh/nonslop --scope user
claude plugin list

plugin="$(ls -d ~/.claude/plugins/cache/nonslop/nonslop/*/ | sort -V | tail -1)"
cli="${plugin}cli/nonslop"
echo "installed copy: $plugin"

echo "== step 2 without a model: a toy repo with a bare origin"
cd "$(mktemp -d)"
git init -q --bare -b main origin.git
git clone -q origin.git demo 2>/dev/null
cd demo
git config user.email demo@example.com
git config user.name demo
git switch -q -c main
mkdir tests
printf 'import unittest\n\n\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertEqual(1 + 1, 2)\n' > tests/test_demo.py
git add tests/test_demo.py
git commit -q -m init
git push -q -u origin main
git remote set-head origin -a >/dev/null

mkdir -p .claude/tmp/wire
sed -e 's|^test = ""|test = "python3 -m unittest discover -s tests"|' -e 's|^run = \[\]|run = ["test"]|' "${plugin}templates/nonslop.toml" > .claude/tmp/wire/draft.toml
git switch -q -c nonslop-wire origin/main
python3 "$cli" init --from .claude/tmp/wire/draft.toml
python3 "$cli" doctor
git status --short
git add .nonslop.toml .claude/settings.json .gitignore
git commit -q -m "Wire nonslop"
git push -q -u origin nonslop-wire
echo "== origin"
git ls-remote --heads origin
python3 "$cli" gates
INSIDE
