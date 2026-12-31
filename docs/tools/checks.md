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

- **Blocking**: the agent cannot stop until it is dealt with, or until the same findings have stopped it a few times. Lost tests, silenced linters, changed gate files, swallowed errors, copied code, unfinished stubs.
- **Advisory**: for you to judge, shown once per file and session after an edit. Everything else.

One advisory also stops the agent: `function-growth`, a Python function that became much more complex or was added far too complex. It does so once per function and then lets go, because a function may rightly be long.

Some advice is held back, because people nearly always leave such lines as they are: a smoke test without an assertion, `|| true` after `grep`, a small change to a file that was already large, a file whose first lines say a tool wrote it. Such a header does not hide `function-growth`, new dependencies, changed gate files or silenced linters. A ruff code that repeats in a file is one line, and so are the new dependencies of one manifest. Blocking findings and `function-growth` are never held back or joined.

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

For Python, the checks add a short list of ruff codes to the ones your own ruff configuration selects. To see `T201` (`print`), for example, select it there.

## Limits

- They find slop, not bugs. Whether the code does the right thing needs a test or a reader.
- Rust and Python have the most checks. Other languages have fewer.
- An advisory is a hint. Leaving it as it is can be right.
