# Decisions

> **Covers:** how decision records in docs/decisions/ are written and kept. **Read when:** you are recording a new owner or coordinator decision, or looking for why something was decided.

One file per decision, named `NNNN-short-slug.md`, numbered in date order from 0001 (the next free number goes to the new one). Each file has:

- an H1 with the decision's title,
- `Date: YYYY-MM-DD`,
- `**Decision:**` what was decided, in the owner's words where they were quoted, and the PR number if there is one,
- `Why:` the reason, or `Why: not recorded` when none was written down. Do not invent one.

[docs/STATE.md](../STATE.md) keeps only a one-line pointer per decision (date, short name, file), not the text. A decision that is replaced stays in place; the new file says which one it replaces.

The files 0001 to 0017 were seeded from the "Decisions" section of docs/STATE.md as it was on 2026-12-12. 0017 had no date there.
