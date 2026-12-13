# Builders open ready prs

> **Covers:** that builders open ready, not draft, pull requests, with the merge guard as the real gate. **Read when:** you change how builders open PRs, the PR draft rule or the merge guard.

Date: 2026-12-11

**Decision:** coordinator (#79): builders open pull requests ready, not draft: REST cannot un-draft and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate.

Why: REST cannot un-draft a pull request and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate.
