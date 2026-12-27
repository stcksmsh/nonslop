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
- **Advisory**: shown once, for you to judge. Everything else, and every check that looks for a likely defect.

## Likely defects

These checks each know one fact and speak when the new code needs the opposite to be true. Some examples:

- a coroutine or promise that is started and never awaited
- `timeout=timeout_ms`, where seconds are expected
- a test that replaces the function it is meant to test, or that cannot fail
- a comment that says 30 seconds beside code that waits 60
- a value written into the text of an SQL query
- `fetch` or `curl` whose error answer is taken for a good one
- Go: `err` hidden by `:=` in an inner block; a map written by several goroutines
- Rust: text cut in the middle of a letter
- shell: a pipe that hides that the command failed

The full list is in [the slopstop README](../../plugin/tools/slopstop/README.md#checks).

## Change what you see

In `.nonslop.toml`:

```toml
[slop]
disable = ["unused-function"]     # never report it
warn = ["near-duplicate-code"]    # advise instead of block
block = ["missing-await"]         # block instead of advise
exclude = ["vendor/**"]           # files to leave out
```

For Python, the checks add a short list of ruff codes to the ones your own ruff configuration selects. If you have no such configuration, only the short list is used.

## Limits

- They find known shapes of a mistake, not mistakes in general. Most defects need a test or a reader.
- Python, JavaScript, TypeScript, Go, Rust and shell have defect checks. Other languages have the general ones only, and unused imports in Java and Kotlin.
- Most advisories are not worth a change: on public pull requests the checks had never seen, readers would act on about one in eight. [eval/precision](../../eval/precision/README.md) shows how often people acted on each check in real pull requests, and how many later fixes the checks had pointed at.
- `unused-function` looks for the name in the repository. It cannot see a caller in another repository.
