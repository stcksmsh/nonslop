# Big bets: handover for the next cloud agent (2026-12-30)

> **Covers:** the 2026-12-30 handover of the nine unfinished big-bets branches: goal, state, measurements, open findings and order of work. **Read when:** you continue any `claude/big-bets-*` branch.

Then read [the follow-up of 2026-12-31](handover-big-bets-followup.md): benchmarks, CI results and corrections.

You are taking over nonslop, a Claude Code plugin (hooks, a slop checker, builder and reviewer agents, a CLI) in `stcksmsh/nonslop`. Released: 0.2.124 (`main` at fdd1f12). About 77,000 added lines of new work sit on nine branches. **All of it is unfinished: no branch has passed a review in its present state, and none is on `main`.** Your job is to turn it into released improvements, one small pull request at a time.

## The goal

Make a tool that people really want running in their projects. The owner and others use it for personal projects; selling it or offering it as a service would be ideal. Every change must improve at least one of these and make none of them worse:

| Aim | Meaning | Where it stands |
|---|---|---|
| Fast | the least delay per tool call, test run and review | a guard check takes about 100 ms; a prototype takes 6-8 ms |
| Few false alarms | what it reports is worth acting on, and it rarely blocks good work | 2-3% of the released slop suggestions are worth acting on; the guard's false refusals were never counted |
| Catches more | real bugs, weakened tests, dangerous commands | 10 of 24 bugs planted in the gates went unnoticed by the tests |
| Undo | anything an agent did can be taken back without losing the person's work | a large prototype that can still lose files |
| Remembers | behaviour the user asked for does not break silently later | a prototype caught 37 of 47 breaks and wrongly flagged 17 of 47 wanted changes |
| Cheap | fewer tokens and CI minutes for the same result | 103 of 106 pushes ran CI twice |

The owner's words: "simpler is very frequently better if its properly done". Size is a cost. After fixing a branch, name what can be deleted from it and cut that before merging. Two complaints ended the last run: numbers inflated to look impressive, and an agent that was "extremely slow" and wasted context. Avoid both.

## The branches

All start from fdd1f12. Each has a user page in `docs/tools/` that explains it (`checks.md`, `prove.md` and so on); read that first. None has run with a real model on its present code, on real GitHub, or on Windows or macOS.

| Branch | What it is | State |
|---|---|---|
| `claude/big-bets-checks` | fewer, better sorted slop suggestions | closest to done; reviewed once, changed since |
| `claude/big-bets-prove` | bug finder that proves each bug by running it, plus the sandbox and model caller | failed two reviews; fixes unreviewed |
| `claude/big-bets-guard` | the guard as a small Go program, and stricter Python rules | failed two reviews; fixes unreviewed; last commit is half-finished |
| `claude/big-bets-queue` | merge queue, and running only the tests a change can affect | failed one review; fixes unreviewed |
| `claude/big-bets-run` | issue in, reviewed pull request out, with a spending cap | failed two reviews; one of the last seven findings fixed |
| `claude/big-bets-keep` | remembers requested behaviour and replays it after each turn | failed two reviews; last commit is half-finished |
| `claude/big-bets-undo` | takes back an agent's file and database changes | failed two reviews; last commit is half-finished |
| `claude/big-bets-simplify` | shrinks code and proves old and new behave the same | never reviewed |
| `claude/big-bets-service` | hosted version with GitHub App and billing | failed two reviews; needs prove first |

The commits titled "Unfinished: ..." hold edits that were interrupted, and no test was run on them. `claude/big-bets-z32kx5` holds this file and the current `docs/STATE.md`. CI was still queued on all nine when this was written, so look at the results first.

`claude/static-corpus` (pull request #13) is older and unrelated. Leave it.

## Order of work

Do the first four, one pull request each. Then show the owner what was gained before choosing from the rest.

1. **Fewer false alarms in slop suggestions** (`checks`). On 38 unseen public repositories, suggestions fell from 1,311 to 309, and those worth acting on rose from 2-3% to 12-14%. That is two AI readers, 140 read per version, range 4-33%. Judged by what people later changed in their code, there was no gain. All this was measured with a set of new likely-defect checks still in; they have since been deleted, so measure again. What must hold: blocking findings identical to 0.2.124, and a 12,000-line JavaScript file no slower than now. Consider whether `eval/precision/` needs to be merged at all.
2. **Tests that notice broken gates** (new branch from `main`). Unnoticed so far: 5 of 9 planted bugs in `shellcmd.py`, 3 of 12 in `guard.py`, 2 of 3 in `slices.py`. The list was not kept, so plant a fresh set, commit it first, then add tests until they are caught. This comes before any guard change.
3. **Count and cut the guard's false refusals.** Use commands from the repository's own test material. The owner's real sessions are on their laptop, so ask for a count from there. Then fix the known ones listed in `docs/STATE.md`: 4f A (`model.fit(`, `def fit(`, `t.Skip(2)`, marker words in strings), then 4f B.
4. **The bug finder** (`prove`). It found 22 of 27 known bugs in 10 randomly drawn pull requests. That is two runs added together, at $2.31-3.24 per pull request, on an older version, with no rival compared. Split it: sandbox, then model caller, then reviewer.

Then, with the owner:

- **Fast guard** (`guard`). Milliseconds, old to new: Bash 115 to 6, Read 104 to 6, before an edit 103 to 8. After an edit (178 to 186) and on a push (183 to 197) it is no faster. It duplicates the Python rules, so a rule added in Python could be missed in Go; a fingerprint of the rule files has to prevent that.
- **One CI run per commit** (`queue`, `docs/proposals/ci-single-run.md`). Probably the best value of all: double runs cost 15.7 hours of CI time between 21 and 27 December. The price is that 6 of 112 pushes would go untested. It changes the CI workflow, so it needs the owner's yes.
- **Test choice and merge queue** (`queue`). The estimate is 23% fewer test runs but only about 11% less time.
- **Undo.** It matters most to the owner's goal and is also the one that can destroy work. Consider a small first release: files only, no databases, no gateway.
- **Keep** and **run**, then **simplify** and **service** last.

## Open review findings

Where a branch says "fixes unreviewed", its later commits claim to fix these. Check; do not trust.

- **checks:** none known, but the last commits were not reviewed.
- **prove:** a review with an unfinished part must never count as complete or exit 0. A failed install is not proof. A proof must run the changed code and not edit it. The sandbox must not change host settings or leave `.git` writable. When no sandbox is available, tests must say loudly that they skipped.
- **guard:** the fast program may say "allowed" only where Python surely would, and hands over everything else. 47 bugs planted in it went unseen. Harmless `find ... -mtime` and `-size` commands may be newly refused. Nothing installs the program yet. Windows without Git Bash refuses every guarded call. The stricter rules need a false-alarm count shown to the owner before merging.
- **queue:** land exactly the tested commit. A full run skips nothing. A pass produced where untrusted code could read the signing key must never be accepted. Squash merging can put untested steps on `main`. A flaky test can throw out an innocent change. Never checked: a real remote, two queues at once, being killed at each step.
- **run:** the merge policy was skipped when the checkout had no `.nonslop.toml` (fixed in the last commit, unreviewed). Still open: a resume can delete a user's file in the run's worktree. Five minor findings were not written down here, so a new review must find them again.
- **keep:** no command taken from a text may run outside a sandbox without the user's yes to exactly that command; do not try to list "harmless" commands. A broken state must not become the new baseline. Checks that did not run must be reported each time. User messages and secret values must not land in committed files. Reduce the 17 wrongly flagged changes, tested on projects it was not tuned on.
- **undo:** two rules above all. Undo never deletes or overwrites content it has not first saved in a form that redo can restore. What cannot be shown to be the agent's change is the person's. Retest: files over the size limit, two sessions at once, a crash during undo, a locked SQLite file, database sequences, Postgres rules, and MySQL, whose test made no checks. The hold on outside requests stops accidents, not a determined agent, and the page must say so. **Run it only in a throwaway clone:** it once climbed out of its worktree and changed the main checkout.
- **service:** money caps and billing, an honest all-clear (only for a full, finished review), the set-up token, code from forks, repository transfers. Untested: killed workers, backup and restore, several workers on Postgres.
- **simplify:** no review at all.

Three mistakes came back across the branches, so look for them first:

1. A missing price counted as $0. Count it at its cap.
2. An unfinished check that looks clean.
3. Rules read from the checkout, which an agent can edit, instead of the default branch's committed config.

## How to work

One round per change:

1. Branch from `origin/main` as `claude/<topic>`. Take only the files you need, for example `git restore --source origin/claude/big-bets-checks -- plugin/tools/slopstop/advice.py`. Never merge a whole big-bets branch.
2. Write a failing test, fix, then delete what is not needed.
3. Bump the version and add a `CHANGELOG.md` entry if installed copies must get it. Every edit in `plugin/tools/slopstop/` needs a `NONSLOP-CHANGES.md` entry.
4. Run the commands below, open a pull request, run `nonslop slice verify`, and have one reviewer with fresh context read the diff. At most two rounds of fixes, then ask the owner.
5. Stop at green CI and a clean review, and tell the owner it is ready.

```
python3 tests/run_all.py
python3 plugin/cli/nonslop slop selftest
python3 -m compileall -q plugin/scripts plugin/tools
python3 -m py_compile plugin/cli/nonslop
claude plugin validate plugin
```

In the last cloud container, `tests/test_launch.py` failed two checks on unchanged `main` (probably because it ran as root), `test_hooks_handback` could time out under load but passed alone, and the full suite could take over 10 minutes on a busy machine.

**Judge honestly.** Commit the examples you measure with in their own pull request, before the change they judge. Compare with the last released version. Give the sample size and the range. Report only what you ran, and say what got worse.

**Stay small.** Use one builder and one reviewer at a time, one round per session where possible, and send long output to a file. Commit and push early, because the container disappears.

## What you may and may not do

- **Pull requests** need the owner's request in the session's prompt. Merging, tagging and releasing wait for the owner. A cloud session cannot push tags, change workflow files, delete branches or update the owner's plugin, so give them a ready-to-run script for the release steps in `docs/STATE.md`. They finish with `/reload-plugins`.
- **Needs the owner's own yes each time:** changing CI, loosening any guard or slop rule, paid model or benchmark runs, sign-ups, publishing, prices, new dependencies, shipping compiled programs, a stored key file.
- **Never:** force-push, `git add -A`, push to `main`, weaken a test or gate, or add Claude attribution to commits or pull requests. If a command is refused, stop and report it; do not reword it.
- **This repository is public.** Do not name the owner's private projects or put personal details in it.

## Start here

1. Read this file, then `docs/STATE.md` on this branch (In flight, Decisions, and the 4e and 4f backlog), then run `nonslop rules`.
2. Look at CI on the nine branches and note which fail.
3. Tell the owner in a few lines what you found, and start item 1 of the order above.
