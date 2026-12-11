# Cloud sessions: setup and what was measured

`setup.sh` is the author's script for their own repositories: it makes kabl, aegis and Overgrown buildable in a
Claude Code cloud session (a Claude Duet thread, or a claude.ai/code environment) and puts nonslop in place. It
is kept as an example of what a cloud setup needs, not as a general installer. To adapt it, change the repository
names in its `PRESENT` loop and the per-repo `case` at its end (which repos are Rust repos, Overgrown's submodule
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
  apt packages from kabl's `APT_DEPS` and aegis's `apt-get install` line; the Rust toolchain and targets each
  CI file pins (`dtolnay/rust-toolchain@X`, or a `rust-toolchain.toml`); aegis's restic fetch scripts;
  Overgrown's `overgrown-data` submodule; `local.properties` only where an Android SDK is installed.
- **Machine-local files, never committed.** `<repo>/.cargo/config.toml` (target dir under the repo's scratch,
  shared by its worktrees, so one heavy build at a time; no incremental; line tables only), kept out of
  `git status` through `.git/info/exclude`. A `.cargo/config.toml` the repo tracks is left alone.
  Overgrown's `local.properties` is already ignored by its `.gitignore`.
- **Never:** secrets, host allow-listing, the Android SDK licence, anything outside the container. A step that
  fails prints `setup: skipped <what>: <why>` and the script goes on.

## Which side owns a pull request

- `needs-device`: the laptop owns it next (Overgrown on a device, kabl KeyLab and listening checks, the
  Windows Store build, anything signed). The laptop dispatcher (`nonslop dispatch`) builds and tests it.
- `cloud-ok`: the cloud owns it next. `nonslop dispatch label <repo> <pr> needs-device|cloud-ok` sets one and
  removes the other.
- Signing keys stay on the laptop. A secret the cloud needs is a cloud environment variable that Kosta enters
  himself; nonslop never reads or asks for one.

## A cloud profile for `.nonslop.toml`

`[profile.cloud]` tables override the rest of the file key by key in a cloud session (`NONSLOP_SIDE`, else
`CLAUDE_CODE_REMOTE=true`). For kabl, whose laptop commands pin `+1.99.0` and assume `/secondary` and the
`kabl_agents` sink, this is the suggested addition (kabl's `.nonslop.toml` is Kosta's file):

```toml
[profile.cloud.commands]
fmt = "cargo +1.100.0 fmt --all"
lint = "cargo +1.100.0 clippy --workspace --all-targets -- -D warnings"
test = "cargo +1.100.0 test --workspace"

[profile.cloud.done]
min_free_gb = 25     # a cold `cargo test --workspace` peaked at 23 GB of target dir

[profile.cloud.merge]
coordinator = "ask"

[profile.cloud.rules]
notes = [
  "Stay under 50% context; at 50% follow the checkpoint protocol in CLAUDE.md and report to the coordinator session.",
  "Cloud session: no audio server and no display. Never launch kabl-ui except under `xvfb-run`. Listening and KeyLab checks are the laptop's: hand the PR over with the needs-device label.",
  "Every commit is signed off (`git commit -s`), per CONTRIBUTING.md.",
  "`gh pr ...` fails in cloud sessions (GraphQL): use `gh api` REST, e.g. `gh api -X PATCH repos/stcksmsh/kabl/pulls/<n> -F body=@<file>`.",
]
```

`nonslop doctor` prints `side cloud (profile.cloud: applied)` once it is in.

## Results: kabl, 2026-12-10

Claude Duet thread container: Ubuntu 24.04, root, 4 cores, 15 GB RAM, 57 GB free on `/`. kabl master
@c127fecf, rustc 1.100.0 (CI's pin), cold target dir, after `setup.sh` with its cargo config. Each command
under `/usr/bin/time -v`, in this order:

| Command | Exit | Wall | Peak RSS | Target dir after |
|---|---|---|---|---|
| `cargo +1.100.0 fmt --all -- --check` | 0 | 2 s | 0.1 GB | 0 |
| `cargo +1.100.0 clippy --workspace --all-targets -- -D warnings` | 0 | 61 s | 0.7 GB | 0.9 GB |
| `cargo +1.100.0 test --workspace` | 0 | 20 min 26 s (5 min 11 s to build) | 2.4 GB | 23 GB |

The tests: 252 test binaries, 2063 passed, 0 failed, 42 ignored.

- **Disk is the limit, not CPU or memory.** The first `cargo test --workspace`, with cargo's defaults
  (incremental, full debug info, from kabl's `[profile.dev] opt-level = 1`), filled all 57 GB in 7 min 10 s
  and rustc failed with "No space left on device". kabl has about 250 integration-test files, each its own
  binary. With `incremental = false` and `debug = "line-tables-only"` (what `setup.sh` now writes) the peak
  was 23 GB. Two cold kabl builds at once would not fit: one heavy build at a time.
- `setup.sh`, first run: 56 s (Rust stable 1.97 updated to 1.100.1 for aegis, apt, restic downloads). The
  1.100.0 toolchain and kabl's apt packages had been installed 30 s earlier by hand, so that run kept them;
  a second run of `setup.sh` changes nothing.
- Not run here: kabl CI's other jobs (`sdk` with wasm32, `licenses`, `cargo-kabl`, `perf`, `package`,
  `windows`). Audio and display: none in the container; the tests that ran need neither.
- `nonslop gate` passes in the container (13.8 GB available, load 3.9, no battery reads as AC, 54 GB free).

## What blocks aegis and Overgrown in a cloud session

Measured in the same container, after `setup.sh`:

| Repo | Step | Result | What it needs |
|---|---|---|---|
| aegis | restic downloads from GitHub releases (`fetch_restic`, `fetch_restore_kit`) | work: fetched and checksums verified | nothing (GitHub release downloads were refused earlier the same day; they are reachable now) |
| aegis | `cargo clippy --workspace -- -D warnings` | exit 0, 83 s, 1.7 GB target | nothing |
| aegis | `cargo test --workspace --no-fail-fast` | 150 passed, 1 failed, 52 s warm, 3.8 GB target | `backup::tests::measures_folder_without_following_symlinks_or_stopping_at_unreadable` expects an unreadable file to be skipped; the container runs as root, which reads it. A test assumption, not a cloud block. |
| Overgrown | `overgrown-data` submodule | refused: private repo, not attached to the session | Kosta attaches `stcksmsh/overgrown-data` to the cloud session or environment |
| Overgrown | any Gradle task, even `./gradlew :engine:jvmTest` | fails in configuration, 22 s: `settings.gradle.kts` includes the build `overgrown-data/tools` | the submodule above |
| Overgrown | Android SDK | `dl.google.com` refused by the session's network settings (HTTP 403) | Kosta allows the host for the environment, and accepts the SDK licence himself |

Not worked around: `setup.sh` reports each of these as `setup: skipped ...` and goes on.

## The plugin in a cloud session

- `setup.sh` installs it at user scope (`claude plugin marketplace add stcksmsh/nonslop`, then `install
  nonslop@nonslop --scope user`); both work through the session's git proxy. `nonslop doctor` in kabl then
  reports `nonslop@nonslop 0.2.28 scope=user enabled=True`.
- A new `claude -p` started in kabl in that container loaded the plugin: its SessionStart hook ran and printed
  the "# nonslop" section. So a session that starts after `setup.sh` gets the hooks.
- The session that ran `setup.sh` had started before it, and plugins load at session start; whether its
  subagents pick up the hooks is not verified. For hooks in a cloud session's own agents, the plugin has to be
  there when the session starts: a claude.ai/code environment with `setup.sh` as its setup script. A Duet
  thread seeds its plugins itself; that is not something nonslop can set.
- That nested `claude -p` could not reach the model ("Claude Code isn't signed in inside this container"), so
  headless `claude -p` builders do not work in a Duet thread: cloud builders are `Agent` subagents.
- The CLI works without the hooks: `nonslop check`, `nonslop gates`, `nonslop slice verify`, `nonslop gate`.
- Cloud sessions ignore a project's `.claude/settings.json` `permissions.allow` ("Ignoring 37
  permissions.allow entries ... no workspace trust record", in kabl): builders there run under the session's
  own permission mode, not the project's allow list.
