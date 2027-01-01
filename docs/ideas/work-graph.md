# Work graph and agent roles: design

> **Covers:** how a big goal becomes ordered slices, and which agents do which job. **Read when:** you build the work graph, or are about to add an agent role. **Status:** the owner asked for a work graph after the guard switch (2027-01-01); the owner approved this design the same day. Nothing is built yet.

Written 2027-01-01 from a read of GSD, Beads, Task Master, Spec Kit, BMAD, superpowers and CCPM. Two claims were checked again at the source and are marked (checked). The others come from one reader's report: open the link before relying on one.

## Design

Planned slices are lines in the state file's `## Next`. There is no second state file, and a slice record still exists only from dispatch.

    - slice/api | after: slice/schema (User table) | in: src/api/**

- **`after` carries the reason**, that is, what this slice uses from the earlier one. After a merge, the coordinator compares what was delivered with the reasons on the outgoing edges.
- **One new command, `nonslop plan`.** It reports cycles, unknown or duplicate names and unreadable lines, then prints what is ready, what is waiting and on what, and what is in flight. `slice new` also refuses a planned slice whose `after` is not merged.
- **Ready is computed, never stored.** Every `after` slice is merged, no scope overlaps an open slice, and a `max_in_flight` place is free. Anything unreadable or unknown is an error, never ready.
- **A brief is written only when its slice is ready**, from merged code. Later slices stay one line.

Estimate: about 150 lines without tests, written in Go.

## Flow

1. A small job (one or two slices, no edges) uses no graph and no plan review.
2. Otherwise one planner drafts the lines and checks them itself: does every part of the goal map to a slice, do the names match, which likely failures does no slice test?
3. `nonslop plan` must be clean.
4. One fresh review of goal and split together, only for about four or more slices with edges, or work that is hard to reverse. The reviewer shows one row per pair of slices that share a file or an interface, so an unread part is visible.
5. Dispatch ready slices. After each merge, run `nonslop plan` again.

**Stop rules**

- A second plan review happens only when the first found a blocker, and covers only that blocker. Then the coordinator decides.
- A failed slice keeps the existing redispatch limits. Slices after it wait; the rest continue.
- Only unstarted slices downstream are re-planned. A second re-plan of the same part parks it.
- Nothing ready and nothing in flight: print why.

## Roles

Four roles: coordinator (main session), planner, builder, reviewer. A job becomes its own agent only if it needs fresh eyes on work it did not make, other permissions, or its own context because it reads a lot, and only if that is worth its cost. Security, tests, docs and performance are checklists loaded into one of the four.

- **Planner:** start with Claude Code's built-in read-only `Plan` agent. Add our own agent file only if that falls short. One planner per goal.
- **Reviewer:** also reviews plans, in a separate fresh run with its own checklist.
- **Design and UI:** the weak spot. The reviewer sees only captures the builder made. For UI slices it should open the live page itself. If that needs wider permissions, it becomes a separate agent.

## Evidence

- superpowers measured its plan-review loop at about 25 minutes extra with "identical quality scores" over 5 versions with 5 trials each, and replaced it with a self-check of about 30 seconds (checked: [release notes](https://raw.githubusercontent.com/obra/superpowers/main/RELEASE-NOTES.md)). These are its own evals; they may not hold for large goals with many slices.
- Anthropic kept planner and evaluator in its harness because without the planner the generator under-scoped. It reports no run without one. The planner cost $0.46 of $124.70. The evaluator used the live page through a browser, and was overhead on tasks the model handled alone (checked: [article](https://www.anthropic.com/engineering/harness-design-long-running-apps)).
- Edges with a reason, and thin later entries: [BMAD](https://raw.githubusercontent.com/bmad-code-org/BMAD-METHOD/main/skills/method/bmad-agent-po/references/slice.md).
- Wrong "ready" answers: a GSD plan with unreadable metadata was [listed as ready](https://github.com/open-gsd/gsd-core/issues/7713); CCPM [hid tasks whose dependencies had closed](https://github.com/automazeio/ccpm/issues/1027).
- A plan recheck in GSD [passed after reading 4 of 13 plans](https://github.com/open-gsd/gsd-core/issues/7859).

## Left out

- **Plan-review loops:** see the measurement above.
- **Stored wave numbers:** they go stale, and waiting for a whole wave delays slices that are ready.
- **A conflicts field:** overlap is already computed from Scope.
- **A database or issue tracker:** a Beads user reported [at least 9.5 hours](https://github.com/gastownhall/beads/issues/2938) lost to setup and upgrades.
- **Separate spec, research and plan files:** 22 GSD planner sessions each loaded [about 452 KB](https://github.com/open-gsd/gsd-core/issues/5980).
- **Persona agents:** GSD has about 36 agents; BMAD [folded several roles into one](https://github.com/bmad-code-org/BMAD-METHOD/releases/tag/v6.3.0).

## Open

- No independent study was found that a dependency graph improves results. Trial: run the remaining Go port slices this way by hand, and note each time the graph changes a decision.
- `max_in_flight` defaults to 1, so the graph gives order but no parallel work until it is raised.
- Task Master is under MIT plus the Commons Clause: take ideas only, no code. When this is built, credit BMAD, superpowers and the GSD planning side in `THIRD_PARTY.md`.
