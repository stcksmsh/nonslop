# `nonslop run`: from a request to a reviewed branch

> **Covers:** `nonslop run`: what it does with a request, its commands and options, its questions, budget and resume, where it keeps its records, its limits, and `nonslop run replay`, which measures setups on a repository's own merged changes. **Read when:** you want a change made without steering a coordinator session, a run stopped or asks you something, you want to compare the cost of setups, or you change plugin/tools/run.

You say what you want changed. An ordinary program plans the work, has it written, checks it, has it reviewed and leaves a branch that is ready to merge. A model is asked only where a decision or code is needed: the plan, the edits and the review. The rest (worktrees, picking the files a worker needs, running your tests, sending back what failed, counting tries, records) is done by the program and costs nothing.

It works in any git repository with at least one commit and a test command. It needs no nonslop config, no GitHub and no account besides your Claude Code login.

## First run

In your repository:

```sh
nonslop run "add a shout function that returns its text in capitals"
```

It prints each step as it happens and ends with the branch, what the review said, the command that shows the change, the command that merges it, and the cost. Your checkout is not touched: the work happens in worktrees of its own under `.claude/worktrees`, which are removed afterwards. Nothing is pushed or merged unless you ask for it.

`nonslop` is on PATH inside Claude Code. For your own shell, use the function in the [quickstart](../how-to/quickstart.md#1-install).

## What to give it

| Command | Request |
|---|---|
| `nonslop run "<text>"` | your own words |
| `nonslop run 12`, `nonslop run "#12"` or an issue's link | a GitHub issue with the comments of the project's own people (takes `gh`) |
| `nonslop run notes.md`, `nonslop run -` | a file, or standard input |
| `nonslop run --list todo.md` | one request per line; `#12` on a line is an issue |

A file in the form of a slice brief is used as the plan, without asking a model for one. An issue written by someone who does not belong to the project is only worked on after you say yes. So is every issue of another repository: its comments are not read, and it is never closed.

What the model writes cannot close an issue or call anybody on GitHub: phrases such as `Fixes #5` and `@name` are taken apart in titles, bodies and commit messages. Only the issue you started the run from is closed by its pull request.

## Options

| Option | Meaning |
|---|---|
| `--check CMD` | a command every change has to pass; may be repeated. In a repository without nonslop config it takes the place of the test command that was found; in one with config it is added to the project's own checks and never replaces one |
| `--budget USD` | the most the whole run may cost, by the prices the model program reports (default 10) |
| `--base BRANCH` | the branch to build on; default: the main branch |
| `--pr` | push each finished change, open a pull request and wait for its CI |
| `--merge` | merge each finished change: through its pull request once CI passed, or into the local main branch when the repository has no remote. With an origin it never merges only on your machine: a base that is not on origin as it is here has to be pushed first. Where the project says `[merge] coordinator` as anything but `"auto"`, only you can give it, in your own terminal |
| `--model [ROLE=]NAME` | the model for every role, or for `planner`, `builder`, `strong` (the builder after two failures) or `reviewer` |
| `--resume [RUN]` | go on with a run that stopped; the latest when none is named |
| `--answer TEXT` | answer the question a run waits on: an option's number, its text or your own words |
| `--about NAME` | which question `--answer` is for, when there are several |
| `--status` | the last runs and what they wait for |
| `--json` | the result as JSON on standard output; progress goes to standard error |

Exit codes: 0 every change is ready, 1 it stopped or waits for you, 2 the command was not understood.

## What happens

1. **Look.** The base branch is checked out on its own and your checks run on it, so that a failure that was there before is known.
2. **Plan.** The planner gets the request, the list of files and the most likely ones, and answers with one or more changes: files, and what must be true when it is done. Changes that depend on each other wait for the earlier one to be merged.
3. **Build.** The builder gets the brief, the files it needs with their tests and the project's conventions. It can only read and edit files; the program commits. Edits outside the plan are put back unless the builder gives a reason, and files that may hold secrets are always put back.
4. **Check.** Your checks, the slop checks and the scope check run in a clean worktree with the latest base merged in. A failure goes back to the builder, only the failing part. After two failures the next tries get a fuller context, more turns and the `strong` model. After four the run asks you.
5. **Review.** A reviewer that has not seen the work done reads the diff against the brief. Anything that must be fixed goes back to a builder, and what changed is reviewed again. Every item of the brief needs a result, and the program derives the verdict from the findings.
6. **Ready.** The branch is yours to look at and merge.

In a repository with `.nonslop.toml` the checks, branch names, limits and merge policy are the ones set there, read from the default branch, and the slices show up in `nonslop slice status`.

Without config the test command is found in the repository's files: a Makefile's `test` target, `package.json`, Cargo, Go, Maven or Gradle, pytest or unittest. If none is found, name one with `--check`.

## When it stops

A run asks you when the decision is yours: the request can be read in two ways, a change edits files that decide what is checked (lint, test or CI configuration), four tries failed, or the reviewer keeps finding something. The question comes with the command that answers it. At a terminal you can answer right away. `stop` ends the change and keeps what was written: on its branch, or in the worktree it names when the last edits are not committed.

It also stops when the budget is used up, or when the model cannot be asked (not logged in, usage limit). What was done is kept.

After any stop, a crash or a closed laptop, `nonslop run --resume` goes on from the last finished step. A model call that was cut off is made again; its price is not known, so it is counted at the most it could have cost.

## Cost and records

The last line of a run gives the cost by role. `nonslop run --json` and `nonslop run --status --json` also give it by change, with calls and turns; failed tries are included. A call that ends without a price (it failed, was killed or ran out of time) is counted at its cap, and the sum then says "at most". With a subscription the sums are what the model program reports, not what you are billed.

Records are kept in `.claude/tmp/nonslop/run/<run>/` in the main checkout: `state.json` (the whole run) and `calls.jsonl` (one line when a call starts, one when it ends). `git status` does not show them.

## Limits

- Your checks run the new code on your machine, as they do when you run them yourself. Use it on repositories you trust.
- A budget is kept by giving each call at most half of what is left, or $1 if that is more and still there. A call can pass its cap a little, because the model program looks at it between turns.
- A run works on one change at a time.
- `--pr` and `--merge` with an origin need GitHub and `gh`.
- A repository with no test command and no `--check` is refused: nothing could show that a change is right.
- On Windows two processes on the same run are not kept apart.

## Replay: what does an accepted change cost?

`nonslop run replay` turns a repository's own merged changes into tasks and tries setups on them. A task is the commit before the change, what was asked for, and the tests the change brought as hidden tests. An attempt is accepted when the hidden tests pass on it.

```sh
nonslop run replay build --list
nonslop run replay build --out ~/replay/tasks --key ~/replay-key
nonslop run replay run ~/replay/tasks --setup run --setup plain
nonslop run replay run ~/replay/tasks --setup run --setup plain --spend 50
nonslop run replay score ~/replay/tasks
```

- `build --list` only shows which changes would do. `build` runs the tests of each in a sandbox before and after the change (without a sandbox it refuses) and keeps those that fail before and pass after. It can be stopped and started again.
- The request is the issue that the pull request closes, as far as its text is known to be older than the work (the first commit or the opening of the pull request, whichever came first). Comments written or edited later are left out, and so is a change whose issue was. `build` says how many of each. With `--own-text` a change without such an issue is kept, with the text of the change itself as its request; that text is written after the work and may tell how it was done.
- The newest third is put away: encrypted, with the hash of its content written down, and the key goes to a place of its own. Give the key to nobody who tunes a setup. `replay run --sealed --key FILE` uses those tasks, and the score says how often they were opened.
- `replay run` without `--spend` only shows the most it could cost. With it, it stops before all attempts ever made in that folder together could pass the sum.
- Setups: `run` (this command), `plain` (one agent, no plugin), `workflow` (the coordinator skill, for tasks whose repository has `.nonslop.toml`) and `name=command` for your own. A command of your own runs in the task's checkout with `REPLAY_REQUEST` and `REPLAY_BUDGET` set, and may print `{"cost_usd": 1.25}` as its last line; without that it is counted at the most it was allowed. It finds the tasks' folder and the source repository empty, so it cannot use a file from there. `run` is not tried on tasks whose project leaves merging to its owner.
- `score` gives, per setup and models, the accepted changes and the dollars per accepted change with failed attempts included. Open and sealed tasks are kept apart.

What a replay cannot tell:

- On Linux the agents see the tasks' folder, the source repository and its worktrees as empty, and no other programs. Where that cannot be done (macOS, Windows, a system without user namespaces) `replay run` says so, and the score counts the attempts that could have read the answers.
- Even on Linux it is no seal against an agent that looks for the answers. Other copies on the machine stay readable, the model program's own records of earlier sessions among them, and the checks that `run` starts itself, which run tests an agent wrote, are not shut off this way.
- A model may remember a public repository's fixes. Changes made after the model's training are the cleanest test.
- An attempt gets no GitHub login and a copy that ends at the starting commit, but the network stays open, because the model needs it: an agent with a shell can fetch a public repository.
- Hidden tests may ask for a name the request does not mention, which fails a good change. Work done before the first commit cannot be seen, so an issue edited in that time counts as older. With `--own-text` a request can say more than the first one did.
- For pull requests merged by rebase only the last commit counts.
- Whether an accepted change needed a fix later is not measured. An attempt that was killed is counted at the most it could have cost.
- `--prepare` has to leave what it installs inside the project folder.
- A shallow clone holds only its latest changes; the list says so.
