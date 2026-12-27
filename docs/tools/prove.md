# nonslop prove

> **Covers:** `nonslop prove`: reviewing a branch, a range or a pull request, what counts as a proven bug, cost and time limits, languages, the sandbox that strangers' code runs in, and what it cannot do. **Read when:** you want a change reviewed for bugs, a review stopped or could not install a project, or you change the reviewer or the sandbox.

Go to a project, switch to the branch you want reviewed, and run:

    nonslop prove

Several model readers look for bugs in the change, each in another way. For every possible bug a model writes a small program or test that shows it. This program, not the model, then runs that proof on the new version and on the old one. A bug is called proven only if:

- the proof reports the bug on the new version, every time it is run,
- the same proof passes on the old version, and
- a second reader, who did not write the proof, agrees that it shows what was claimed.

You need Claude Code, logged in, and one of the sandboxes [below](#the-sandbox).

## Commands

| Command | What it reviews |
|---|---|
| `nonslop prove` | the current branch against the default branch |
| `nonslop prove --dirty` | the same, with changes that are not committed yet |
| `nonslop prove my-branch` | another branch against the default branch |
| `nonslop prove main..my-branch` | a range |
| `nonslop prove 123` | pull request 123 of this repository. Needs GitHub's `gh`, logged in |
| `nonslop prove https://github.com/owner/repo/pull/123` | any pull request you can see, from any directory |

| Option | |
|---|---|
| `--depth quick`, `normal`, `deep` | how many readers and proofs. `normal` is the default |
| `--max-cost USD` | stop when the model has cost about this much at API list prices. 10 is the default |
| `--max-minutes N` | stop after this time |
| `--model MODEL` | as `claude --model` takes it. `NONSLOP_MODEL` sets it for good |
| `--jobs N` | model calls at the same time. 4 is the default |
| `--allow-host HOST` | let the installation of packages reach this host too |
| `--fresh` | forget an earlier review of the same change |
| `--json`, `--markdown` | print the result as JSON, or as Markdown for a pull request |
| `--post` | write the result as a comment on the pull request. Without it nothing is ever posted. A second `--post` replaces the first comment |

Exit code: 0 no bug was shown, 1 a bug was shown or the review did not finish, 2 wrong command, 130 stopped with Ctrl-C.

## The result

| Group | Meaning |
|---|---|
| proven | the proof fails on the new version and passes on the old one |
| shown in new code | the old version does not have this code, so there is nothing to compare with. The proof fails, and passes once a small fix is made. In `--json` its status is `unproven` and its result `new-code` |
| unproven | at most five that a second reader found convincing although no proof shows them. They do not change the exit code |

Each proof is saved with the command to run it, and the result names the directory. Bugs that were in the old version too are counted, not listed.

## Stopping and going on

The result ends with the cost and the time. With a Claude subscription the cost is not billed; it shows how much of your allowance was used, at API prices.

A review that ended early, by Ctrl-C, a limit, Claude's own usage limit or a model that did not answer, says that it is not finished and why. Give the same command again: it keeps every answer it already has. To go past a spending limit, raise `--max-cost`. What is kept is in `~/.cache/nonslop/prove`, and is deleted after 14 days.

## Languages

A project's packages are installed first, from the files its package manager uses. One planted bug was proven in one real project each for: Python, JavaScript, TypeScript, Go, Rust, Java with Maven, Java with Gradle, Ruby and PHP. Those were tests of the installing and running, with a proof written by hand; they say nothing about how many bugs a model finds.

Other languages are read like any other. Their packages are not installed, so a proof works only if it needs none.

If an installation fails, the review goes on and says so. A note names any host that was refused; if you trust it, repeat the command with `--allow-host`.

## The sandbox

The project's code never runs outside a sandbox. The first of these that works is used:

1. Docker, if it is running,
2. bubblewrap (`bwrap`),
3. plain Linux namespaces, which need nothing installed but are switched off on some systems.

If none works, for example on a Mac without Docker, the review does not start. `NONSLOP_SANDBOX=docker`, `bwrap` or `unshare` picks one.

Inside, code sees a copy of the project and no home directory, no environment variables of yours and no other running programs. Proofs have no network. Only the installation of packages has one, and it reaches only package registries, GitHub's download hosts and what `--allow-host` adds. Memory (4 GB, `NONSLOP_SANDBOX_MEMORY_GB` changes it), processes, file size, output and time are limited.

The readers see the project's text, so a file could try to give them orders. They can only read files, are told to treat all of it as data, and cannot mark anything proven themselves.

## Limits

- It misses bugs. "No bug was proven" does not mean that there is none.
- A proof can still be wrong about what the code should do, for example when the change was meant. Read the proof before you act on it.
- Someone who writes a pull request to fool the review can make a proof fail to work. Do not use the result as the only gate for strangers' code.
- An install script of a hostile package can send the project's files to GitHub's hosts, which many packages need. It finds no secrets of yours, but a private project's code is in reach.
- Packages from private registries cannot be installed, because no login reaches the sandbox.
- Tests that need a database, a browser, a phone or another service usually cannot serve as proof.
- `--max-cost` is approximate: a call that is running when the limit is reached is still paid for.
- In a large repository with many projects, packages are installed for at most four of those the change touches.
- The fourth sandbox, `NONSLOP_SANDBOX=container`, is only for running inside a throwaway container, and is weaker: proofs share that container's network.
