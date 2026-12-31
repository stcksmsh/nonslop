# Docs index

> **Covers:** the map of every project doc, grouped by kind, with what each covers, when to read it and which code it describes. **Read when:** you start any task in this repository, or look for the doc that owns a topic.

## How to find things

Start here. Pick the group, read the **Covers** and **Read when** cells, and open the doc whose **Code** cell lists the files you are about to change. If nothing fits, grep: `grep -rn "<term>" docs/ README.md CONTRIBUTING.md`. Every doc except CHANGELOG.md, THIRD_PARTY.md and docs/STATE.md opens with a `> **Covers:** ... **Read when:** ...` line. In the **Code** column, `*` matches one path segment, `**` any depth, and `-` means the doc describes no code. `nonslop slice verify` enforces this column: a slice that changes a covered file must change the doc too, or carry a commit trailer `Docs-unchanged: <doc path from the repo root>: <reason>` ([docs/reference/workflow.md](reference/workflow.md#verify-independent-of-the-builder)). Verify also fails a doc under docs/ that this index does not list, a header that differs from its row here, and a broken relative link in a changed doc. `nonslop docs uncovered` lists the code no **Code** cell covers yet.

## Start

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/INDEX.md](INDEX.md) | the map of every project doc, grouped by kind, with what each covers, when to read it and which code it describes. | you start any task in this repository, or look for the doc that owns a topic. | - |
| [docs/STATE.md](STATE.md) | the coordinator's handover: goal, what is done, current work, decisions pointer and hard-won facts. | you start or resume a coordinator session, or need to know what is in flight. | - |
| [README.md](../README.md) | what the plugin is, how to install it (`claude plugin install`, `/nonslop:wire`), what it checks and how the repository is laid out. | you meet the project for the first time or need the install command. | `.claude-plugin/*.json`, `plugin/hooks/hooks.json`, `plugin/cli/nonslop` |

## How-to

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/how-to/quickstart.md](how-to/quickstart.md) | a hands-on walkthrough on a ten-line toy project: install, `nonslop init`, `slice new`, a sloppy commit caught by the gates, `slice verify`, review and `slice status`. | you are new to the plugin, or want to see real output of the gates and slice commands before wiring a project. | `plugin/cli/nonslop`, `plugin/skills/wire/**`, `plugin/hooks/hooks.json`, `plugin/tools/slopstop/**` |
| [docs/how-to/cloud-coordinator.md](how-to/cloud-coordinator.md) | the standing brief pasted into a cloud coordinator thread: cost rules, when to reply to the channel, merging, device work. | you are setting up or changing a cloud coordinator thread for one repository. | `tools/cloud/setup.sh`, `plugin/skills/coordinator/**`, `plugin/scripts/context_budget.py` |

## Reference

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/reference/workflow.md](reference/workflow.md) | the roles, slice lifecycle, brief format, hooks, gates, merge policy and configuration, with the files that implement each. | you need to know what a hook, gate or `slice` command does, how a slice goes from goal to merged PR, or what `.nonslop.toml` controls. | `plugin/hooks/hooks.json`, `plugin/cli/nonslop`, `plugin/scripts/*.py`, `plugin/agents/*.md`, `plugin/skills/**`, `plugin/templates/**`, `plugin/tools/slopstop/slop.py`, `plugin/rules/core.md`, `plugin/rules/roles.md`, `tools/cloud/setup.sh`, `.nonslop.toml` |
| [docs/reference/compatibility.md](reference/compatibility.md) | the complete list of the stable and experimental surface (commands, hooks, skills, agents, `.nonslop.toml` keys, environment variables, exit codes) and the versioning policy; tests/test_surface.py checks it against the code. | you add, rename or remove a command, hook, config key or environment variable, or need to know whether a behavior may change in a release. | `tests/test_surface.py`, `plugin/hooks/hooks.json`, `plugin/cli/nonslop`, `plugin/scripts/*.py`, `plugin/templates/nonslop.toml`, `plugin/templates/nonslop.reference.toml`, `plugin/.claude-plugin/plugin.json`, `plugin/skills/*/SKILL.md`, `plugin/agents/*.md`, `plugin/tools/slopstop/slop.py`, `plugin/templates/settings.json` |
| [docs/reference/smoke-eval.md](reference/smoke-eval.md) | the smoke eval suite in plugin/evals/ (what each case plants and which hook it targets), the commands for a capped cheap run and a full run with `claude plugin eval`, how to read cost and tokens per case, an estimated cost per case, what the smoke cannot show, and how to check which credential a run used. | you run, change or add a smoke eval case, or read the result of a smoke run. | `plugin/evals/**`, `tests/test_evals.py` |

## Tools

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/tools/checks.md](tools/checks.md) | what the slop checks tell you after an edit and in a full check, which findings block and which only advise, how to quiet or raise one, and what they miss. | a finding surprises you, you want to change which checks run, or you need to know how far to trust them. | `plugin/tools/slopstop/*.py`, `tests/test_checks_*.py` |

## Decisions

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/decisions/README.md](decisions/README.md) | how decision records in docs/decisions/ are written and kept. | you are recording a new owner or coordinator decision, or looking for why something was decided. | - |
| [docs/decisions/0001-ui-workflow-answers.md](decisions/0001-ui-workflow-answers.md) | the owner's 2026-12-05/06 answers on the UI workflow (Playwright for aegis, CI-only pixel baselines) and on advisory-only Stop hooks and `&&` chains. | you change Stop hook exit codes, how a `&&` chain is judged, or plan UI test baselines. | - |
| [docs/decisions/0002-efficiency-audit.md](decisions/0002-efficiency-audit.md) | the efficiency-audit limits: `slice new` refuses Scope In over 12 files, coordinators get a larger autocompact window, one prompt slice per cycle, re-review only the new diff. | you change `slice new`, slice sizing or the re-review rule. | - |
| [docs/decisions/0003-always-merge-yourself.md](decisions/0003-always-merge-yourself.md) | that the coordinator merges its own PRs (verify, review at head and green CI still required) and that disk hygiene is enforced with `nonslop clean` and `slice close`. | you are about to merge, or change the merge hook or disk cleanup. | - |
| [docs/decisions/0004-agents-set-no-effort.md](decisions/0004-agents-set-no-effort.md) | that agents set no `effort` in their frontmatter and that context_budget.py runs on PostToolBatch. | you add an agent, set its effort, or change the context-budget hook. | - |
| [docs/decisions/0005-builders-open-ready-prs.md](decisions/0005-builders-open-ready-prs.md) | that builders open ready, not draft, pull requests, with the merge guard as the real gate. | you change how builders open PRs, the PR draft rule or the merge guard. | - |
| [docs/decisions/0006-handover-1-0-scope.md](decisions/0006-handover-1-0-scope.md) | the scope of 1.0 (complete implementation, easy install, real numbers), small PRs, the smoke API spend cap and one heavy job at a time. | you plan 1.0 work, run a smoke eval or start a heavy build. | - |
| [docs/decisions/0007-gate-config-changes.md](decisions/0007-gate-config-changes.md) | that hooks.json and other gate or config changes need no separate owner approval, and that STATE.md is kept current after each merge. | you change hooks.json or gate config, or finish a merge. | - |
| [docs/decisions/0008-experimental-surface.md](decisions/0008-experimental-surface.md) | which surface stays experimental after 1.0 prep: gate, dispatch, stats, `[profile.*]`/NONSLOP_SIDE, `[env] audio_sink` and `session_start --late`. | you change one of those entries or mark a surface entry stable. | - |
| [docs/decisions/0009-coordinator-tags-and-installs.md](decisions/0009-coordinator-tags-and-installs.md) | that the coordinator tags and installs each release after merge and green main CI, while marketplace publishing and anything public need the owner's yes. | you cut a release, tag, or publish anything. | - |
| [docs/decisions/0010-nothing-public-before-1-0.md](decisions/0010-nothing-public-before-1-0.md) | that nothing goes public (1.0 tags, releases, the live site, the portfolio link) before v1.0.0 and the owner's yes. | you are about to publish, tag a release or open the site. | - |
| [docs/decisions/0011-rules-on-by-default.md](decisions/0011-rules-on-by-default.md) | that rules are on by default and a project opts out through wire. | you add a rule, change a `[rules]` key or change what `/nonslop:wire` asks. | - |
| [docs/decisions/0012-site-and-logo.md](decisions/0012-site-and-logo.md) | the owner's instructions for the site and logo (built in parallel on a draft branch, README last) and the wording of the logo and opening animation. | you work on the logo, the website or the README rewrite. | - |
| [docs/decisions/0013-order-after-deep-pass.md](decisions/0013-order-after-deep-pass.md) | the order of work after the deep pass: smoke and A/B, then presentation, logo, website and the portfolio link. | you choose what to work on next after the audits. | - |
| [docs/decisions/0014-parallel-builders.md](decisions/0014-parallel-builders.md) | that more than one builder may run when RAM allows, set as `[slice] max_in_flight = 2` (#107). | you change `max_in_flight` or start parallel builders. | - |
| [docs/decisions/0015-coordinators-never-stop.md](decisions/0015-coordinators-never-stop.md) | that coordinators never stop for context: at the budget they update the state file and keep working (#95). | you change the context-budget hook or a coordinator's stop rules. | - |
| [docs/decisions/0016-rethink-nonslop.md](decisions/0016-rethink-nonslop.md) | the owner's call to rethink the project after the context-budget stop: a purpose audit, then a deep pass, fixed as slices with regression tests. | you want the origin of the 2026-12-12 audits. | - |
| [docs/decisions/0017-merge-policy.md](decisions/0017-merge-policy.md) | the merge policy: `coordinator = "auto"`, when the owner's "merge <n>" is needed, what "merge all PRs" means. | you are about to merge, or change the merge guard or `[merge]` settings. | - |

## Ideas

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/ideas/compaction-handover.md](ideas/compaction-handover.md) | an unbuilt idea for handing a coordinator's state across context compaction. | you work on the coordinator's state file, compaction or session resume and want the earlier thinking. | `plugin/skills/coordinator/**`, `plugin/scripts/context_budget.py`, `plugin/scripts/session_start.py`, `plugin/scripts/pre_compact.py` |
| [docs/ideas/rules-candidates.md](ideas/rules-candidates.md) | the project-agnostic rules R0 onward that are enforced or planned, with their `[rules]` opt-out keys, cost and wire behavior. | you add, change or opt out of a rule, or ask why a rule exists. | `plugin/rules/core.md`, `plugin/rules/roles.md`, `plugin/scripts/guard.py`, `plugin/tools/slopstop/slop.py`, `plugin/templates/nonslop.toml`, `plugin/skills/wire/**`, `plugin/scripts/*.py`, `plugin/tools/slopstop/**`, `.github/workflows/*.yml` |
| [docs/ideas/ui-workflow.md](ideas/ui-workflow.md) | a planned, unbuilt workflow for UI projects: baselines, structure diffs, PRECEPTS.md and DESIGN.md, and the owner's 2026-12-06 decisions. | you plan UI slices or touch the wiring of UI projects (aegis, Overgrown). | - |

## History

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [docs/history/audit-2026-12-12.md](history/audit-2026-12-12.md) | the purpose audit of 2026-12-12 that followed the coordinator's context-budget stop, with findings, fixes and status. | you want the reason behind a change made in 0.2.51-0.2.58 or need to check whether a finding was fixed. | - |
| [docs/history/audit-2026-12-12b.md](history/audit-2026-12-12b.md) | the second, deep-pass audit of 2026-12-12 (hooks, agent texts, slop checks, gates, verify, CLI, guard), with finding IDs and status. | you want the reason behind a change made in 0.2.59-0.2.61 or need to check a finding ID. | - |
| [docs/history/handover-1.0.md](history/handover-1.0.md) | the 2026-12-11 handover for the 1.0 push: goal, rules for the work, platform facts and phases. | you need the original scope and constraints of the 1.0 work. | - |
| [docs/history/handover-big-bets.md](history/handover-big-bets.md) | the 2026-12-30 handover of the nine unfinished big-bets branches: goal, state, measurements, open findings and order of work. | you continue any `claude/big-bets-*` branch. | - |
| [docs/history/handover-big-bets-followup.md](history/handover-big-bets-followup.md) | the 2026-12-31 additions to the big-bets handover: which public benchmarks fit nonslop, what was measured on them, CI results of the nine branches and corrections. | you continue any `claude/big-bets-*` branch or plan a benchmark run. | - |

## Project files

| Doc | Covers | Read when | Code |
|---|---|---|---|
| [CONTRIBUTING.md](../CONTRIBUTING.md) | how to report bugs and false findings, run the tests (`python3 tests/run_all.py`) and send a pull request. | you want to change the project or report a problem with it. | `tests/run_all.py`, `.nonslop.toml` |
| [SECURITY.md](../SECURITY.md) | how to report a security problem, and what the guard and a project's `.nonslop.toml` can and cannot do. | you found a way past a check, or you are about to run agents in a repository you did not write. | `plugin/hooks/hooks.json` |
| [CHANGELOG.md](../CHANGELOG.md) | every released version with what changed and the `Upgrade:` steps for wired projects. | you release a version, upgrade an installed copy, or need to know when something changed. | `plugin/.claude-plugin/plugin.json` |
| [THIRD_PARTY.md](../THIRD_PARTY.md) | the third-party code and licenses the repository includes. | you add or update vendored code. | - |
| [tools/cloud/README.md](../tools/cloud/README.md) | tools/cloud/setup.sh, the author's cloud-session setup script, and what was measured in Claude Code cloud sessions. | you set up the plugin in a cloud session or wonder why cloud behaves differently from the laptop. | `tools/cloud/setup.sh` |
| [eval/smoke/REPORT.md](../eval/smoke/REPORT.md) | the results of the nonslop smoke eval (with vs without the plugin, a rules-only ablation, cost, false blocks), how far the numbers can be trusted, and how to recompute them from the committed data. | you quote a smoke eval number, judge whether the plugin helps, or rerun the statistics. | `eval/smoke/**` |
| [eval/bench/README.md](../eval/bench/README.md) | `eval/bench/`: seven Claude Code setups compared on SlopCodeBench, pins, commands, evidence and limits. | running or changing the benchmark, or reading its numbers. | `eval/bench/**` |
| [tests/install/README.md](../tests/install/README.md) | tests/install/clean_install.sh, which checks the README's install in a clean container. | you change the install steps or the plugin layout and need to run the clean-install check. | `tests/install/clean_install.sh` |
| [plugin/tools/slopstop/README.md](../plugin/tools/slopstop/README.md) | slopstop, the stdlib-Python slop checker the plugin runs, and what runs where. | you change or run slopstop (`nonslop check`) on its own, outside the coordinator workflow. | `plugin/tools/slopstop/**` |
