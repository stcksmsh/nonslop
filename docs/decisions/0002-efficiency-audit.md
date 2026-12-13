# Efficiency audit

> **Covers:** the efficiency-audit limits: `slice new` refuses Scope In over 12 files, coordinators get a larger autocompact window, one prompt slice per cycle, re-review only the new diff. **Read when:** you change `slice new`, slice sizing or the re-review rule.

Date: 2026-12-10

**Decision:** owner 1A 2A 3A (efficiency audit): `slice new` refuses Scope In over 12 files without --force; coordinators only get a larger autocompact window; one prompt slice per cycle, re-review only the diff since the last reviewed sha.

Why: not recorded
