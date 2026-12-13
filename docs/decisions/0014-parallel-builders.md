# Parallel builders

> **Covers:** the decision of 2026-12-12 titled "Parallel builders", with its text and reason. **Read when:** you are about to change or contradict this decision, or need to know why it was made.

Date: 2026-12-12

**Decision:** owner: more than one builder is fine when RAM allows (past OOMs with parallel Rust/Android builds) -> `[slice] max_in_flight = 2` (#107).

Why: past OOMs with parallel Rust/Android builds, so the limit is set to what RAM allows.
