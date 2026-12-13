# UI dev workflow (planned, not built)

> **Covers:** a planned, unbuilt workflow for UI projects: baselines, structure diffs, PRECEPTS.md and DESIGN.md, and the owner's 2026-12-06 decisions. **Read when:** you plan UI slices or touch the wiring of UI projects (aegis, Overgrown).

Agreed 2026-12-06 between the web planner and the coordinator, from the planner's plan (at `f98f431`) and its reply to the coordinator's corrections. Owner decisions made 2026-12-06 (end of file). Phase 0 is done (#40, eval/usage/REPORT.md "UI work (Phase 0)"); every later phase is gated on an owner decision.

## Principles

- Regression, not convergence: an approved look becomes a baseline. No mockup matching.
- Trees before pixels: diff the UI's own structure (AccessKit, Compose semantics) as text. Pixels only against the project's own baselines.
- Every precept that can be a test or a lint rule becomes one. The rest goes into the reviewer's capture checklist with precept IDs.
- Hooks spend zero tokens. Baselines are gate files, and only the owner re-baselines them.
- Precepts and design docs reach UI slices through the brief (precept IDs + doc paths), not through a skill or CLAUDE.md. Evidence: arXiv:2602.11988, always-loaded context files cost 20%+ more with no success gain.

## Per project

- `docs/PRECEPTS.md` (invariants, ranked "X over Y" with IDs, anti-goals, worked conflicts; at most ~60 lines) and `docs/DESIGN.md` (tokens, components, golden screens).
- `[ui]` in `.nonslop.toml`: `paths`, the check commands, `baselines` (protected). The exact keys follow the `[slop]`/`[verify]` conventions.

## Phases

0. **Measure** (read-only): UI PRs per project, found by `gh pr list --state merged --json files` matched against `[ui].paths` and joined with slice records, from each project's first slice to today. Hand-sample the owner's look bounce-backs: all UI PRs if there are 20 or fewer, else the 20 most recent, with a count and one quoted line each. Output goes to `eval/usage/REPORT.md`. Near-zero bounce-backs means pixels drop in priority.
1. **Docs:** templates for PRECEPTS.md and DESIGN.md; the brief gains `Precepts touched:`; the reviewer cites precept IDs; the wire skill scaffolds both docs.
2. **Token lint:** ast-grep rule files for the existing slopstop runner. If ast-grep cannot express a rule, a small Python check. Colours first, sizes only after colours reach 80% precision. Advisory until then.
   - Compose: `Color(0x..)`, literal `.dp`/`.sp` outside `ui/theme/`.
   - aegis: a literal colour in `styles.css` outside `:root` definitions, or in `app.js`/`extras.js` inline styles. `var(--…)`, `transparent`, `currentColor` and `inherit` are allowed.
   - egui: `Color32::from_rgb/from_hex` and literal sizes outside the theme/style modules.
3. **Tree dump + invariants:** normalised `{role, name, bounds, parent}`, diffed as text. Invariants:
   - every control has a role and a name;
   - labels are not clipped;
   - no overlapping siblings where the layout forbids it;
   - hit targets are at least 48 dp / ~7 mm.
   kabl adds: modules on the HP grid, ports inside panels, a hit-test at each port centre. Patch-model invariants go in model tests.
4. **Pixels, CI-only baselines** (pinned runner image). Locally, builders run only tree + invariants + lint. Re-baselining is a workflow_dispatch job: it uploads old/new/diff, the owner approves, and the change goes through `## Gate files`. Renders must be identical twice in a row, with per-scene thresholds.
   - Overgrown: Roborazzi (Robolectric ≥ 4.10, Compose).
   - aegis: Python Playwright (WebKit) on the static frontend, with the Tauri global stubbed via `add_init_script`. tauri-driver is for a few real-app smoke tests later, not for pixels.
   - kabl: egui_kittest 0.35.x (`wgpu` + `snapshot`; check the 0.35 threshold API names), or the existing xvfb capture with odiff/dify. Whichever renders identically on CI wins.
5. **Wiring:** UI checks run as PreToolUse on `SubagentHandback` only when the diff touches `[ui].paths`. If the kabl suite takes more than ~60–90 s, they move to `slice verify`. Output: the top 5 findings + a count.

## Facts (2026-12-06)

- kabl:
  - `crates/ui/tests/accesskit.rs` already checks role + name and dumps the tree (`KABL_DUMP_TREE`, no bounds).
  - `tools/examples/accesskit_capture.rs` captures stills under xvfb.
  - The `snapshots` files are the patch-recall feature, so visual tests are named `visual` (`crates/ui/tests/visual.rs`). The PNGs under `docs/` are design captures, not baselines.
  - Themes = `FACE_STYLES` (`line_solid|outline|graphite|aluminium`, `style/solid.rs:21`) × dark/light; accent only where it changes layout.
- aegis: Tauri 2, plain `apps/ui/frontend/` (no package.json).
- Overgrown: Compose, `docs/DESIGN.md` exists, active.

## Order

1. Overgrown
2. aegis
3. kabl, after its 1.0 scope settles. Phase 3 comes before Phase 4 there.

## Owner decisions (2026-12-06)

- Python Playwright for aegis.
- CI-only pixel baselines.
- `[ui].paths`: Overgrown `app/src/main/kotlin/com/kostavukicevic/plants/ui/**`, `app/src/main/res/{values*,drawable*}/**`; aegis `apps/ui/frontend/**`; kabl `crates/ui/src/**`.
- PRECEPTS.md per project: a builder drafts it, the owner edits and approves. Still open: the content.
