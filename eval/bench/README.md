> **Covers:** `eval/bench/`: five Claude Code setups compared on SlopCodeBench, pins, commands, evidence and limits. **Read when:** running or changing the benchmark, or reading its numbers.

# Claude Code setups on SlopCodeBench

[SlopCodeBench](https://arxiv.org/abs/2603.24755) gives an agent one problem in
several checkpoints. Each checkpoint is a new session in a new container, and only
the working directory carries over. It scores hidden tests, verbosity and
structural erosion. These files run it once per setup:

| Arm | What differs |
|---|---|
| `plain` | nothing |
| `nonslop` | the plugin, a git repository with a local `origin`, `nonslop init`, one work branch per checkpoint |
| `ponytail` | the plugin |
| `caveman` | the plugin, with `CAVEMAN_DEFAULT_MODE=caveman`: under `claude -p` it otherwise loads no rules |
| `md-handover` | a short `CLAUDE.md` of rules and a `HANDOVER.md`, read first and updated last |

Model, effort, base prompt, Claude Code version, tools, limits and image are the
same: `run.py --check` fails when an arm is missing or differs in anything but
`binary`, which only picks the setup (`image/claude-arm`). Web tools are off for
all. No file the agent can see names the benchmark (`--check` and `--setup` look),
and the hidden tests are never in the agent's container.

## Pins

The commits are in `pins.json`. Nothing from these repositories is copied here.

| Part | Commit or version | Licence (its `LICENSE` file) |
|---|---|---|
| [runner](https://github.com/SprocketLab/slop-code-bench) | `de70a479` | MIT |
| [problems](https://github.com/gabeorlanski/scb-problems) | `9cd9ca3a` | Apache-2.0 (its README badge says MIT) |
| [ponytail](https://github.com/DietrichGebert/ponytail) | `c0184881` | MIT |
| [caveman](https://github.com/JuliusBrussee/caveman) | `c5fea1e0` | Apache-2.0 |
| nonslop | `d15560d` (0.2.108), or `--nonslop-ref` | this repository |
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

`--work DIR` moves the clones and results. The image is
`slop-code:claude_code-2.1.354-python3.12`, 7.65 GB, of which 4.36 GB is
the runner's base image. `--setup` again after changing `image/` or the nonslop
ref.

### The paid pilot

Three problems of three checkpoints each, five arms, 45 sessions. Put the key in
the environment variable `ANTHROPIC_API_KEY`; the script writes it to no file.
Fill in the four prices in USD per million tokens from Anthropic's pricing page.
The cap of 50 USD is an example.

```sh
read -rs ANTHROPIC_API_KEY && export ANTHROPIC_API_KEY
python3 eval/bench/run.py --problems dag_execution,eve_jump_planner,eve_route_planner \
  --max-cost-usd 50 --price INPUT,OUTPUT,CACHE_READ,CACHE_WRITE
python3 eval/bench/run.py --check && .claude/tmp/bench/runner/.venv/bin/python \
  eval/bench/quality_check.py .claude/tmp/bench/results
```

**Price entry.** The pinned runner has **none for `claude-sonnet-5-6`** (its
`configs/models/` stops at `sonnet-5`), so `run.py` writes one from `--price`.
The cost recorded per checkpoint is the figure Claude Code reports
(`total_cost_usd`), not one computed from these prices; they serve the runner's
estimates while a session is running.

**Cost cap.** `--max-cost-usd` counts every recorded checkpoint under `--out`,
earlier invocations included. No checkpoint starts once it is reached; the one
running can go past it. Problems are the outer loop, so a cap stops all arms at
about the same place. A session killed before the runner records it is not
counted.

**Stopping half way.** Run the same command again. A finished problem and arm has
a `done` file and is not run or paid for again. A partly finished one **starts
again at checkpoint 1 and is paid again**: the runner resumes from snapshots,
which leave out git history and `HANDOVER.md`. Delete a `done` file to repeat
that pair.

**Stuck sessions.** Claude Code 2.1.354 ends a session after a Stop hook has
blocked it 8 times in a row. A checkpoint is limited to 200 turns and 3600 s; a
checkpoint that hits the limit is recorded as an error, the runner ends that
problem for that arm, and `run.py` goes on with the next one.

### Results

Per checkpoint, under `results/<arm>/<problem>/attempt-N/`:
`checkpoint_results.jsonl` has the test pass rates, `verbosity`, `erosion`,
`cost` and `duration`.

## Setup files and the scores

`environment.json` is the runner's `docker-python3.12-uv` environment with
`.git/`, `.nonslop.toml`, `CLAUDE.md`, `HANDOVER.md`, `.gitignore` and `.claude/`
added to the snapshot ignore list. They stay in the workspace between checkpoints
and never enter a snapshot, which is what tests and quality metrics read.
`quality_check.py` confirms it on a finished run.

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
ok: every setup loaded
```

The same command with `--without-plugins` (an empty `/opt/plugins`) exits 1:

```text
nonslop session 1: plugin not loaded
nonslop session 1: no Stop hook ran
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

`quality_check.py` on that run printed this form of line for all 15 checkpoints:

```text
nonslop dag_execution checkpoint_3: files ['launch.py', 'requirements.txt'], quality unchanged with setup files added
```

With `--max-cost-usd 0.03 --arms plain,caveman` the plain run ended
`hit_rate_limited` with `checkpoint_3: skipped`, and the caveman arm never
started. With a 20 s limit and a stub that waits 60 s, the run recorded
`checkpoint_1: error`, skipped the other two and exited.

## What this does not measure

- nonslop's coordinator, reviewer, pull request and CI workflow. There is no pull
  request host, and no coordinator writes a slice record, so **nonslop's finish
  check (`done-check`) does not judge the main session**: what is measured is its
  session-start rules, its tool guard and its slop checks.
- Languages other than Python.
- Anything a person does between sessions.
- Three problems with one run each are a pilot, not a result: repeat runs before
  claiming a difference.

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

`python3 eval/bench/test_bench.py`: the cost cap on recorded fake costs, resume,
and the fairness rules. No Docker.
