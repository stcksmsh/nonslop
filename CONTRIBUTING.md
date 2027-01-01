# Contributing

> **Covers:** how to report bugs and false findings, run the tests (`python3 tests/run_all.py`) and send a pull request. **Read when:** you want to change the project or report a problem with it.

Issues and pull requests are welcome. For a bug, say what you ran, what you expected and what happened; for a false finding from a slop rule, include the added lines that triggered it.

## Running the tests

From a checkout, with Python 3.11 or newer, git, and the Go version named in `go.mod`:

```sh
python3 plugin/cli/nonslop gates
```

This runs the `[verify].run` gates from this repository's own `.nonslop.toml`, which is what CI runs: every `tests/test_*.py` (`python3 tests/run_all.py`), the slopstop selftest (`python3 plugin/cli/nonslop slop selftest`), two compile checks, `go vet ./...` and `go test -count=1 ./...`. Gates run in order and stop at the first failure; each test file can also be run on its own (`python3 tests/test_hooks.py`).

Some cases need the optional checkers. CI installs them with:

```sh
pip install ast-grep-cli ruff shellcheck-py
```

Without `ast-grep`, `tests/test_selftest_hermetic.py` fails and so does the selftest case `rust: semantic slop`; other cases that need a missing tool are skipped. `claude plugin validate plugin` checks the plugin manifest and `claude plugin validate .` the marketplace entry; it needs the `claude` CLI, so CI does not run it.

## House rules

These are from `[rules].notes` in `.nonslop.toml`, plus how the project works:

- Scripts are stdlib-only Python 3.11+.
- `plugin/tools/slopstop/` stays self-contained: nothing in it imports from the rest of nonslop, so the kit can be split back out. Every edit under it gets an entry in `plugin/tools/slopstop/NONSLOP-CHANGES.md`, and every rule change gets a selftest case that fails on the old code.
- A change that installed copies must receive bumps `version` in `plugin/.claude-plugin/plugin.json` and adds a `CHANGELOG.md` entry in the same pull request. Claude Code only installs an update when that number changes. If a wired project has to change its own files, say so under "Upgrade" in the entry.
- A change to a slop rule should be measured against the seeds and triage in `eval/` before it is trusted. Blocking rules must stay high-precision; anything else is advisory.
- Docs say what the code does. Check a claim against the code before you write it.

## How nonslop itself is developed

nonslop is built with its own workflow: this repository is wired by its `.nonslop.toml`, a coordinator session dispatches builder subagents on `claude/` branches, and each slice's pull request is verified with `nonslop slice verify` and reviewed before the coordinator merges it. The project's handover file is `docs/STATE.md`. You do not need the plugin to contribute; a normal branch and pull request are fine, and CI runs the same gates.

## License

nonslop is licensed under either of [MIT](LICENSE-MIT) or [Apache-2.0](LICENSE-APACHE), at your option.
