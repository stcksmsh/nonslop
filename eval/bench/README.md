# Claude Code setups on SlopCodeBench

> **Covers:** `eval/bench/`: seven Claude Code setups compared on SlopCodeBench, pins, commands, evidence and limits. **Read when:** running or changing the benchmark, or reading its numbers.

[SlopCodeBench](https://arxiv.org/abs/2603.24755) gives an agent one problem in
several checkpoints. Each checkpoint is a new session in a new container, and only
the working directory carries over. It scores hidden tests, verbosity and
structural erosion. These files run it once per setup, seven setups in all:

| Arm | What differs |
|---|---|
| `plain` | nothing |
| `nonslop` | the plugin, a git repository with a local `origin`, `nonslop init`, one work branch per checkpoint |
| `ponytail` | the plugin |
| `caveman` | the plugin, with `CAVEMAN_DEFAULT_MODE=caveman`: under `claude -p` it otherwise loads no rules |
| `md-handover` | a short `CLAUDE.md` of rules and a `HANDOVER.md`, read first and updated last |
| `rules-only` | as `nonslop`, with the plugin's hooks cut down to the ones that inject the rules |
| `style-only` | a plugin with one `SessionStart` hook that prints the Style block of nonslop's rules |

Model, effort, base prompt, Claude Code version, tools, limits and image are the
same: `run.py --check` fails when an arm is missing or differs in anything but
`binary`, which only picks the setup (`image/claude-arm`). Web tools are off for
all. No file the agent can see names the benchmark (`--check` and `--setup` look),
and the hidden tests are never in the agent's container. The runner's retries are
off (`max_retries: 0`): its default would run a checkpoint that failed or timed out
twice more and record only the last cost.

## The rules-only arm

It tells whether a `nonslop` result comes from the written rules or from the hooks
that enforce them. `--setup` copies the exported plugin, from the same commit, and
cuts its `hooks/hooks.json` down to the `session_start.py` entries of `SessionStart`
and `SubagentStart`. Every other hook goes, new kinds included, and so do the
`session_start.py` entries that run after tools and prompts, at `SubagentStop` or on
a resumed session: they print nothing when `SessionStart` already ran. `--setup` fails if no
`SessionStart` entry is left. The workspace is prepared as for `nonslop`, and no
hook can deny or block.

- **Against `nonslop`** it shows what the other hooks add here: the PreToolUse
  guards, the per-edit warnings, the context budget and compaction hooks, and the
  finish checks: in `nonslop` the slop check can block the main session when it
  stops (see below) and a `nonslop:builder` at its hand-back or stop. `rules-only`
  has no such hook.
- **Against `plain`** it shows the whole setup without those hooks, not the rules
  text alone: the git repository and work branch, `nonslop init`'s files, the
  plugin's skills, agents and CLI come with it. `init` writes permission deny rules
  (force push, `rm -rf` and others) to `.claude/settings.json`, and Claude Code
  applies them in this arm and in `nonslop`.
- The rules text is unchanged, so it still announces hooks that do not run. The
  agent may behave as if they did.

It is for the main run and is not part of the approved pilot.

## The style-only arm

It tells how much of a `nonslop` result, its lower verbosity in particular, the
Style text alone gives. `--setup` takes the block from the exported plugin's
`rules/core.md`, the same commit as `nonslop`: from the `**Style**` line to the
next bold heading or the end of the file. `--setup` fails if there is no such
block. The derived plugin is that text and one `SessionStart` hook that prints it:
no other hook, skill, agent or command. The workspace is prepared as for `plain`.

- **Against `plain`** the only difference is the text (and the plugin that carries
  it), so it shows what the Style block does when added by itself.
- **Against `nonslop`** it shows whether the text alone reaches the same scores. A
  gap cannot be put down to one part: the other rule blocks, the hooks, the git
  workspace, `nonslop init`'s files, the skills and agents all differ at once. Nor
  do parts have to add up, since the text may act differently beside the others.
- The block is taken whole, so it keeps lines about tests, commits and attribution.
  The arm does not say which line of it matters.
- The text is that of the image's nonslop commit (see Pins); another commit can have
  another Style block.

`probe.py` has not yet been run for this arm inside the image, so the evidence
below does not cover it. It is for the main run and is not part of the approved
pilot.

## Pins

The commits are in `pins.json`. Nothing from these repositories is copied here.

| Part | Commit or version | Licence (its `LICENSE` file) |
|---|---|---|
| [runner](https://github.com/SprocketLab/slop-code-bench) | `de70a479` | MIT |
| [problems](https://github.com/gabeorlanski/scb-problems) | `9cd9ca3a` | Apache-2.0 (its README badge says MIT) |
| [ponytail](https://github.com/DietrichGebert/ponytail) | `c0184881` | MIT |
| [caveman](https://github.com/JuliusBrussee/caveman) | `c5fea1e0` | Apache-2.0 |
| nonslop | `716904c` (0.2.118), or `--nonslop-ref` | this repository |
| Claude Code | 2.1.354 | |

Each problem's `config.yaml` holds a canary string. Never add problem files,
specs or tests to this repository.

## Run it

Needs Docker on Linux, Python 3.12+, `uv` and git. The runner is not patched.

```sh
python3 eval/bench/run.py --setup     # clone the pins into .claude/tmp/bench, build the image
python3 eval/bench/run.py --check
python3 eval/bench/probe.py           # no model: each setup loads inside the image
python3 eval/bench/run.py --stub --problems dag_execution --out .claude/tmp/bench/dry
```

The image records the nonslop commit, each result directory gets it in
`nonslop_commit`, and `run.py` refuses an `--out` that holds another commit's
results.

`--work DIR` moves the clones and results. The image is
`slop-code:claude_code-2.1.354-python3.12`, 7.48 GB, of which 4.36 GB is
the runner's base image. `--setup` again after changing `image/` or the nonslop
ref.

### The paid pilot

The approved pilot is one problem, `plain` against `nonslop`, six sessions, capped
at 15 USD. A paid run needs both `--max-cost-usd` and `--max-session-usd`. Put the key in the environment variable `ANTHROPIC_API_KEY`, and fill in
the four prices in USD per million tokens from Anthropic's pricing page. A paid run
must name `--out`, because the default directory is scratch.

```sh
read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
python3 eval/bench/run.py --arms plain,nonslop --problems dag_execution \
  --max-cost-usd 15 --max-session-usd 2.5 \
  --price INPUT,OUTPUT,CACHE_READ,CACHE_WRITE --out "$HOME/scb-results"
python3 eval/bench/snapshot_check.py "$HOME/scb-results"
```

**The key.** `run.py` writes it to no file, but the runner passes it on the
`docker exec` command line, where other users of the machine can see it, and the
agent has it in its environment and can print it into `stdout.jsonl`. After each
paid run `run.py` searches that problem's results for the key and stops, naming the
file, if it is there. Rotate the key then.

**Price entry.** The pinned runner has **none for `claude-sonnet-5-6`** (its
`configs/models/` stops at `sonnet-5`), so `run.py` writes one from `--price`. Its
fourth number is the 5 minute cache write. `2,10,0.10,2.5` reproduces Claude
Code's own totals for this model. The cost counted per checkpoint is the higher of
two figures: the runner's, which is Claude Code's `total_cost_usd` when it reported
one, and the price of the transcripts under `agent/workspace/projects/`, subagents
included, each message id once, all at `--price` whatever the model. The second
matters when a session ends without a total (the time limit), or reports one, keeps
working and is then killed. A 1 hour cache write is priced at twice the input
price. The stream's token counts alone are not trusted: its output counts are
placeholders. A request still unanswered when the session was
killed is in no transcript, so such a figure can be slightly low. With neither a
reported total nor a transcript with usage, the spend is unknown and `run.py`
stops, on this run and on every later one over the same `--out`, until you move
that attempt directory out and lower the cap by what the Anthropic console shows.

**Cost cap.** Two options:

- `--max-session-usd` goes to every session of every arm, unchanged, as Claude
  Code's `--max-budget-usd`. A session it ends is recorded with its cost, reported
  as ended by the session budget, and its problem and arm are not marked done. The
  others go on, and `run.py` exits non-zero.
- `--max-cost-usd` is split evenly over the arms named in the call. What is left
  for a problem and arm is the smaller of the arm's share minus what that arm has
  recorded under `--out`, and the whole cap minus everything recorded there,
  earlier invocations included.

A problem and arm start only when at least one session budget is left, and the
runner is told to start no further checkpoint once it has spent what is left minus
one session budget. So a session that starts has a full budget of room, and an arm
that used up its share is skipped with a message while the others go on. A
`--max-session-usd` above an arm's share is refused. A problem cut short this way
is not marked done, so choose caps that leave room for all checkpoints.

**The cap is not exact**, in two ways.

- Claude Code 2.1.354 stops a session after the request that crosses its budget. In
  stub runs, with one request at a time at 0.003 USD each, budgets of 0.001, 0.005
  and 0.01 ended at 0.003, 0.006 and 0.012: above by less than one request. With
  subagents or background work, several requests can be in flight when the budget
  is crossed, and each can add to the overshoot; this was not measured. The session
  ends with result subtype `error_max_budget_usd`, a `total_cost_usd` and exit
  code 1.
- If Claude Code dies with no time limit (out of memory, say), with no result event
  or after a successful one, the pinned runner goes by its own figure from the
  stream, which is too low, and starts the next checkpoint. The total can pass the
  cap by the difference. The next problem and arm do see the transcript's figure.

One request at the model's limits, 1,000,000 tokens of context all written to the 5
minute cache and 128,000 tokens of output, is 3.78 USD at `2,10,0.10,2.5`. This is
calculated, not measured. Set `--max-cost-usd` below the money you have by 3.78 USD
for each problem and arm still to run, counting every repeat: 7.56 USD for the
pilot. That margin allows for one request in flight, so it is no bound for an arm
with subagents.

**Stopping half way.** Run the same command again. A problem and arm whose
checkpoints all ran has a `done` file and is not run or paid for again. Any other
one **starts again at checkpoint 1 and is paid again**: the runner resumes from
snapshots, which leave out git history and `HANDOVER.md`. Delete a `done` file to
repeat that pair.

**Failed and stuck sessions.** Claude Code 2.1.354 ends a session after a Stop hook
has blocked it 8 times in a row. A checkpoint is limited to 200 turns and 3600 s. A
problem that ends in state `error` is not marked done and `run.py` exits non-zero,
saying so when the time limit ended a session. If the model had answered (a limit), it goes on with the next one; if nothing came
back (a rejected key, an outage), it stops there.

### Results

Per checkpoint, under `results/<arm>/<problem>/attempt-N/`:
`checkpoint_results.jsonl` has the test pass rates, `verbosity`, `erosion`,
`cost` and `duration`.

## Setup files and the scores

`environment.json` is the runner's `docker-python3.12-uv` environment with
`.git/`, `.nonslop.toml`, `CLAUDE.md`, `HANDOVER.md`, `.gitignore` and `.claude/`
added to the snapshot ignore list. They stay in the workspace between checkpoints
and never enter a snapshot, which is what tests and quality metrics read. The
metrics also read Python only, and no setup file is Python.
`snapshot_check.py <results>` fails when a finished run has one in a snapshot.

## Evidence

From a stub run of `dag_execution` and from `probe.py`, both inside the image.

Command: `python3 eval/bench/probe.py` (two sessions per arm on one workspace;
Claude Code's built-in `cc-plugin-*` entries left out):

```text
plain session 1: exit 0, plugins [], hooks [], turns 6
nonslop session 1: exit 0, plugins ['nonslop'], hooks ['PostToolBatch', 'PostToolUse', 'PreToolUse', 'SessionStart', 'Stop', 'UserPromptSubmit'], turns 6
  SessionStart exit 0: # nonslop ## Rules for every agent in a project wired to nonslop ...
nonslop session 2: exit 0, plugins ['nonslop'], hooks [the same six], turns 6
  history after session 2: 224d1dd Add the canned step; 0125aed Add the canned step; 20c6cd4 Add project wiring
ponytail session 1: exit 0, plugins ['ponytail'], hooks ['SessionStart', 'UserPromptSubmit'], turns 6
  SessionStart exit 0: PONYTAIL MODE ACTIVE — level: full # Ponytail ...
caveman session 1: exit 0, plugins ['caveman'], hooks ['SessionStart', 'UserPromptSubmit'], turns 6
  SessionStart exit 0: CAVEMAN MODE ACTIVE — mode: caveman # caveman ...
md-handover session 1: exit 0, plugins [], hooks [], turns 6
rules-only session 1: exit 0, plugins ['nonslop'], hooks ['SessionStart'], turns 6
  SessionStart exit 0: # nonslop ## Rules for every agent in a project wired to nonslop ...
rules-only session 2: exit 0, plugins ['nonslop'], hooks ['SessionStart'], turns 6
  SessionStart exit 0: # nonslop ## Rules for every agent in a project wired to nonslop ...
  history after session 2: bac243c Add the canned step; 42475ea Add the canned step; 7309afd Add project wiring
ok: every setup loaded
```

The same command with `--without-plugins` (an empty `/opt/plugins`) exits 1:

```text
nonslop session 1: plugin not loaded
nonslop session 1: no Stop hook ran
rules-only session 1: its rules were not loaded
rules-only session 1: plugin not loaded
ponytail session 1: did not finish: plugin missing: /opt/plugins/ponytail
caveman session 1: did not finish: plugin missing: /opt/plugins/caveman
```

Through the runner, `run.py --stub --problems dag_execution` (all five arms
finished; canned code, so every test fails and verbosity and erosion are 0):

```text
plain   checkpoint_1 ran tests 0/33 verbosity 0.0 erosion 0.0 cost 0.018 duration 2.4
plain   checkpoint_2 ran tests 0/41 verbosity 0.0 erosion 0.0 cost 0.018 duration 0.5
plain   checkpoint_3 ran tests 0/51 verbosity 0.0 erosion 0.0 cost 0.018 duration 0.4
nonslop checkpoint_1 ran tests 0/33 verbosity 0.0 erosion 0.0 cost 0.018 duration 9.0
nonslop checkpoint_2 ran tests 0/41 verbosity 0.0 erosion 0.0 cost 0.018 duration 4.7
nonslop checkpoint_3 ran tests 0/51 verbosity 0.0 erosion 0.0 cost 0.018 duration 5.5
```

The same command with `--arms rules-only`, run later:

```text
rules-only checkpoint_1 ran tests 0/33 verbosity 0.0 erosion 0.0 cost 0.018 duration 4.2
rules-only checkpoint_2 ran tests 0/41 verbosity 0.0 erosion 0.0 cost 0.018 duration 1.5
rules-only checkpoint_3 ran tests 0/51 verbosity 0.0 erosion 0.0 cost 0.018 duration 2.1
```

`snapshot_check.py` on a stub run:

```text
ok: 3 snapshots, no setup file in any
```

In a `rules-only` container, a canned `git clean -n` came back as "Permission to
use Bash with command git clean -n has been denied.": the deny rules from `init`.

Also seen on stub runs through the runner:

- `--arms plain --max-cost-usd 0.05` without a session budget (possible only with
  `--stub`): the third checkpoint crossed the cap, the
  runner reported `hit_rate_limited` with all three `ran`, and the pair was marked
  done. At `0.03` it reported `checkpoint_3: skipped`.
- A 25 s limit with a stub that waits 8 s per answer: `checkpoint_1: error`,
  reported as the time limit, not marked done. No `total_cost_usd`; the four
  answers in the transcript make 0.0044 at the stub price, where the runner's own
  figure from the stream was 0.0033.
- `--arms plain,nonslop --max-cost-usd 0.05 --max-session-usd 0.005`: each arm's
  first session ended on the session budget at 0.006, 0.012 recorded in all.
- `--arms plain,nonslop --max-cost-usd 0.08 --max-session-usd 0.02`: each arm ran
  two checkpoints of 0.018 and was cut short, 0.072 recorded in all.
- A stub that answers 401: Claude Code retries for about four minutes, then
  `run.py` stops before the next arm with "nothing came back from the model".

## What this does not measure

- nonslop's coordinator, reviewer, pull request and CI workflow.
- nonslop's slice checks. No coordinator writes a slice record, so the main session
  gets the plain-session checks instead: the slop check at Stop judges the files it
  changed and can block it once per set of findings. The project gates do not run:
  `[done].run` stays empty, as `nonslop init` writes it. Also active in the `nonslop`
  arm: the session-start rules, the PreToolUse guards and the advisory per-edit
  warnings. `pr` is removed from `[done].require`, since there is no pull request host.
- Languages other than Python.
- Anything a person does between sessions.
- Isolation between setups: every container holds all three plugins, the
  rules-only and style-only copies and the wrapper, and has network access and Bash, so an agent could fetch the public
  problems repository. Check the streams before trusting a surprising score.
- One run of one problem is a pilot, not a result: use more problems and repeat
  runs before claiming a difference.

## Checkpoints per problem

In the pinned problems, 36 in all:

cfgpipe 6, circuit_eval 8, code_search 5, dag_execution 3, database_migration 5,
datagate 7, dynamic_buffer 4, dynamic_config_service_api 4, env_manager 5,
etl_pipeline 5, eve_industry 6, eve_jump_planner 3, eve_market_tools 4,
eve_route_planner 3, execution_server 6, file_backup 4, file_merger 4,
file_query_tool 5, forge 8, l2m 5, layered_config_synthesizer 4, log_query 5,
meshctl 8, metric_transform_lang 5, migrate_configs 5, mocked_http 8, mvvault 6,
pwd_manager 5, recli 8, rejector 5, sheeteval 7, sith 6, test_translator 8,
textdrop 6, trajectory_api 5, xjq 5.

## Checks on these files

`python3 eval/bench/test_bench.py`: the session budget and cost cap, spend accounting, resume, error
handling and the fairness rules, against a fake runner; the rules-only hooks, the
style-only plugin and setup, and the snapshot ignore list, from the files. No Docker.
