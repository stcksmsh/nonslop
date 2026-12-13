# Install test

> **Covers:** tests/install/clean_install.sh, which checks the README's install in a clean container. **Read when:** you change the install steps or the plugin layout and need to run the clean-install check.

`clean_install.sh` checks the README's install on a clean machine: a fresh `node:22-bookworm-slim` container with no host config, no `~/.claude` and no credentials. In it, it installs Python 3, git and Claude Code from npm, runs the README's step 1 command, prints `claude plugin list`, then wires a toy repository whose `origin` is a local bare repository the way `/nonslop:wire` does without a model: `cli/nonslop init --from <draft>` and `doctor` from the installed plugin copy, commit, push the `nonslop-wire` branch, and `gates`.

Run it from the repository root:

```sh
tests/install/clean_install.sh                      # node:22-bookworm-slim
tests/install/clean_install.sh node:24-bookworm-slim  # another Debian image with node and apt
```

It needs docker and network access (apt, npm, github.com). It installs the plugin from GitHub's default branch, so it tests what is released there, not the checkout you run it from. The container is removed when it exits (`docker run --rm`); remove the pulled image yourself if you do not want to keep it.

It is not part of `tests/run_all.py` (which runs only `tests/test_*.py`) or CI, because it needs docker and network.

The model part of `/nonslop:wire` (reading the project, drafting `.nonslop.toml`, the dry run on merged pull requests, opening the pull request) needs a signed-in Claude Code and is not covered here.
