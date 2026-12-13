# Cloud sessions: setup and what was measured

> **Covers:** tools/cloud/setup.sh, the author's cloud-session setup script, and what was measured in Claude Code cloud sessions. **Read when:** you set up the plugin in a cloud session or wonder why cloud behaves differently from the laptop.

`setup.sh` is the author's script for their own repositories: it makes project-a, project-b and project-c buildable in a
Claude Code cloud session (a Claude Duet thread, or a claude.ai/code environment) and puts nonslop in place. It
is kept as an example of what a cloud setup needs, not as a general installer. To adapt it, change the repository
names in its `PROJECTS` variable and the per-repo `case` at its end (which repos are Rust repos, project-c's submodule
and Android SDK steps). Toolchains come from each repo's `rust-toolchain(.toml)` file, else its CI file; apt
packages from its CI file; scratch and `fetch_*` commands from its `.nonslop.toml`. The script itself supplies
two fallbacks: the Rust toolchain is `stable` when neither file names one, and scratch is `.claude/tmp` when
`.nonslop.toml` sets no `[env] scratch`.
Cloud sessions implement and review; the laptop builds, runs and tests what needs the machine.

```sh
bash nonslop/tools/cloud/setup.sh --dry-run ~/w    # print the plan for the checkouts in ~/w
bash nonslop/tools/cloud/setup.sh ~/w              # do it; safe to run again
```

- **Where it runs.** As a claude.ai/code environment setup script, pasted unchanged (it is under 100 lines of
  200 bytes; it runs from the directory holding the checkouts). A Duet thread runs in no user-defined
  environment, so the thread runs it as its first step, with the directory holding its clones.
- **What it does,** each step only when that repo is checked out: the nonslop CLI on PATH (from the checkout
  beside the repos, cloned when absent; the only step whose failure exits 1); the plugin at user scope;
  apt packages from project-a's `APT_DEPS` and project-b's `apt-get install` line; the Rust toolchain and targets each
  CI file pins (`dtolnay/rust-toolchain@X`, or a `rust-toolchain.toml`); project-b's restic fetch scripts;
  project-c's `data-repo` submodule; `local.properties` only where an Android SDK is installed.
- **Machine-local files, never committed.** `<repo>/.cargo/config.toml` (target dir under the repo's scratch,
  shared by its worktrees, so one heavy build at a time; no incremental; line tables only), kept out of
  `git status` through `.git/info/exclude`. A `.cargo/config.toml` the repo tracks is left alone.
  project-c's `local.properties` is already ignored by its `.gitignore`.
- **Never:** secrets, host allow-listing, the Android SDK licence, anything outside the container. A step that
  fails prints `setup: skipped <what>: <why>` and the script goes on.

## Which side owns a pull request

- `needs-device`: the laptop owns it next (project-c on a device, project-a audio and listening checks, the
  Windows Store build, anything signed). The laptop dispatcher (`nonslop dispatch`) builds and tests it.
- `cloud-ok`: the cloud owns it next. `nonslop dispatch label <repo> <pr> needs-device|cloud-ok` sets one and
  removes the other.
- Signing keys stay on the laptop. A secret the cloud needs is a cloud environment variable that the owner enters
  himself; nonslop never reads or asks for one.

## A cloud profile for `.nonslop.toml`

`[profile.cloud]` tables override the rest of the file key by key in a cloud session (`NONSLOP_SIDE`, else
`CLAUDE_CODE_REMOTE=true`). For project-a, whose laptop commands pin `+1.99.0` and assume a fixed disk layout and the
`agents_sink` sink, this is the suggested addition (project-a's `.nonslop.toml` belongs to the project):

```toml
[profile.cloud.commands]
fmt = "cargo +1.100.0 fmt --all"
lint = "cargo +1.100.0 clippy --workspace --all-targets -- -D warnings"
test = "cargo +1.100.0 test --workspace"

[profile.cloud.done]
min_free_gb = 25     # a cold `cargo test --workspace` peaked at 23 GB of target dir

[profile.cloud.rules]
notes = [
  "Stay under 50% context; at the context budget, checkpoint the state file and keep working.",
  "Cloud session: no audio server and no display. Never launch project-a-ui except under `xvfb-run`. Listening and audio checks are the laptop's: hand the PR over with the needs-device label.",
  "Every commit is signed off (`git commit -s`), per CONTRIBUTING.md.",
  "`gh pr ...` fails in cloud sessions (GraphQL): use `gh api` REST, e.g. `gh api -X PATCH repos/<owner>/project-a/pulls/<n> -F body=@<file>`.",
]
```

`nonslop doctor` prints `side cloud (profile.cloud: applied)` once it is in.

## Results: project-a, 2026-12-10

Claude Duet thread container: Ubuntu 24.04, root, 4 cores, 15 GB RAM, 57 GB free on `/`. project-a master
@c127fecf, rustc 1.100.0 (CI's pin), cold target dir, after `setup.sh` with its cargo config. Each command
under `/usr/bin/time -v`, in this order:

| Command | Exit | Wall | Peak RSS | Target dir after |
|---|---|---|---|---|
| `cargo +1.100.0 fmt --all -- --check` | 0 | 2 s | 0.1 GB | 0 |
| `cargo +1.100.0 clippy --workspace --all-targets -- -D warnings` | 0 | 61 s | 0.7 GB | 0.9 GB |
| `cargo +1.100.0 test --workspace` | 0 | 20 min 26 s (5 min 11 s to build) | 2.4 GB | 23 GB |

The tests: 252 test binaries, 2063 passed, 0 failed, 42 ignored.

- **Disk is the limit, not CPU or memory.** The first `cargo test --workspace`, with cargo's defaults
  (incremental, full debug info, from project-a's `[profile.dev] opt-level = 1`), filled all 57 GB in 7 min 10 s
  and rustc failed with "No space left on device". project-a has about 250 integration-test files, each its own
  binary. With `incremental = false` and `debug = "line-tables-only"` (what `setup.sh` now writes) the peak
  was 23 GB. Two cold project-a builds at once would not fit: one heavy build at a time.
- `setup.sh`, first run: 56 s (Rust stable 1.97 updated to 1.100.1 for project-b, apt, restic downloads). The
  1.100.0 toolchain and project-a's apt packages had been installed 30 s earlier by hand, so that run kept them;
  a second run of `setup.sh` changes nothing.
- Not run here: project-a CI's other jobs (`sdk` with wasm32, `licenses`, `cargo-project-a`, `perf`, `package`,
  `windows`). Audio and display: none in the container; the tests that ran need neither.
- `nonslop gate` passes in the container (13.8 GB available, load 3.9, no battery reads as AC, 54 GB free).

## What blocks project-b and project-c in a cloud session

Measured in the same container, after `setup.sh`:

| Repo | Step | Result | What it needs |
|---|---|---|---|
| project-b | restic downloads from GitHub releases (`fetch_restic`, `fetch_restore_kit`) | work: fetched and checksums verified | nothing (GitHub release downloads were refused earlier the same day; they are reachable now) |
| project-b | `cargo clippy --workspace -- -D warnings` | exit 0, 83 s, 1.7 GB target | nothing |
| project-b | `cargo test --workspace --no-fail-fast` | 150 passed, 1 failed, 52 s warm, 3.8 GB target | `backup::tests::measures_folder_without_following_symlinks_or_stopping_at_unreadable` expects an unreadable file to be skipped; the container runs as root, which reads it. A test assumption, not a cloud block. |
| project-c | `data-repo` submodule | refused: private repo, not attached to the session | the owner attaches the data repository to the cloud session or environment |
| project-c | any Gradle task, even `./gradlew :engine:jvmTest` | fails in configuration, 22 s: `settings.gradle.kts` includes the build `data-repo/tools` | the submodule above |
| project-c | Android SDK | `dl.google.com` refused by the session's network settings (HTTP 403) | the owner allows the host for the environment, and accepts the SDK licence himself |

Not worked around: `setup.sh` reports each of these as `setup: skipped ...` and goes on.

## The plugin in a cloud session

- `setup.sh` installs it at user scope (`claude plugin marketplace add stcksmsh/nonslop`, then `install
  nonslop@nonslop --scope user`); both work through the session's git proxy. `nonslop doctor` in project-a then
  reports `nonslop@nonslop 0.2.28 scope=user enabled=True`.
- A new `claude -p` started in project-a in that container loaded the plugin: its SessionStart hook ran and printed
  the "# nonslop" section. So a session that starts after `setup.sh` gets the hooks.
- The session that ran `setup.sh` had started before it, and plugins load at session start; whether its
  subagents pick up the hooks is not verified. For hooks in a cloud session's own agents, the plugin has to be
  there when the session starts: a claude.ai/code environment with `setup.sh` as its setup script. A Duet
  thread seeds its plugins itself; that is not something nonslop can set.
- That nested `claude -p` could not reach the model ("Claude Code isn't signed in inside this container"), so
  headless `claude -p` builders do not work in a Duet thread: cloud builders are `Agent` subagents.
- The CLI works without the hooks: `nonslop check`, `nonslop gates`, `nonslop slice verify`, `nonslop gate`.
- Cloud sessions ignore a project's `.claude/settings.json` `permissions.allow` ("Ignoring 37
  permissions.allow entries ... no workspace trust record", in project-a): builders there run under the session's
  own permission mode, not the project's allow list.
