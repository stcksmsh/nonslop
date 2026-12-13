# Builders open ready prs

> **Covers:** the decision of 2026-12-11 titled "Builders open ready prs", with its text and reason. **Read when:** you are about to change or contradict this decision, or need to know why it was made.

Date: 2026-12-11

**Decision:** coordinator (#79): builders open pull requests ready, not draft: REST cannot un-draft and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate.

Why: REST cannot un-draft a pull request and GitHub refuses to merge a draft; the merge guard (verify + review at head + green CI) is the real gate.
