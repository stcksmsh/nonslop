# Slop checks

> **Covers:** what the slop checks tell you after an edit and in a full check, which findings block and which only advise, how to quiet or raise one, and what they miss. **Read when:** a finding surprises you, you want to change which checks run, or you need to know how far to trust them.

The checks read the lines a change added and say what looks wrong with them. They run on your machine, use no AI model and send nothing anywhere.

## Commands

| Command | What it does |
|---|---|
| `nonslop slop check` | checks everything on this branch that the default branch does not have, uncommitted work included |
| `nonslop slop check --base REF` | the same against another commit |
| `nonslop slop check --staged` | only what is staged |
| `nonslop slop check --fast` | leaves out the slow tools, as after an edit |
| `nonslop slop check --json` | the findings as JSON |
| `nonslop slop doctor` | which outside tools were found |

In Claude Code the checks also run by themselves: on the edited file after each edit, and on the whole change when the agent wants to stop.

## Two kinds of finding

- **Blocking**: the agent cannot stop until it is dealt with. Lost tests, silenced linters, changed gate files, swallowed errors, copied code, unfinished stubs.
- **Advisory**: shown once, for you to judge. Everything else.

Some advice is held back, because people nearly always left such lines as they were: a smoke test without an assertion, `|| true` after `grep`, a file that was already large, a file that a tool wrote. Ruff advice that repeats in a file is one line, with the command that fixes it where there is one. Blocking findings are never held back.

The full list is in [the slopstop README](../../plugin/tools/slopstop/README.md#checks).

## Change what you see

In `.nonslop.toml`:

```toml
[slop]
disable = ["hedge-comment"]       # never report it
warn = ["near-duplicate-code"]    # advise instead of block
block = ["assert-swallowed"]      # block instead of advise
exclude = ["vendor/**"]           # files to leave out
```

For Python, the checks add a short list of ruff codes to the ones your own ruff configuration selects. If you have no such configuration, only the short list is used. A code that only your configuration selects, and that unchanged lines of the same file already break, is left out unless ruff can fix it.

## Limits

- They find slop, not bugs. Whether the code does the right thing needs a test or a reader.
- Rust and Python have the most checks. Other languages have fewer.
- Most advisories are not worth a change. [eval/precision](../../eval/precision/README.md) shows how often people acted on each check in real pull requests.
