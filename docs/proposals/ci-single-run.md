# Proposal: one CI run per commit

> **Covers:** the patch that stops CI from testing the same commit twice, what happens in each odd case, the larger alternative that was tried and what each of the two loses. **Read when:** you decide on, apply or review that change to the CI workflow.

**The cost first: with this patch, a push without a pull request is no longer tested.** That was 6 of 112 pushes in the sample below. If those must stay tested, there is [a larger alternative](#the-alternative-that-keeps-testing-every-push).

The patch is [ci-single-run.patch](ci-single-run.patch). It is a proposal: the workflow itself is unchanged. To apply it, on a new branch from `main`:

```
git apply --check docs/proposals/ci-single-run.patch
git apply docs/proposals/ci-single-run.patch
```

The first command changes nothing and only says whether the patch fits. It has **not** been run yet (see [What was tested](#what-was-tested)).

## The problem, measured

CI starts on every push to a `claude/` branch and again for that branch's pull request, so one commit is tested twice.

Read from the GitHub Actions API on 2026-12-27, for the time since 2026-12-21 22:04 UTC (the oldest pull request run in the sample):

| What | Result |
|---|---|
| pushes to branches other than `main` that started CI | 112 |
| of those, the same commit also had a pull request run | 106 |
| of those 106, the second run was created within 30 s of the first | 103 (the others: 157, 218 and 523 s) |
| pushes whose commit never had a pull request run | 6 |
| time taken by the 106 duplicate push runs, added up | 15.7 hours |
| median length of one of them | 9.4 minutes |

This is five days of one repository and says nothing about others. It is run time on GitHub's machines, not time anybody waited.

## What the patch does

1. CI starts for pull requests to `main`, for pushes to `main`, and by hand. It no longer starts for pushes to other branches. Rule R5 in [rules-candidates.md](../ideas/rules-candidates.md) asks for the same.
2. On `main`, a newer push no longer cancels the run of an older one. Every commit there is tested to the end.
3. The `check` job gets a limit of 30 minutes. The longest of the last 256 successful push runs took 11.1 minutes; GitHub's own limit is 6 hours.

The steps, the job's name `check` and the tests are the same as before. No new job, no new permission, no wait.

## What it loses

- **A push without a pull request is not tested by itself.** That was 6 of 112. To test one, open a draft pull request, or start CI by hand for the branch (`gh workflow run ci.yml --ref <branch>`).
- **The branch alone is no longer tested**, only its merge with `main`, which is what a pull request run checks out. The difference is a branch that works only together with something newer on `main`. This repository's branch rule already requires a branch to be up to date with `main` before it merges, and then the two are the same.

Nothing gets into `main` with less testing than before: `check` is a required check there (read from the branch rule on 2026-12-27), and a missing, waiting, failed or cancelled required check stops a merge.

## Odd cases

| Case | What happens | Commit without a result? |
|---|---|---|
| A push without a pull request | No run. Opening the pull request starts one. | Until then, yes. It cannot merge, because it has no pull request. |
| A pull request from a fork | One pull request run, as before. | No |
| A push to `main`, a run by hand | One full run, never cancelled on `main`. | No |
| A newer push to the same pull request | It cancels the older run, as before. | The older commit only. The newer one is what can merge, and it has its own run. |
| Somebody cancels the run by hand, or its machine is lost | `check` says cancelled, and the merge is blocked. | Yes, until "Re-run jobs" or the next push. Before, the push run could still have given a result. |
| The run never finishes | It is stopped after 30 minutes, and `check` does not pass. | As in the line above. |
| The pull request is closed during the run | The run goes on. Reopening starts a new one. | No |
| The pull request is retargeted away from `main` during the run | The run goes on, and its result is about the merge with `main`. CI does not cover other targets, before or after. | No |
| A pull request to another branch is retargeted to `main` | No run starts by itself, so `check` is missing and the merge is blocked. Closing and reopening the pull request, or a push, starts it. Before, the push run had already given a `check`. | Until then, yes |
| The pull request conflicts with `main` | GitHub starts no pull request run. The push that solves the conflict gets one. | Until then, yes. It cannot merge with a conflict either. |

In every line with a "yes" the required check is missing or not green, so the merge waits. No line gives a green `check` without a test run.

Starting CI also when a pull request is edited would close the retarget case. It is left out because every change to a title or a description would then start a full run too.

## The alternative that keeps testing every push

A second design was written and tried: the triggers stay, and a small first job on each branch push asks GitHub whether a pull request run of the same commit has a `check` job that is waiting, running, passed or failed. If so, the push run leaves the tests out. In every other case, an error included, the push is tested.

| | The patch | The lookup |
|---|---|---|
| Duplicate runs ended, in the sample above | 106 of 106 | 103 of 106, when the lookup waits 45 s |
| A push without a pull request | not tested by itself | tested |
| A pull request retargeted to `main`, or in conflict | no `check` until it is reopened or pushed to | `check` from the push run |
| The run cancelled by hand | `check` cancelled until re-run | the same: the push run has stood down by then |
| Wait added to each push run | none | up to 45 s of pauses, plus the requests and starting a second machine (not measured). 86 of the 106 second runs existed within 5 s. |
| Permission | as now | `actions: read` and `contents: read` for the workflow's own token, no secret |
| Can `check` be green without a test? | no | not in the design, but see below |
| Size | 3 lines changed, 3 added | one more job, about 40 lines |

The lookup is not proposed because of the line before last. Its testing job depends on another job, and GitHub counts a job that is skipped as passed. The design avoids that by giving the job another name whenever it leaves the tests out. If the whole run is cancelled at the moment between the two jobs, though, the second one is skipped, and which name GitHub then shows could not be found out here. A required check should not rest on that. The patch has one job that is never skipped.

If a test for every push matters more than this, say so, and the lookup can be made into a patch.

## What was tested

- The changed workflow was made as a scratch copy. It parses as YAML, its triggers and settings read as described, and its steps are equal to the current ones.
- The patch holds the same lines as the difference between that copy and the current workflow. **Applying it was not tried**, not even with `git apply --check`: the project's own guard refuses that command for an agent, because it touches the workflow.
- The lookup's script was run against a stand-in for `gh`, with three answers recorded from this repository (a passed run, no run, a cancelled run) and nine made-up ones (an error, a request that hangs, a run that appears late, a check that is waiting, running without end, failed, skipped, timed out, or not there yet). It stood down only for a check that was waiting, running, passed or failed.

Only real runs on GitHub can show that the settings do what they say. After applying the patch, look at these:

1. The pull request that brings it in has one CI run, not two, and lists `check` as required.
2. A second push to that pull request cancels the first run.
3. After the merge, the run on `main` starts, and another merge shortly after does not cancel it.
