# Docs index

> **Covers:** the map of every project doc, grouped by kind, with what each covers, when to read it and which code it describes. **Read when:** you start any task in this repository, or look for the doc that owns a topic.

## How to find things

Start here. Pick the group, read the **Covers** and **Read when** cells, and open the doc whose **Code** cell lists the files you are about to change. If nothing fits, grep: `grep -rn "<term>" docs/ README.md CONTRIBUTING.md`. Every doc except CHANGELOG.md, THIRD_PARTY.md and docs/STATE.md opens with a `> **Covers:** ... **Read when:** ...` line. In the **Code** column, `*` matches one path segment, `**` any depth, and `-` means the doc describes no code.

## Start

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/INDEX.md](INDEX.md) | this map of every project doc, with what each covers, when to read it and which code it describes. | you start any task in this repository, or look for the doc that owns a topic. | - |
| [docs/STATE.md](STATE.md) | the coordinator's handover: goal, what is done, current work, decisions pointer and hard-won facts. | you start or resume a coordinator session, or need to know what is in flight. | - |
| [README.md](../README.md) | what the plugin is, how to install it (`claude plugin install`, `/nonslop:wire`), what it checks and how the repository is laid out. | you meet the project for the first time or need the install command. | `.claude-plugin/*.json`, `plugin/hooks/hooks.json`, `plugin/cli/nonslop` |

## How-to

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/how-to/quickstart.md](how-to/quickstart.md) | a hands-on walkthrough on a ten-line toy project: install, `nonslop init`, `slice new`, a sloppy commit caught by the gates, `slice verify`, review and `slice status`. | you are new to the plugin, or want to see real output of the gates and slice commands before wiring a project. | `plugin/cli/nonslop`, `plugin/skills/wire/**` |
| [docs/how-to/cloud-coordinator.md](how-to/cloud-coordinator.md) | the standing brief pasted into a cloud coordinator thread: cost rules, when to reply to the channel, merging, device work. | you are setting up or changing a cloud coordinator thread for one repository. | `tools/cloud/setup.sh`, `plugin/skills/coordinator/**`, `plugin/scripts/context_budget.py` |

## Reference

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/reference/workflow.md](reference/workflow.md) | the roles, slice lifecycle, brief format, hooks, gates, merge policy and configuration, with the files that implement each. | you need to know what a hook, gate or `slice` command does, how a slice goes from goal to merged PR, or what `.nonslop.toml` controls. | `plugin/hooks/hooks.json`, `plugin/cli/nonslop`, `plugin/scripts/*.py`, `plugin/agents/*.md`, `plugin/skills/**`, `plugin/templates/**` |
| [docs/reference/compatibility.md](reference/compatibility.md) | the complete list of the stable and experimental surface (commands, hooks, skills, agents, `.nonslop.toml` keys, environment variables, exit codes) and the versioning policy; tests/test_surface.py checks it against the code. | you add, rename or remove a command, hook, config key or environment variable, or need to know whether a behavior may change in a release. | `tests/test_surface.py`, `plugin/hooks/hooks.json`, `plugin/cli/nonslop`, `plugin/scripts/*.py`, `plugin/templates/nonslop.toml`, `plugin/.claude-plugin/plugin.json` |

## Decisions

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/decisions/README.md](decisions/README.md) | how decision records in docs/decisions/ are written and kept. | you are recording a new owner or coordinator decision, or looking for why something was decided. | - |
| [docs/decisions/0001-ui-workflow-answers.md](decisions/0001-ui-workflow-answers.md) | the decision of 2026-12-05/06 titled "Ui workflow answers", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0002-efficiency-audit.md](decisions/0002-efficiency-audit.md) | the decision of 2026-12-10 titled "Efficiency audit", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0003-always-merge-yourself.md](decisions/0003-always-merge-yourself.md) | the decision of 2026-12-10 titled "Always merge yourself", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0004-agents-set-no-effort.md](decisions/0004-agents-set-no-effort.md) | the decision of 2026-12-11 titled "Agents set no effort", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0005-builders-open-ready-prs.md](decisions/0005-builders-open-ready-prs.md) | the decision of 2026-12-11 titled "Builders open ready prs", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0006-handover-1-0-scope.md](decisions/0006-handover-1-0-scope.md) | the decision of 2026-12-11 titled "Handover 1 0 scope", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0007-gate-config-changes.md](decisions/0007-gate-config-changes.md) | the decision of 2026-12-11 titled "Gate config changes", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0008-experimental-surface.md](decisions/0008-experimental-surface.md) | the decision of 2026-12-12 titled "Experimental surface", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0009-coordinator-tags-and-installs.md](decisions/0009-coordinator-tags-and-installs.md) | the decision of 2026-12-12 titled "Coordinator tags and installs", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0010-nothing-public-before-1-0.md](decisions/0010-nothing-public-before-1-0.md) | the decision of 2026-12-12 titled "Nothing public before 1 0", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0011-rules-on-by-default.md](decisions/0011-rules-on-by-default.md) | the decision of 2026-12-12 titled "Rules on by default", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0012-site-and-logo.md](decisions/0012-site-and-logo.md) | the decision of 2026-12-12 titled "Site and logo", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0013-order-after-deep-pass.md](decisions/0013-order-after-deep-pass.md) | the decision of 2026-12-12 titled "Order after deep pass", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0014-parallel-builders.md](decisions/0014-parallel-builders.md) | the decision of 2026-12-12 titled "Parallel builders", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0015-coordinators-never-stop.md](decisions/0015-coordinators-never-stop.md) | the decision of 2026-12-12 titled "Coordinators never stop", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0016-rethink-nonslop.md](decisions/0016-rethink-nonslop.md) | the decision of 2026-12-12 titled "Rethink nonslop", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |
| [docs/decisions/0017-merge-policy.md](decisions/0017-merge-policy.md) | the decision of not recorded titled "Merge policy", with its text and reason. | you are about to change or contradict this decision, or need to know why it was made. | - |

## Ideas

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/ideas/compaction-handover.md](ideas/compaction-handover.md) | an unbuilt idea for handing a coordinator's state across context compaction. | you work on the coordinator's state file, compaction or session resume and want the earlier thinking. | `plugin/skills/coordinator/**`, `plugin/scripts/context_budget.py` |
| [docs/ideas/rules-candidates.md](ideas/rules-candidates.md) | the project-agnostic rules R0 onward that are enforced or planned, with their `[rules]` opt-out keys, cost and wire behavior. | you add, change or opt out of a rule, or ask why a rule exists. | `plugin/rules/core.md`, `plugin/scripts/guard.py`, `plugin/tools/slopstop/slop.py`, `plugin/templates/nonslop.toml`, `plugin/skills/wire/**` |
| [docs/ideas/ui-workflow.md](ideas/ui-workflow.md) | a planned, unbuilt workflow for UI projects: baselines, structure diffs, PRECEPTS.md and DESIGN.md, and the owner's 2026-12-06 decisions. | you plan UI slices or touch the wiring of UI projects (aegis, Overgrown). | - |

## History

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/history/audit-2026-12-12.md](history/audit-2026-12-12.md) | the purpose audit of 2026-12-12 that followed the coordinator's context-budget stop, with findings, fixes and status. | you want the reason behind a change made in 0.2.51-0.2.58 or need to check whether a finding was fixed. | - |
| [docs/history/audit-2026-12-12b.md](history/audit-2026-12-12b.md) | the second, deep-pass audit of 2026-12-12 (hooks, agent texts, slop checks, gates, verify, CLI, guard), with finding IDs and status. | you want the reason behind a change made in 0.2.59-0.2.61 or need to check a finding ID. | - |
| [docs/history/handover-1.0.md](history/handover-1.0.md) | the 2026-12-11 handover for the 1.0 push: goal, rules for the work, platform facts and phases. | you need the original scope and constraints of the 1.0 work. | - |

## Project files

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [CONTRIBUTING.md](../CONTRIBUTING.md) | how to report bugs and false findings, run the tests (`python3 tests/run_all.py`) and send a pull request. | you want to change the project or report a problem with it. | `tests/run_all.py`, `.nonslop.toml` |
| [CHANGELOG.md](../CHANGELOG.md) | every released version with what changed and the `Upgrade:` steps for wired projects. | you release a version, upgrade an installed copy, or need to know when something changed. | `plugin/.claude-plugin/plugin.json` |
| [THIRD_PARTY.md](../THIRD_PARTY.md) | the third-party code and licenses the repository includes. | you add or update vendored code. | - |
| [tools/cloud/README.md](../tools/cloud/README.md) | tools/cloud/setup.sh, the author's cloud-session setup script, and what was measured in Claude Code cloud sessions. | you set up the plugin in a cloud session or wonder why cloud behaves differently from the laptop. | `tools/cloud/setup.sh` |
| [tests/install/README.md](../tests/install/README.md) | tests/install/clean_install.sh, which checks the README's install in a clean container. | you change the install steps or the plugin layout and need to run the clean-install check. | `tests/install/clean_install.sh` |
| [plugin/tools/slopstop/README.md](../plugin/tools/slopstop/README.md) | slopstop, the stdlib-Python slop checker the plugin runs, and what runs where. | you change or run slopstop (`nonslop check`) on its own, outside the coordinator workflow. | `plugin/tools/slopstop/**` |
