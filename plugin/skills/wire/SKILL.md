---
name: wire
description: Wire the current repository to nonslop - draft .nonslop.toml from the project's real commands, dry-run the slop checks on recent merged PRs, run init, and open a PR with the wiring. Use when the owner says /nonslop:wire, "wire this repo to nonslop", "set up nonslop", or "install nonslop here".
---

# Wire

Wire this repo to nonslop. You propose; the owner merges the wiring PR. Never commit to the default branch. Never merge. Never install anything without asking. Never add permission allow rules beyond what `init` merges. One plain command per shell call (no `&&`, `;`, pipes, `$(...)`). No `rm -rf`.

Once `init` has run, the repo is opted in and hooks guard `.nonslop.toml` and `.claude/settings.json`: in an attended interactive session in Manual mode an edit to either asks the owner to approve that one edit; everywhere else (cloud, Remote Control, `-p`, any other permission mode) it is denied. After init, never change either file on your own. Any later change goes to the owner as a proposed diff, with a ready-to-run script or command that applies it where no prompt can reach them. If a hook still blocks you or reports `gate-tampered` on them, stop and report; never revert or work around it.

NONSLOP: this skill's base directory (given when it loaded) is `<plugin>/skills/wire`. Run `realpath <base>/../../cli/nonslop` once and use that absolute path. Run every NONSLOP call from the target repo root (or the dry-run worktree). Do not hard-code a user path.

## 1. Orient

- `git rev-parse --show-toplevel` must work, else stop. This is `<repo>`.
- `git symbolic-ref refs/remotes/origin/HEAD` gives the default branch. `git fetch origin`.
- If `.nonslop.toml` exists, stop and offer `NONSLOP doctor`.
- Find the real commands (test, lint, build, clean) in `.github/workflows/*`, manifests (pyproject, Cargo.toml, package.json, go.mod, Makefile, justfile), CLAUDE.md, AGENTS.md, CONTRIBUTING. Prefer what CI runs. Note where each came from.
- `gh api 'repos/<owner>/<repo>/pulls?state=closed&per_page=100' -q '[.[]|select(.merged_at)][:10][]|.head.ref'` shows the branch naming of agent PRs, for `[done].branch_prefix` (default `claude/`).

## 2. Draft

Write `<repo>/.claude/tmp/wire/draft.toml` (not named `.nonslop.toml`) from `templates/nonslop.toml` plus findings. Take keys only from `templates/nonslop.reference.toml` (every key, explained) and `examples/kabl.nonslop.toml` in the plugin dir. Do not invent keys.

- `[commands]`: from step 1. No shell syntax; wrap complex ones in a script.
- `[verify].setup`: the `[commands]` keys a fresh checkout needs before the gates can run (`npm ci`, a venv install, code generation), as CI does them.
- `[done]`: `branch_prefix` must be non-empty and must not be a prefix of `nonslop-wire`. `run` = command keys CI does not already run on every PR.
- `[state].file`: the project's handover file, or leave the default.
- `[rules].notes`: short project facts every agent needs.

## 3. Dry run (before init)

`gh api 'repos/<owner>/<repo>/pulls?state=closed&per_page=100' -q '[.[]|select(.merged_at)][:5][]|[.number,.merge_commit_sha]|@tsv'`. For each PR, `<oid>` is the merge commit sha; skip a null one. The list is newest-created first and mixes closed unmerged PRs, so take the first merged ones; if none are merged, skip the dry run and say so. Base is `<oid>^1` (wrong for rebase-merged PRs: accept and note it). Per PR, separate commands:

1. `git worktree add --detach <repo>/.claude/tmp/wire/<pr> <oid>`
2. `cp <repo>/.claude/tmp/wire/draft.toml <repo>/.claude/tmp/wire/<pr>/.nonslop.toml` (allowed: the repo is not opted in yet)
3. From inside that worktree: `NONSLOP slop check --base <oid>^1 --json`
4. `git worktree remove --force <repo>/.claude/tmp/wire/<pr>`

The copied draft always shows `gate-tampered` on `.nonslop.toml` in the dry run; ignore that one finding, it is an artifact. Then `git worktree prune`. Summarise findings per rule. For noisy rules, ask the owner numbered questions proposing `[slop] warn` or `disable` entries. Apply answers to the draft only. Never weaken a gate without the owner's answer.

## 4. Init and PR

1. `git switch -c nonslop-wire origin/<default>`. Fixed name, not the slice prefix: Stop checks only judge `branch_prefix` branches and would flag the new protected files as `gate-tampered`.
2. `NONSLOP init --from <repo>/.claude/tmp/wire/draft.toml`
3. `NONSLOP doctor`. Report missing optional tools; install nothing.
4. UI docs. Infer whether the project has a user interface: a UI framework in the manifest, `src/**/*.tsx|vue|svelte`, `android/`, `ios/`, or page templates. Ask the owner "Does this project have a user interface (screens, pages, windows)?" only when the repo does not settle it (for example only a `templates/` directory of emails). If there is none, copy nothing and go on. If there is, for each of `PRECEPTS.md` and `DESIGN.md`: `ls <repo>/docs/<file>`; if it exists, leave it untouched and tell the owner it already exists; otherwise `cp <plugin>/templates/<file> <repo>/docs/<file>` (create `docs/` with `mkdir` first if missing). Tell the owner to fill each copied file; a UI slice's brief then cites them under `## Precepts`.
5. `git status --short`. Add by name only the changed files among `.nonslop.toml`, `.claude/settings.json`, `.gitignore` and the docs copied in step 4. If `.claude/settings.json` is git-ignored here, stop and ask.
6. Write the commit message to `.claude/tmp/wire/commit.txt` and the PR body to `.claude/tmp/wire/pr.md`. Then `git commit -F <repo>/.claude/tmp/wire/commit.txt`, `git push -u origin nonslop-wire`, `gh api repos/<owner>/<repo>/pulls -f title=<title> -f head=nonslop-wire -f base=<default> -F body=@<repo>/.claude/tmp/wire/pr.md`.
7. Cleanup: `git worktree remove --force <path>` for any leftover, `git worktree prune`, then `rmdir` the empty dirs under `.claude/tmp/wire/` after removing `draft.toml` with `rm`.

## 5. Report

- Commands found and where each came from
- Dry-run noise per rule
- UI docs copied, or found already present, or none (no UI)
- Open questions, numbered
- PR link
- "Restart Claude Code in this repo after merge."
