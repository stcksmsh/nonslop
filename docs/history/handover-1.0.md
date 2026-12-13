# nonslop 1.0: handover for the nonslop coordinator (2026-12-11)

> **Covers:** the 2026-12-11 handover for the 1.0 push: goal, rules for the work, platform facts and phases. **Read when:** you need the original scope and constraints of the 1.0 work.

Goal from Kosta: nonslop 1.0 = complete implementation, easy install, and real numbers that prove the harness. Order: finish the implementation first, then a smoke eval on the API key, then decide on a pilot.

Platform facts below were read from Claude Code docs/changelog up to 2.1.345 on Dec 11; items marked (unverified) need a check before you build on them.

## Rules for this work
- You are the one nonslop coordinator on the laptop. Subagents are fine; keep RAM in mind, one heavy job at a time.
- Small PRs. Merge yourself after a clean separate reviewer pass and green CI.
- Tags, releases, marketplace publishing, and anything public need Kosta's yes. No publicity before 1.0.0.
- API spend: the smoke is capped at $100 total (`--max-cost-usd`). Anything larger (pilot ~$150-400, full ~$3.5-9k) needs his yes first.
- Update docs/STATE.md (stale since Dec 7) as you go.

## Phase 1: complete the implementation (do first, in this order)
1. SubagentHandback deny loses reports. Claude Code retries a denied SubagentHandback only 3 times, then the builder ends without delivering. slop_stop / done_check on PreToolUse:SubagentHandback can hit that. Fix: allow on the 3rd try with findings attached, or move these checks to SubagentStop. Add a test.
2. `nonslop init` writes env.CLAUDE_CODE_AUTO_COMPACT_WINDOW, which overrides the user's /autocompact. Write the autoCompactWindow settings key instead (needs CC >= 2.1.296).
3. GraphQL gh calls left in agent text: agents/reviewer.md (gh pr view, gh pr diff) and skills/coordinator/SKILL.md step 10 (gh pr checks --watch). Switch to gh api REST or git diff, same as the 0.2.39 guard fix.
4. Context budget. Hooks now receive context_window.context_window_size and model (2.1.345, changelog only, unverified). Use it in context_budget.py instead of chars/4 when present, fall back otherwise. Consider moving the check to PostToolBatch (fires once per batch). Re-check the 200k default: CC's default window is now ~400K on 1M models (2.1.334); keep 200k only if you can state why.
5. Manifest. Add engines: {"claude-code": ">=<lowest version you need>"} (onFailure 2.1.295, SubagentHandback 2.1.271, autoCompactWindow 2.1.296) and network.hosts: ["api.github.com"].
6. Agent frontmatter. Use effort, maxTurns, skills (preload rules instead of SubagentStart injection where simpler). Optional: monitors/monitors.json for CI watching instead of background gh pr checks --watch.
7. Easy install, 2 steps, documented and tested on a clean machine: marketplace plugin install + /nonslop:wire; and the claude.ai account-plugin path (works since 0.2.37 moved bin/ to cli/).
8. Freeze the surface for 1.0: list every hook, skill, agent, config key and CLI command in one doc; anything not on it is removed or marked experimental.

Already checked fine: no hook path escapes the plugin dir with ../; plugin agents don't use ignored fields.

## Phase 2: smoke eval (after Phase 1 merges, $100 cap)
- Tool: built-in `claude plugin eval` (CC 2.1.269). Runs each case WITH and WITHOUT the plugin (3 runs each by default), reports the delta, supports --max-cost-usd and scaffold_script git fixtures. Limits: claude -p, empty sandbox, no network, project settings not loaded. So it tests slopstop, guard and done-check, not the PR/CI flow. Docs: https://code.claude.com/docs/en/plugin-evals.md
- Build a small suite: seeded-slop fixtures (each with a known planted problem), regex/file graders, W/OUT baseline. Rerunnable per release in CI.
- Report: per case WITH vs W/OUT, tokens, $ spent, wall time, and what the smoke can't show.

## Phase 3: pilot and full run (only on Kosta's yes)
- Tasks: SlopCodeBench (36 problems, 196 checkpoints, hidden tests; license and harness completeness unverified; github.com/SprocketLab/slop-code-bench) + ~20 replayed kabl/aegis slices (brief in, merged PR as reference).
- Arms, same model/effort: A plain Claude Code, B slopstop hooks only, C full nonslop.
- Metrics: hidden-test pass rate; verbosity/erosion scored by a detector other than slopstop; blinded LLM judge on mergeability (METR rubric), checked against a human on 30 samples; tokens, $, wall time, owner interventions.
- Pilot: 8 problems x 1 seed x 2 arms, est. $150-400. Full: 196 x 3 x 3, est. $3.5-9k (unverified).
- Output: a private one-page write-up with the numbers. Nothing public.

## Peers (not urgent)
slopmop (baseline snapshots, letter grades, also a Claude plugin); aislop already evaluated in eval/aislop (11/100 precision on kabl).
