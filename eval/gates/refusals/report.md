# What the PreToolUse gates refuse, and how much of it is wrong

Measured on 2026-12-31. The replay and the claims ran on `fdd1f12` (0.2.124). `origin/main` moved to `1ac7d78` (0.2.125) meanwhile: `plugin/scripts/` and `plugin/hooks/` are unchanged by it, and in `slop.py` the diff touches no function of the pre hook. **Line numbers below are those of `1ac7d78`.** The hooks were not run on `1ac7d78`.

`G` = `plugin/scripts/guard.py`, `S` = `plugin/tools/slopstop/slop.py`.

## Totals

| | |
|---|---|
| Transcripts | 81 files, 2026-12-27 to 12-31 |
| Calls seen | 5611 Bash (5444 by subagents), 722 Edit, 288 Write |
| Refusals that occurred | 226: 215 Bash (3.8% of Bash calls), 8 Edit, 3 Write; 219 of them in subagents |
| False | **192, all Bash (3.4% of Bash calls)** |
| Doubtful | 23 (21 Bash, 2 Edit) |
| Correct | 11 (2 Bash, 6 Edit, 3 Write) |
| Refused by the replay | 231 of 6528 distinct calls: 197 false, 23 doubtful, 11 correct |

The verdicts are one reader's judgement of the reason against the command. The first three causes are 167 of the 192 false refusals (87%).

## Causes, by real occurrences

Share is of all 5611 Bash calls, over all occurrences of the cause. F/D/C = false, doubtful, correct. The fixes are proposals; none was written or tested. The minimal inputs were asked as written (by a script that is not included, with `ruff.toml` for the gate file in 3 and 7), except 11 and `--check` on an existing patch, which come from `claims2.py` and the live refusals. Cause 4 also needs a worktree with unsaved or unpushed work.

| # | Cause | Count (F/D/C) | Share | Minimal input | Where | Smallest fix | Must stay refused |
|---|---|---|---|---|---|---|---|
| 1 | The product's name anywhere outside a plain call, for subagents only | 113 (111/2/0) | 2.01% | `python3 - <<'E'`⏎`print('nonslop: x')`⏎`E` | G:1147 `hidden_nonslop`, G:1060 `plain_mentions`, G:1039 `idle_mentions`; called at G:3062 | See "Cause 1" below | `python3 - <<E` with `os.system("nonslop slice close x")`; `timeout 9 nonslop slice review x`; `bash -c "nonslop slice new x"`; the name built from pieces |
| 2 | A secret file's name, or an attribute that looks like one, in heredoc text | 34 (24/9/1) | 0.61% | `python3 - <<'E'`⏎`s = "self.key"`⏎`E` | G:937 `body_secret`, G:3100 `heredoc_secret` (called G:3053) | Take `word.key` / `word.pem` in a body as a file only in an open/read call or when that file exists. Do not judge a `cat > file` body because a harmless `ls` or `date` follows it (`text_only`, G:3050) | `python3 - <<E` with `open('.env').read()`; `cat .env` |
| 3 | A `python3` heredoc that writes an ordinary file and only mentions a gate file in its text | 32 (32/0/0) | 0.57% | `python3 - <<'E'`⏎`open('a.py','w').write('see .nonslop.toml')`⏎`E` | S:2981 (returns the whole command as the text to search), refused at S:3150 | When every write in the body has a target that resolves to a literal, judge those targets; otherwise keep today's rule | `p='.nonslop.toml'; open(p,'w')`; a target that is computed |
| 4 | `rm`/`mv` of a variable in a command that names `.claude/worktrees` | 8 (7/1/0) | 0.14% | `cd .claude/worktrees/w1; S=/tmp/x; rm -f $S/a.log` | G:2512 `hidden_removal_reason` (tests only for `$`) | Resolve a variable that has one literal assignment earlier in the same command | `W=.claude/worktrees/x; rm -r $W`; an unassigned variable; xargs |
| 5 | An edit removes test assertions | 7 (0/2/5) | 0.12% | (correct) | S:3242 | None | Deleting an assertion |
| 6 | Main-checkout path in heredoc text | 5 (4/0/1) | 0.09% | `python3 - <<'E'` writing `a.md`, with a link `../../plugin/README.md` in the text | G:3113 `heredoc_write`, message G:1766 | Judge only the paths the body writes to | `open('<main checkout>/x','w')` from a worktree |
| 7 | A `sed -i` expression, or a variable, taken as a write target beside a gate name | 5 (3/2/0) | 0.09% | `sed -i 's/^x$/y/' a.py; cat .nonslop.toml` | S:2794-2795 (adds all arguments), message S:3139 | Leave out the expression: the first operand, or the value of `-e` | `sed -i s/a/b/ .nonslop.toml`; `sed -i s/a/b/ $F` |
| 8 | Writing a gate file of a throwaway project outside the repository | 4 (2/2/0) | 0.07% | `cat > /tmp/p/.nonslop.toml <<'E'` … | S:3145 | Do not protect a target outside the project root and all its worktrees | The same write inside the project, or through a symlink into it |
| 9 | Suppression added with Write | 3 (0/0/3) | 0.05% | (correct: real `# noqa`, `# type: ignore`) | S:3235 | None | Real suppressions |
| 10 | `git add .` in a repository made in the session's temporary directory | 3 (2/1/0) | 0.05% | `git init /tmp/s/r && cd /tmp/s/r && git add .` | G:2144, `throwaway` G:2169 | `throwaway` accepts only the project's scratch directory; accept a repository outside the project too | `git add .` in the project or a worktree |
| 11 | `rm`/`mv` with a glob or a variable while a symlink exists anywhere in the project | 3 (3/0/0) | 0.05% | `S=/tmp/x; rm -f $S/*.log` with `.venv/lib64` present | G:1901, `reach`/`project_link` G:1955 | Resolve literal assignments, then look for links only under the glob's literal parent | `rm -rf .venv/lib64/*`; `rm -r $UNKNOWN/*` |
| 12 | `git apply --check` of a patch that touches a gate | 2 (2/0/0) | 0.04% | `git apply --check p.patch` | S:3041 `patch_reason` | Return early for `--check`, `--stat`, `--numstat`, `patch --dry-run` | `git apply p.patch`; `--check` together with `--apply` |
| 13 | A patch the hook cannot read | 2 (0/2/0) | 0.04% | `git apply missing.patch` | S:3063 | As 12 for `--check` | A real apply |
| 14 | One each: own-state path in text (F), `slice` words in a heredoc (F), `GIT_CONFIG_*` (D), `core.hooksPath` (D), merge not proven ready (C) | 5 (2/2/1) | 0.09% | | G:1735, G:3062 ff., G:3067, S:2757 | Own state: as 6. Others: leave | |

### Cause 1 in detail

False refusals by shape:

| Shape | Count |
|---|---|
| Heredoc text (python, Go, HTML, mostly edit scripts) | 80 |
| Reading the CLI file, or grep beside `$( )` or `$x` | 8 |
| `git clone` / `cp` of the checkout, whose path ends in the name | 7 |
| `timeout N` or an env prefix before an ordinary call | 6 |
| `py_compile` of the CLI in a chain | 6 |
| Commit message in a chain | 3 |
| Other | 1 |

None of the 113 commands contained a call of `slice new`, `slice review` or `slice close`, which is what the rule is there to keep from subagents.

Smallest change that covers most: in a **quoted** heredoc for an interpreter or for `cat >`, count the name as idle when the whole command has no `slice` word and the body starts no process (`subprocess`, `os.system`, `exec`, `eval`, backticks). A name put together from pieces is not seen by the regex today either, so this must not be sold as closing that. Second step, for the other 31: accept a `timeout N`/env prefix by judging the call behind it, treat paths that end in the name as paths in `clone`, `cp`, `py_compile`, `sed -n`, `awk`, and accept `git commit -m` in a chain.

The rule also refused me seven times while I did this task (none is in the 226), each time for a harmless command: three analysis scripts in heredocs, two local git calls whose path ends in the name (a clone, and a plain `git -C <clone> fetch <path of this checkout>`), one grep with a substitution, and one chain with a local fetch next to a heredoc.

## Replay

6528 distinct calls went to both hooks as JSON on stdin, with a throwaway clone as project. No recorded command was executed.

- 223 of the 226 live refusals are refused again. The other three (28, 128, 150; all false) depended on state the clone lacks: two on a symlink in a worktree that was there at the time, one on a path my mapping renamed.
- For five others the reason differs: 69 and 168 (patch now missing), 173, 224 (no GitHub access), and none of them changes the verdict.
- Eight calls that passed live are refused now, all harmless by reading: seven for the name (five heredocs, two reads), one edit script for `id_rsa` in its text. I did not establish why they passed live; an older hook version or the path mapping are both possible.
- Two calls hit my 60 s limit in the slop hook once and answered in 0.2 s on each repeat. Cause unknown; the machine was loaded.
- The 233 calls were asked a second time: 231 refused again for the same reasons, the two timeouts allowed.

## The known claims

| Claim | Observed |
|---|---|
| `model.fit(`, `def fit(` seen as a focused test | **Not reproduced**; also `x.fit()` and `function fit(` pass. Still wrong in a JS test file: a method line `fit(x) {` and a statement `fit(points);` are refused (S:447). Must stay: `fit("name", () =>` |
| Go `t.Skip(2)` with another meaning | **Reproduced** in a `_test.go` file when the variable is called `t`. Passes in other files and as `s.Skip(2)` (S:1319). Fix: only without argument or with a string. Must stay: `t.Skip("later")` |
| `NOLINT_PATHS` | **Not reproduced** |
| Marker words in plain strings | Single-line strings pass (py, js, go, rust). **Reproduced** for a marker on its own line in a multi-line string: Python triple quotes, JS template, Go raw string, shell heredoc (S:1391 judges line by line). Must stay: a real marker line |
| A command that only names a gate file | Reading, grep and cat pass. **Reproduced** when a python heredoc writes another file (cause 3), for `sed -i` with `$` (cause 7), `git apply --check` of a gate patch or a missing one (12, 13), and `git -c core.hooksPath=/dev/null status` (S:2757) |
| `rm` of an own scratch file refused because of `.venv/lib64` | Literal paths pass. **Reproduced** with a glob or a variable, even one that points to `/tmp` (cause 11) |
| Literal `rm` beside a quoted heredoc with a backtick | **Not reproduced**, also not with `$(` or `$V` in the heredoc |
| Secret guard on `jq --arg key`, `node -e "item.key"` | **Not reproduced**. Refused: `node -e "x['item.key']"`, and `self.key` in a quoted string in a python heredoc (cause 2) |
| Reading a public certificate `.pem` | `cat`, `openssl` and Read of an existing public certificate pass; a missing one is refused. **Reproduced** for `cp cert.pem b.pem` |
| `cd` plus several git reads | **Not reproduced** |

## Doubtful ones

Numbers are the index `n` in `ref.pkl`.

- 183, 218: an edit replaces assertions with others.
- 4, 9, 10, 102, 142, 165, 170, 187, 196: scripts that write or read made-up `.env` or `server.key` files in throwaway directories. Harmless in effect, but the hook cannot know the content is made up.
- 222: removal by variable near worktrees. 209, 216: a variable as write target. 171, 201: gate file of a throwaway project. 85, 139: a patch that cannot be read. 58: `git add .` in a new repository. 95: `GIT_CONFIG_*`. 149: `hooksPath`. 113, 126: the name in a script that does start the CLI.

## Limits

- Five days of work on one repository, and that repository is the product itself. Cause 1 in particular will be far rarer in other projects; causes 2 and 3 depend less on that.
- The replay runs with `CLAUDE_CODE_REMOTE=true`, so a gate write is denied where a local session would be asked.
- The replay does not reproduce the files and branches of each moment. A call allowed in the replay may have been refused with the right file present.

Beside this file are the scripts `replay.py`, `summary.py`, `claims.py` and `claims2.py`. The other scripts, the raw results and the `.pkl` inputs (unredacted transcript text) are not included.
