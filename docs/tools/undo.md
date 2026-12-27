# nonslop undo

> **Covers:** `nonslop undo`: going back to an earlier step of a session (files, git and databases together), the approval hold for actions that cannot be undone, the `[undo]` settings, and the limits. **Read when:** you want to take back something an agent did, set up or tune undo, or change its code.

Before and after each tool call of a Claude Code session, undo notes what changed: files (also untracked and ignored ones), git's own data, and the project's databases. You can go back to the moment before any of those steps.

## First use

Undo records by itself in a project with a `.nonslop.toml` (`nonslop init` makes one) while a session with the nonslop plugin works there. In the project folder:

```
nonslop undo                 # the recorded steps, newest last
nonslop undo show 12 --diff  # what step 12 changed
nonslop undo last            # take back the newest step; shows what it will do and asks first
```

## Commands

| Command | What it does |
|---|---|
| `nonslop undo`, `undo list` | the recorded steps; `--all` also shows those that changed nothing, `-n N` sets how many |
| `undo show STEP` | what a step changed; `--diff` adds the changed lines |
| `undo to STEP [PATH ...]` | go back to the moment before STEP; with paths, only those files or folders |
| `undo last [PATH ...]` | take back the newest step that is still in effect |
| `undo redo` | take back the last undo |
| `undo status` | what is covered, what is not and why, and the space used |
| `undo clean` | forget steps older than `keep_days` (`--days N` for another age, `--everything` for all) |
| `undo holds`, `approve NUMBER`, `refuse NUMBER` | outside actions that wait for you |
| `undo gateway COMMAND ...` | run a command and hold the requests it sends that cannot be undone |

Options of `to`, `last` and `redo`: `--dry-run` shows what would happen and stops, `-y` does not ask, `--force` does the rest when some paths cannot be put back and closes database connections that are in the way. All commands take `--json`, except `gateway`. The exit code is 0 when it worked, 1 when it did not, 2 for a wrong command line.

## Your own edits

- A change made while no tool call ran is yours. An undo leaves it alone.
- If you edited a file that a step also changed, both are combined. If that is not possible, a copy of your version is saved first, and its path is printed.
- `--everything` takes back your changes too, after saving copies.
- An undo is itself a step: `undo redo` brings back all that it replaced.
- With several sessions in one project, `--only-session` keeps what other sessions changed since, and `--all-sessions` takes that back too.
- If anything goes wrong in the middle (an error, a full disk, a killed process), everything goes back to how it was before the undo. After a crash this happens at the next use.

## Databases

- **SQLite:** any SQLite file in the project, also while an application has it open.
- **Postgres and MySQL/MariaDB:** servers on this computer only. The address comes from the environment, from the project's `.env` files (`.env`, `.env.local`, `.env.development`, `.env.development.local`), or from `databases` in the settings. The password is used to connect and is not stored. Applications stay connected during an undo; a transaction that is open on a table to be replaced can stop it, and `--force` closes that connection.

`nonslop undo status` lists each database and says when one cannot be covered. Postgres needs `pg_dump` on the computer.

## Actions that cannot be undone

Before a command that deletes in a cloud, sends a `DELETE` request to another computer, publishes a package, force-pushes or the like, the session shows you the exact request and asks. In a mode that asks nobody, the command is refused and listed under `nonslop undo holds`; after `nonslop undo approve NUMBER` in a terminal, that same command may run once within an hour. An agent cannot approve.

This check reads the command as it is written. It does not see what a script does inside. For that, run the script with `nonslop undo gateway COMMAND ...`: its web requests pass through a proxy on this computer, and those that cannot be undone wait until you approve them in another terminal. After 15 minutes without an answer they are refused.

## Settings

In `.nonslop.toml`; all are optional.

```toml
[undo]
enabled = true          # false records nothing; the hold below is separate
hold = true             # false: do not ask about outside actions
databases = true        # false, or a list of addresses such as ["postgres://me@localhost/app"]
exclude = []            # names or paths not to record, such as ["*.iso", "build"]
extra = []              # more folders to record, such as a local bare repository
store_gb = 5.0          # the oldest steps are forgotten above this
keep_days = 30          # and after this many days
max_file_mb = 256       # larger files are not copied; undo tells you
max_files = 300000      # above this, folders such as node_modules are left out; undo tells you
database_mb = 512       # larger databases are not copied; undo tells you
```

## Where it is stored

In `~/.local/state/nonslop/undo/` (`NONSLOP_UNDO_HOME` changes that), in folders that only your user can open. The copies hold whatever your files hold, secrets included, and the list keeps command lines as they were typed. Nothing leaves the computer.

One small background process per repository keeps track, and ends when it is not used. If a checkpoint fails, the tool call goes ahead and you are told once per session. The hold is the opposite: if it cannot decide, it asks or refuses.

## Speed

Measured on Linux with Python 3.13, on 4 CPU cores that were busy with other work (load 12 to 18). "Added per command" is both hooks together. The numbers are medians, with the fastest run in brackets.

| Files in the project | Added per command, no change | 1 file changed | 100 files changed | Undo of 100 files | Undo of every file |
|---|---|---|---|---|---|
| 1,000 | 71 ms (36) | 72 ms (42) | 74 ms (44) | 0.17 s (0.12) | 0.26 s (0.25) |
| 10,000 | 77 ms (55) | 73 ms (51) | 85 ms (53) | 0.26 s (0.20) | 1.8 s (1.6) |
| 50,000 | 70 ms (53) | 67 ms (50) | 85 ms (56) | 0.94 s (0.59) | 6.0 s (4.7) |

Added time: 40 commands per cell at 1,000 and 10,000 files, 30 at 50,000. Undo: 5 runs per cell, the whole command.

Most of the added time is starting Python twice (20 to 28 ms each in the same runs). The first checkpoint of a project with 50,000 files took 10.5 seconds; it runs in the background from the start of the session. It hardly depends on the number of files, because the system reports changes instead of undo looking for them. An undo does look at every file once, to be sure.

## Limits

**Files**
- An edit you make while a command runs, or while it waits for permission, looks like the command's. The preview lists it, and `redo` brings it back.
- Changes in another worktree of the repository are left alone unless the command names that worktree. Files deleted there are put back.
- A formatter that runs after an edit counts as an outside change.
- Changes outside the project folder, its worktrees and `extra` are not covered. Neither are folders on another disk, pipes, sockets and devices.
- A change of nothing but a file's time is not put back.

**Git**
- Remotes are not covered: a push stays pushed.
- Objects of undone commits stay in the repository, where git cleans them up later.

**Postgres**
- Large objects and settings of the database itself are not covered.
- `dropdb` can fail while a copy is being made.
- A local port that is a tunnel to another computer counts as local.

**MySQL and MariaDB**
- When only rows of InnoDB tables changed, the undo is one transaction. Otherwise tables are replaced one after another, and readers wait. If that fails, the tables are put back as they were before the undo.
- Tables of other engines can be copied from two slightly different moments; undo says so.
- MariaDB sequences and logins with `ed25519` are not covered.

**The hold and the gateway**
- The gateway sees programs that follow the proxy variables and accept its certificate, over HTTP/1.1. It opens HTTPS only when `openssl` is installed; otherwise it says that HTTPS is not checked.
- Requests to this computer are not held, but commands to a local cluster such as kind are.

**Systems**
- macOS and Windows have their own code, but it has not been run yet. Linux has been tested.
- After a restart of only a container, commands that were running may still count as running for up to six hours.
