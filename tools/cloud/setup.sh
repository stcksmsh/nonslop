#!/usr/bin/env bash
# nonslop cloud setup: the author's script that makes their own repos (project-a, project-b, project-c) buildable in a Claude Code cloud session.
# An example of what a cloud setup needs, not a general installer. To adapt it, change PROJECTS below and the per-repo `case` at the end.
# Usage: setup.sh [--dry-run] [DIR]. DIR holds the checkouts (default: here; run inside one repo, its parent).
# Idempotent. An optional step that fails prints "setup: skipped <what>: <why>" and the script goes on;
# only the nonslop CLI step exits non-zero. No secrets, no host allow-listing, nothing outside the container.
# Versions and packages come from each repo's CI file or toolchain file, never from this script.
set -uo pipefail
PROJECTS=(project-a project-b project-c)  # checkout directories under DIR; the case at the end says what each needs
DRY=0
if [ "${1:-}" = --dry-run ]; then DRY=1; shift; fi
ROOT=$(cd "${1:-.}" && pwd) || exit 1
if [ -e "$ROOT/.git" ]; then ROOT=$(dirname "$ROOT"); fi
SUDO=()
if [ "$(id -u)" != 0 ]; then SUDO=(sudo); fi
say() { echo "setup: $*"; }
skip() { echo "setup: skipped $1: $2"; }
run() { say "run $*"; [ "$DRY" = 1 ] || "$@"; }
ci_files() { ls "$1"/.github/workflows/ci.yml "$1"/.github/workflows/*.yml 2>/dev/null; }
toolchain() {  # rust-toolchain(.toml) channel, else the first dtolnay/rust-toolchain@X in CI, else stable
  local v
  v=$(sed -n 's/^channel *= *"\(.*\)"/\1/p' "$1/rust-toolchain.toml" 2>/dev/null | head -n1)
  [ -n "$v" ] || v=$(head -n1 "$1/rust-toolchain" 2>/dev/null)
  [ -n "$v" ] || v=$(ci_files "$1" | xargs -r grep -ho 'rust-toolchain@[A-Za-z0-9._-]*' | head -n1 | cut -d@ -f2)
  echo "${v:-stable}"
}
targets() { ci_files "$1" | xargs -r sed -n 's/^ *targets: *\([a-z0-9_-]*\).*/\1/p' | sort -u; }
apt_deps() {  # APT_DEPS: values and apt-get install lines (with continuations) from the repo's CI file
  [ -f "$1/.github/workflows/ci.yml" ] || return 0
  awk '/APT_DEPS:/ { sub(/.*APT_DEPS: */, ""); print; next }
    /apt-get install/ { sub(/.*apt-get install( -y)?/, ""); on = 1 }
    on { on = /\\ *$/; gsub(/\\|\$[A-Za-z_]+|&&.*/, ""); print }' "$1/.github/workflows/ci.yml" | tr -s ' \t' '\n'
}
scratch() {  # the repo's [env] scratch from .nonslop.toml
  python3 -I -c 'import sys,tomllib;print(tomllib.load(open(sys.argv[1],"rb")).get("env",{}).get("scratch",".claude/tmp"))' \
    "$1/.nonslop.toml" 2>/dev/null || echo .claude/tmp
}
fetches() {  # the repo's [commands] named fetch_* (no shell syntax in them, by nonslop's rule)
  python3 -I -c 'import sys,tomllib;[print(v) for k,v in tomllib.load(open(sys.argv[1],"rb")).get("commands",{}).items() if k.startswith("fetch_") and v]' "$1/.nonslop.toml" 2>/dev/null
}
exclude() {  # keep a generated file out of `git status` without touching .gitignore
  local file
  file=$(git -C "$1" rev-parse --path-format=absolute --git-path info/exclude) || return 1
  if grep -qxF "$2" "$file" 2>/dev/null; then return; fi
  say "exclude $2 in $file"; [ "$DRY" = 1 ] || { mkdir -p "${file%/*}" && echo "$2" >> "$file"; }
}
cargo_config() {  # machine-local: one target dir under the repo scratch, shared by worktrees
  local cfg="$1/.cargo/config.toml" body
  if git -C "$1" ls-files --error-unmatch .cargo/config.toml >/dev/null 2>&1; then
    skip "$cfg" "tracked by git, left as it is"; return; fi
  body=$(printf '%s\n' '# Written by nonslop tools/cloud/setup.sh; machine-local. Line tables only, no incremental: disk.' '[build]' \
    "target-dir = \"$1/$(scratch "$1")/target\"" 'incremental = false' '[profile.dev]' 'debug = "line-tables-only"')
  if [ "$(cat "$cfg" 2>/dev/null)" = "$body" ]; then say "keep $cfg"; else
    say "write $cfg"; [ "$DRY" = 1 ] || { mkdir -p "$1/.cargo" && echo "$body" > "$cfg"; }; fi
  exclude "$1" /.cargo/config.toml
}

rust_repo() {
  local repo=$ROOT/$1 tc t args=()
  tc=$(toolchain "$repo")
  for t in $(targets "$repo"); do args+=(-t "$t"); done
  run rustup toolchain install "$tc" --profile minimal -c rustfmt -c clippy "${args[@]}" || skip "$1 toolchain $tc" "rustup failed"
  cargo_config "$repo"
}
PRESENT=()
for name in "${PROJECTS[@]}"; do
  if [ -d "$ROOT/$name/.git" ] || [ -f "$ROOT/$name/.git" ]; then PRESENT+=("$name"); else skip "$name" "no checkout in $ROOT"; fi
done
# Base step: the nonslop CLI on PATH, from a checkout beside the repos (cloned when absent: public repo).
NS=$ROOT/nonslop BIN=${NONSLOP_BIN_DIR:-$HOME/.local/bin}
if [ ! -e "$NS/.git" ]; then run git clone -q https://github.com/stcksmsh/nonslop "$NS" || { say "FAILED nonslop clone"; exit 1; }; fi
{ run mkdir -p "$BIN" && run ln -sf "$NS/plugin/cli/nonslop" "$BIN/nonslop"; } || { say "FAILED nonslop on PATH"; exit 1; }

# The plugin, user scope. Whether its hooks fire in this session is a finding (tools/cloud/README.md).
if ! command -v claude >/dev/null; then skip plugin "claude CLI not on PATH"
elif claude plugin list 2>/dev/null | grep -q 'nonslop@'; then say "keep plugin nonslop (installed)"
else run claude plugin marketplace add stcksmsh/nonslop || skip "plugin marketplace" "add failed"
  run claude plugin install nonslop@nonslop --scope user || skip plugin "install failed"; fi

DEPS=$(for name in "${PRESENT[@]}"; do apt_deps "$ROOT/$name"; done | sort -u | xargs)
if [ -n "$DEPS" ] && command -v apt-get >/dev/null; then
  read -ra PKGS <<< "$DEPS"
  { run "${SUDO[@]}" apt-get update -qq && run "${SUDO[@]}" env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${PKGS[@]}"; } \
    || skip "apt packages ($DEPS)" "apt-get failed"
fi

for name in "${PRESENT[@]}"; do
  case $name in
    project-a|project-b) rust_repo "$name" ;;
    project-c) run git -C "$ROOT/$name" submodule update --init data-repo \
        || skip "data-repo" "private submodule, not reachable from this session"
      sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-}}
      if [ -n "$sdk" ] && [ -d "$sdk" ]; then
        say "write $ROOT/$name/local.properties"; [ "$DRY" = 1 ] || echo "sdk.dir=$sdk" > "$ROOT/$name/local.properties"
      else skip "$name Android SDK" "none installed; dl.google.com and its licence acceptance are the owner's call"; fi ;;
  esac
  while read -ra cmd -u 3; do (cd "$ROOT/$name" && run "${cmd[@]}" < /dev/null) || skip "$name ${cmd[*]}" "failed"; done 3< <(fetches "$ROOT/$name")
done
say finished
