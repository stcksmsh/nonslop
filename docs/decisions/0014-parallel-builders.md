# Parallel builders

> **Covers:** that more than one builder may run when RAM allows, set as `[slice] max_in_flight = 2` (#107). **Read when:** you change `max_in_flight` or start parallel builders.

Date: 2026-12-12

**Decision:** owner: more than one builder is fine when RAM allows (past OOMs with parallel Rust/Android builds) -> `[slice] max_in_flight = 2` (#107).

Why: when RAM allows (past OOMs with parallel Rust/Android builds).
