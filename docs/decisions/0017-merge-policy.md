# Merge policy

> **Covers:** the merge policy: `coordinator = "auto"`, when the owner's "merge <n>" is needed, what "merge all PRs" means. **Read when:** you are about to merge, or change the merge guard or `[merge]` settings.

Date: not recorded

**Decision:** Merge policy: `coordinator = "auto"` for nonslop; the classifier wants the owner's "merge <n>" per PR in the conversation unless he gave a standing permission. "merge all PRs" = every PR passing verify + review + CI. Owner on RC: everything inline or as a file.

Why: not recorded
