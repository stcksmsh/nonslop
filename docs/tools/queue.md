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

`run` merges the waiting changes on top of the main branch, in a worktree of its own, and runs the checks once for all of them. If that passes, they are ready. If it fails, it halves the group until it has the change that breaks it, sets that one aside with the reason and the log, and goes on with the rest. A change in conflict is set aside with the names of the files.

A change is blamed only after two more tests: the main branch must pass without it, and the same commit must fail a second time. If that second try passes, the change is reported as `flaky, not decided`. It is not merged, and stays in the queue for the next run. If the main branch fails on its own, no change is blamed.

The worktrees are in a private folder outside the checkout (`nonslop-queue-...` in the temporary folder), so a test cannot find the checkout's own `node_modules` in a folder above it.

Without `--cmd`, it runs the checks named in `[verify].run` (else `[done].run`) of `.nonslop.toml` **as it is on the main branch**, so a change cannot loosen the checks it is tested with. These always run whole, whatever `[queue]` says.

**`run` does not change the main branch.** It leaves the result on the local branch `nonslop-queue/<main branch>` and prints the command that puts exactly that commit on the main branch. With `--merge` it does that itself, and only then. `--merge` is for the owner: inside a Claude Code session it is refused, and the message has the command to run in your own terminal. Nothing is ever force-pushed.

**What reaches the main branch is the very commit that was tested**, with `--method merge` (a merge commit for each change) and with `--method squash` (one commit for each change, which keeps the author of its newest commit). Right before it moves the main branch, `run` looks at everything once more: the main branch has not moved, and each change is still in the queue, has the same newest commit and is still allowed in. If something is different, it starts again with what is left, three times at most.

**What `--merge` being the owner's does and does not stop.** The refusal looks at one environment variable, `CLAUDECODE`, which Claude Code sets in the commands it runs. That stops an agent that types the command. It does not stop one that removes the variable or writes a script to do so, and other tools do not set it. Nothing here asks who you are. For a real barrier, use what the server enforces: a rule for the main branch on GitHub, and credentials that agents do not have.

The result branch belongs to the queue. If it holds a commit that the queue did not put there, `run` stops, leaves it as it is and prints the command that keeps it under another name.

**The rules come from the main branch, never from the checkout.** The checks, `[merge].require` and the test choice are read from the `.nonslop.toml` committed on the main branch, on `origin` when there is one. Deleting or loosening the file in the checkout, or in a waiting branch, changes nothing. If it cannot be read there, nothing is merged. If the main branch has none, `run` needs `--cmd`.

A branch counts as it was when you added it. If it gets new commits or is deleted, it is set aside until you add it again. A change added with `--base next` is only merged into `next`. A branch that is a nonslop slice must also have what `[merge].require` asks for, apart from CI.

### With GitHub

These use `gh`, which must be signed in.

| Command | What it does |
|---|---|
| `nonslop queue add 12 15` | adds pull requests by number |
| `nonslop queue run --github` | first adds every open pull request that is approved at its newest commit |
| `nonslop queue run --ci` | tests with the repository's CI instead of here: pushes the combination to a branch `nonslop-queue/ci-...`, waits for its checks and deletes the branch |
| `nonslop queue run --merge` | pushes the tested commit to the main branch, in one push for all changes. It does not use GitHub's merge button |

- With `--merge`, a pull request must be approved at its newest commit. Only approvals by the repository's owner, members and collaborators count, and a standing request for changes by one of them blocks. The approval, the request for changes, the draft state, the target branch and the newest commit are asked of GitHub at the start and again right before the push. In the moment between that answer and the push, something can still change.
- If you work alone, nobody can approve your own pull request. Add its branch by name instead: that is your own word for it.
- After a squash, GitHub cannot tell that the pull requests are in and shows them as open. `run` prints the commands that close them.
- `--ci` needs a workflow that runs on pushes to `nonslop-queue/**`. Without one it says so and stops. A change to `.github/` or `.nonslop.toml` is set aside, because it would decide how it is tested. A branch can still change a script that your workflow calls: look at those in the review.
- A main branch that accepts only commits with a passed required check refuses the default `--merge`, unless `--ci` got that check for the commit. One that accepts changes only through a pull request refuses the push altogether. Then nothing is merged, and everything stays in the queue.

This part was tested against a stand-in for `gh`, not against GitHub.

## Test choice

```
# with NONSLOP_PASS_KEY, see "The key"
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

**What always runs:** a test without a recorded pass; one that failed; one that talked to any program it did not start (network, sockets, shared memory, signals); one that asked about the machine (free memory, other processes); one that did something that cannot be watched (`io_uring`, for example); one that leaves a process behind; one that changes a file of the checkout. A test that reads the git state runs whenever anything in it is different, a merge under way included. The reason is printed.

**A failure is a failure.** A test runs once. One that fails is never tried again to see whether it passes.

**The scheduled full run:** `nonslop queue test` leaves nothing out, recorded passes included, when the last full run is more than `full_every_h` hours old. It happens the next time you run the command; nothing starts it by itself. If a test fails there that would have been left out, the report says `DISAGREEMENT`, and that test always runs from then on (`nonslop queue passes forget <test>` ends that).

### In the gates

The gates use test choice only if `.nonslop.toml` asks for it. **By default they run whole, as before.** To turn it on, add to `[queue]`:

- `select = "first"`: every test still runs, the ones the change can affect first.
- `select = "only"`: the others are left out, except in the scheduled full run.
- `reuse = true`: a test that passed on exactly this code is left out.

**The project's own test command stays the measure.** `[queue].tests` could name fewer tests than `[commands].tests` runs, and that must not go unnoticed. So the gate runs the whole command, watched, when it has no record of it, when that is older than `full_every_h`, and when the command, its environment, the settings or the machine changed. Between those runs the single test files stand in for it only if both are true:

- every file of the repository that the whole command used is used by one of the test files too, or is named in `[queue].trust`;
- no file has appeared since that the command would find, other than a test file that `[queue].tests` names.

Else the whole command runs, and one line names the file in the way. A script that only starts the tests, such as `tests/run_all.py`, is such a file: name it in `trust`, and the command runs whole when it changes. With `select = "first"` the gate always runs whole.

`.nonslop.toml` decides whether work passes, so that edit is the owner's. The gate uses `[queue]` only if it says the same as on the main branch, so a branch that adds or changes it is tested whole until it is merged. The gate does not fetch: it goes by the `origin` branch this clone knows, and CI must have fetched it. It also runs whole without a signing key, with `[done.expect]` for that gate, or if it is a heavy build. `nonslop queue test`, which decides nothing, goes by the checkout's settings.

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
| `trust` | none | addresses and live files a test may use and still be recorded, and `"free-memory"`, `"free-space"`, `"host-name"`, `"network-interfaces"`. **You** answer for them |
| `depends` | none | patterns of what the tests use, for tests that cannot be watched. **You** answer for the list being complete |
| `branch_prefix` | `"nonslop-queue/"` | where the merge queue makes its branches |

## Recorded passes

A pass counts only if the code, the command, the programs, the machine's system, the environment and the `[queue]` settings that change what a pass means (`trust` and `depends`, for example) are the same, it is not too old, and its signature is right. A record that was edited, renamed, signed with another key or dated in the future is ignored, and the test runs. So is one made by another version of the code that watches the tests.

```
nonslop queue passes                           # what is recorded
nonslop queue passes export passes.gz          # and `import passes.gz` elsewhere
nonslop queue passes push                      # share through origin (refs/nonslop/passes); `pull` fetches
nonslop queue passes forget tests/test_a.py
```

### The key

Records are signed with a key that you keep in the environment:

1. Make one, once: `openssl rand -hex 32`
2. Keep it in a password manager, and give it to the one command that needs it: `NONSLOP_PASS_KEY=$(<print the key>) nonslop queue test`. In CI, store it as a secret. To share passes, use the same key on each machine.

**Do not `export` it.** A test can read the environment of every program that runs as the same user, the shell it was started from included. So before it runs anything, nonslop looks for the key the way a test could. If it finds it, it does not use the key, and names the program that has it.

Without a usable key no pass is recorded or counted, and everything runs. One line says so. The key is not used when:

- it is missing or too short;
- a test could read it from a running program;
- the system lets a test read the memory of the program that started it. That is every system except Linux, so elsewhere no pass is ever signed;
- CI says that it is testing a pull request. Its code could vouch for itself, and the main branch would believe it.

**Anyone who holds the key can forge a pass.** nonslop never prints or stores it, and takes it out of its own environment before it starts a test or a gate. **That is not a wall against hostile code that runs as the same user.** Such code can change your shell profile, or the nonslop files themselves, and wait for the next time you type the key. Do not run code you do not trust with a key at hand: let only CI hold it, for branches you trust.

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

- **The clock is not watched.** Reading the time leaves no trace, so a test that fails on some dates can be left out until its pass is too old or the next full run. The dates of files are not compared either.
- **Listing a folder is coarse.** A test that lists a folder runs again when any file is added to or removed from it. Python lists every folder it imports from, so with tests that import from their own folder, a new test file makes all of them run.
- **Watching costs time.** Four test files of this repository took between 1.5 and 2.7 times as long under `strace`. A test that fails only because it is watched fails. `NONSLOP_WATCH_BACKEND=none` runs every test unwatched, and records nothing.
- **Passes are recorded at the end of a run.** An interrupted run records none, and neither does one during which files in the checkout changed.
- One `nonslop queue run` at a time in a repository. Windows has no such lock.

## Exit codes

0 fine; 1 a test failed, a change was set aside or something stopped the command; 2 a command or setting that makes no sense; 130 interrupted. `--json` gives the answer of `list`, `run`, `test`, `replay` and `passes` for other programs, with progress on stderr.
