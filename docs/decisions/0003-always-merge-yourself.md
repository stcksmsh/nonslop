# Always merge yourself

> **Covers:** that the coordinator merges its own PRs (verify, review at head and green CI still required) and that disk hygiene is enforced with `nonslop clean` and `slice close`. **Read when:** you are about to merge, or change the merge hook or disk cleanup.

Date: 2026-12-10

**Decision:** owner: "Always merge yourself"; the merge hook still requires verify + review at head + green CI. Disk hygiene enforced (`nonslop clean`, `slice close`; never --force, never unsaved work).

Why: not recorded
