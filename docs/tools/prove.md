# nonslop prove

> **Covers:** `nonslop prove`: reviewing a branch, a range or a pull request, what counts as a proven bug, cost and time limits, languages, the sandbox that strangers' code runs in, and what it cannot do. **Read when:** you want a change reviewed for bugs, a review stopped or could not install a project, or you change the reviewer or the sandbox.

Go to a project, switch to the branch you want reviewed, and run:

    nonslop prove

Several model readers look for bugs in the change, each in another way. For every possible bug a model writes a small program or test that shows it. This program, not the model, then runs that proof on the new version and on the old one. A bug is called proven only if:

- the proof reports the bug on the new version, every time it is run,
- the same proof passes on the old version, every time it is run,
- the proof changed none of the project's files and really ran the code at fault (see [below](#what-counts-as-run)), and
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
| `--max-cost USD` | stop before the model costs more than about this much at API list prices. 10 is the default |
| `--max-minutes N` | stop after this time |
| `--model MODEL` | as `claude --model` takes it. `NONSLOP_MODEL` sets it for good |
| `--jobs N` | model calls at the same time. 4 is the default |
| `--allow-host HOST` | let the installation of packages reach this host too |
| `--fresh` | forget an earlier review of the same change |
| `--json`, `--markdown` | print the result as JSON, or as Markdown for a pull request |
| `--post` | write the result as a comment on the pull request. Without it nothing is ever posted. A second `--post` replaces the first comment. A review stopped with Ctrl-C is not posted, and an unfinished one never replaces a finished one |

Exit code: 0 no bug was shown, 1 a bug was shown or the review did not finish, 2 wrong command, 130 stopped with Ctrl-C.

## The result

| Group | Meaning |
|---|---|
| proven | the proof fails on the new version and passes on the old one |
| shown in new code | the old version does not have this code, so there is nothing to compare with. The proof fails, and passes once a small fix is made. In `--json` its status is `unproven` and its result `new-code`, so a program that reads the JSON must look at `result` too |
| unproven | at most five that a second reader found convincing although no proof shows them. They do not change the exit code |

Each proof is saved with the command to run it, and the result names the directory. Bugs that were in the old version too are counted, not listed.

### What counts as run

A program that only searches the source text, or edits it first, proves nothing. The project's files are therefore compared before and after each run (lock files excepted). For Python, JavaScript, TypeScript, Go, Rust, Java, Ruby, PHP and some others a mark is put into the code at fault, in a further run on a copy, and the proof has to reach it. Where no mark can be placed, the proof has to react when that file can no longer be loaded. A proof that passes neither test is listed at most as unproven, with result `unseen`.

If packages could be installed for one version only, that difference and not the change may be what a proof sees. Such bugs get the result `not-comparable`, are never called proven, and the review counts as unfinished. The same command tries the installation again. Maven and Gradle compile the project while they download, so with them a version that does not compile ends this way too.

## Stopping and going on

The result ends with the cost and the time. A model call that was cut off gives no bill; it is counted at the most it was allowed to cost, and the result then says "at most". With a Claude subscription the cost is not billed; it shows how much of your allowance was used, at API prices.

A review is finished only if every part of it is: each reader, each proof, each check. If one did not answer, ran out of its turns or was stopped by Ctrl-C, a limit or Claude's own usage limit, the result says that it is not finished and which part is missing, and the exit code is not 0. Give the same command again: it keeps every answer it already has. To go past a spending limit, raise `--max-cost`. Kept answers count only for the same change, model, `NONSLOP_MODEL_CMD` and version of this program. What is kept is in `~/.cache/nonslop/prove`, and is deleted after 14 days.

## Languages

A project's packages are installed first, from the files its package manager uses: Python, JavaScript, TypeScript, Go, Rust, Java with Maven, Java with Gradle, Ruby and PHP. This was checked by hand, not in the test suite: one bug planted in one small real project of each kind, with a hand-written proof in place of a model's, in the sandbox of plain Linux namespaces. It says nothing about how many bugs a model finds.

Other languages are read like any other. Their packages are not installed, so a proof works only if it needs none.

Files whose names say that they are generated, such as lock files and minified code, and binary files are not read line by line; a note lists them. A comment such as "do not edit" inside a file changes nothing.

If an installation fails for both versions, the review goes on and says so. A note names any host that was refused; if you trust it, repeat the command with `--allow-host`.

## The sandbox

The project's code never runs outside a sandbox. The first of these that works is used:

1. Docker, if it is running,
2. bubblewrap (`bwrap`),
3. plain Linux namespaces, which need nothing installed but are switched off on some systems.

If none works, for example on a Mac without Docker, the review does not start. `NONSLOP_SANDBOX=docker`, `bwrap` or `unshare` picks one.

Inside, code sees a copy of the project and no home directory, no environment variables of yours and no other running programs. Proofs have no network. Only the installation of packages has one, and it reaches only package registries, GitHub's download hosts and what `--allow-host` adds. The project's `.git` cannot be changed, and no setuid or setgid file is left behind. Of the machine's toolchains, files that other users may not read stay hidden.

Memory (4 GB, `NONSLOP_SANDBOX_MEMORY_GB` changes it), processes, file size, output and time are limited, memory and processes for everything a command starts together. Without Docker and without the right to make control groups, those two are checked ten times a second instead, so they can be passed for a moment. A note in the result says which limits hold only in part.

The readers see the project's text, so a file could try to give them orders. They can only read files, are told to treat all of it as data, and cannot mark anything proven themselves.

## Limits

- It misses bugs. "No bug was proven" does not mean that there is none.
- A proof can still be wrong about what the code should do, for example when the change was meant. Read the proof before you act on it.
- Someone who writes a pull request to fool the review can make a proof fail to work. Do not use the result as the only gate for strangers' code.
- An install script of a hostile package can send the project's files to GitHub's hosts, which many packages need. It finds no secrets of yours, but a private project's code is in reach.
- Packages from private registries cannot be installed, because no login reaches the sandbox.
- Tests that need a database, a browser, a phone or another service usually cannot serve as proof.
- `--max-cost` is approximate: each call gets a share of what is left, and Claude Code can go slightly over it in its last step.
- The check that a proof ran the code can be fooled, for example by a proof that both runs the project and searches its text, and code written to deceive can print the markers itself. That is why a second reader looks at every proof, and you should too.
- In a large repository with many projects, packages are installed for at most four of those the change touches.
- The fourth sandbox, `NONSLOP_SANDBOX=container`, is only for running inside a throwaway container, and is weaker: the memory limit there is per process. Proofs can open no network connection at all, not even to 127.0.0.1. Packages are installed only with `NONSLOP_SANDBOX_OPEN_NETWORK=1`, which lets the installation use that container's whole network.
