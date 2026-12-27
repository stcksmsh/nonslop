# nonslop queue

> **Covers:** `nonslop queue`: the merge queue, running only the tests a change can affect, reusing recorded passes, the replay report, the `[queue]` settings and the limits of each. **Read when:** you want to merge several finished branches, have tests left out safely, share passes between machines, or change `plugin/tools/queue/`.

Three things, each usable without the others:

1. **[Merge queue](#merge-queue):** tests finished branches together, finds the one that breaks the group, and gives you one tested commit for the main branch.
2. **[Test choice](#test-choice):** watches what each test uses and leaves out the tests nothing changed for. Anything unknown runs.
3. **[Recorded passes](#recorded-passes):** a test that passed on exactly this code is not run again, also on another machine.

It works in any git repository, without GitHub and without a `.nonslop.toml`. It needs git 2.38 or newer and Python 3.11 or newer.

## Merge queue

```
nonslop queue add fix-login faster-search      # branches; without a name, the one checked out
nonslop queue run --cmd "make test"            # test them together
nonslop queue list                             # what waits, what was set aside and why
nonslop queue remove fix-login
```

`run` merges the waiting changes on top of the main branch, in a worktree of its own, and runs the checks once for all of them. If that passes, they are ready. If it fails, it halves the group until it has the change that breaks it, sets that one aside with the reason and the log, and goes on with the rest. A change in conflict is set aside with the names of the files. If the main branch fails on its own, no change is blamed.

Without `--cmd`, it runs the checks named in `[verify].run` (else `[done].run`) of `.nonslop.toml` **as it is on the main branch**, so a change cannot loosen the checks it is tested with. These always run whole, whatever `[queue]` says.

**`run` does not change the main branch.** It leaves the result on the local branch `nonslop-queue/<main branch>` and prints the command that puts exactly that commit on the main branch. With `--merge` it does that itself, and only then. `--merge` is for the owner: inside a Claude Code session it is refused, and the message has the command to run in your own terminal. Nothing is ever force-pushed. If the main branch moved during the tests, the changes are tested again on top of it, three times at most.

A branch counts as it was when you added it. If it gets new commits, it is set aside until you add it again. A branch that is a nonslop slice must also have what `[merge].require` asks for, apart from CI.

### With GitHub

These use `gh`, which must be signed in.

| Command | What it does |
|---|---|
| `nonslop queue add 12 15` | adds pull requests by number |
| `nonslop queue run --github` | first adds every open pull request that is approved at its newest commit |
| `nonslop queue run --ci` | tests with the repository's CI instead of here: pushes the combination to a branch `nonslop-queue/ci-...`, waits for its checks and deletes the branch |
| `nonslop queue run --merge --method squash` | squashes the pull requests one by one through GitHub, and stops if the main branch then holds anything but the tested files |

- Only approvals by the repository's owner, members and collaborators count, and a standing request for changes by one of them blocks.
- `--ci` needs a workflow that runs on pushes to `nonslop-queue/**`. Without one it says so and stops.
- A main branch that accepts only commits with a passed required check refuses the default `--merge`, unless `--ci` got that check for the commit. A main branch that wants every pull request up to date refuses the second squash of a run; the rest stays in the queue.

This part was tested against a stand-in for `gh`, not against GitHub.

## Test choice

```
export NONSLOP_PASS_KEY=...                    # once, see "The key"
nonslop queue test --tests 'tests/test_*.py' --run 'python3 {test}'
nonslop queue test --plan ...                  # only say what would run, and why
nonslop queue test --full ...                  # leave nothing out
```

The first run runs everything and records what each test file used. Later runs leave out a test only if nothing it used has changed, and every line says why a test ran or was skipped.

To save typing, put this in `.nonslop.toml`:

```toml
[queue]
tests = ["tests/test_*.py"]
run = "python3 {test}"
```

**What is watched:** files opened or only looked for, folders listed, programs started, the repository's git state and settings, and environment variables. A new file in a listed folder, a deleted file and a changed variable all make the test run.

| Machine | How | What it sees |
|---|---|---|
| Linux with `strace` | the system calls of the test and all it starts | any language |
| elsewhere | hooks in every Python process | Python, and plain git commands it starts. A test that starts any other program always runs |

**What always runs:** a test without a recorded pass; one that failed; one that used the network, the state of the machine (free memory, other processes) or something that could not be watched; one that leaves a process behind; one that changes a file of the checkout. The reason is printed.

**The scheduled full run:** `nonslop queue test` leaves nothing out when the last full run is more than `full_every_h` hours old. It happens the next time you run the command; nothing starts it by itself. If a test fails there that would have been left out, the report says `DISAGREEMENT`, and that test always runs from then on (`nonslop queue passes forget <test>` ends that).

### In the gates

The gates use test choice only if `.nonslop.toml` asks for it. **By default they run whole, as before.** To turn it on, add to `[queue]`:

- `select = "first"`: every test still runs, the ones the change can affect first.
- `select = "only"`: the others are left out, except in the scheduled full run.
- `reuse = true`: a test that passed on exactly this code is left out.

`.nonslop.toml` decides whether work passes, so that edit is the owner's. The gate runs whole without a signing key, with `[done.expect]` for that gate, or if it is a heavy build.

### Settings

All under `[queue]`. A wrong value is an error, not a default.

| Key | Default | Meaning |
|---|---|---|
| `tests` | none | test files, or patterns of them |
| `run` | none | how one is run, with `{test}` for its path |
| `gate` | `"tests"` | the `[commands]` entry these files stand for |
| `select` | `"off"` in the gates, `"only"` in `nonslop queue test` | `off`, `first` or `only`, as above |
| `reuse` | `false` in the gates, `true` in `nonslop queue test` | as above |
| `full_every_h` | `24` | hours between full runs with `only` |
| `max_age_h` | `168` | an older pass never counts |
| `timeout_s` | `600` | seconds one test file may take |
| `jobs` | one per CPU | how many run at once |
| `env` | all | the only variables tests get, besides `PATH` and `HOME`. Use it when a variable that changes often makes everything run |
| `set_env` | none | variables to set; `{tmp}` and `{scratch}` become new folders for each test |
| `trust` | none | addresses and live files a test may use and still be recorded. **You** answer for them |
| `depends` | none | patterns of what the tests use, for tests that cannot be watched. **You** answer for the list being complete |
| `branch_prefix` | `"nonslop-queue/"` | where the merge queue makes its branches |

## Recorded passes

A pass counts only if the code, the command, the programs, the machine's system and the environment are the same, it is not too old, and its signature is right. A record that was edited, renamed, signed with another key or dated in the future is ignored, and the test runs.

```
nonslop queue passes                           # what is recorded
nonslop queue passes export passes.gz          # and `import passes.gz` elsewhere
nonslop queue passes push                      # share through origin (refs/nonslop/passes); `pull` fetches
nonslop queue passes forget tests/test_a.py
```

### The key

Records are signed with a key that you keep in the environment:

1. Make one, once: `openssl rand -hex 32`
2. Put `export NONSLOP_PASS_KEY=<that key>` in your own shell profile. In CI, store it as a secret. To share passes, use the same key on each machine.

Without the key, or with one that is too short, no pass is recorded or counted and everything runs. One line says so.

**Anyone who holds the key can forge a pass.** That includes every program and agent started from a shell that exports it. nonslop never prints or stores the key, and removes it from the environment of the tests and gates it starts. That stops accidents. It does not stop a hostile program that runs as the same user, which can still read your shell profile. Where that matters, let only CI hold the key.

## Is test choice worth it for you?

```
nonslop queue replay --last 60                 # count, from git history; runs nothing
nonslop queue replay --last 60 --sample 3      # also run every test for the newest 3 changes, and compare
```

Run the tests once with `nonslop queue test` first. The count applies what each test uses today to old changes, so it is an estimate; the sample is the check on it.

**In nonslop's own repository it saves little.** Measured on 2026-12-27:

| What | Result |
|---|---|
| merged changes counted | 49 (60 asked for; the clone had no more history) |
| test runs that could have been left out | 516 of 2224 (23%) |
| their share of the test time, as recorded under `strace` on a busy machine | 11% |
| changes for which nothing could be left out | 16 of 49 |
| changes really run, with the 28 quickest test files only | 3, together 76 test runs |
| predicted to pass in those | 17, 0 and 0 |
| of these predictions, wrong | none |

Three changes are far too few to show that the choice is never wrong. Most tests here start the whole command line program, so most changes touch something they use, and several of the slowest read the git state or leave processes behind. A project whose tests each use a small part of the code can gain more; the replay tells you.

## Limits

- **The clock is not watched.** A test that fails on some dates can be left out until its pass is too old or the next full run.
- **Listing a folder is coarse.** A test that lists a folder runs again when any file is added to or removed from it. Python lists every folder it imports from, so with tests that import from their own folder, a new test file makes all of them run.
- **Watching costs time.** Four test files of this repository took between 1.5 and 2.7 times as long under `strace`. A test that fails while watched is run again without it, and only that result counts.
- **Passes are recorded at the end of a run.** An interrupted run records none, and neither does one during which files in the checkout changed.
- One `nonslop queue run` at a time in a repository. Windows has no such lock.

## Exit codes

0 fine; 1 a test failed, a change was set aside or something stopped the command; 2 a command or setting that makes no sense; 130 interrupted. `--json` gives the answer of `list`, `run`, `test`, `replay` and `passes` for other programs, with progress on stderr.
