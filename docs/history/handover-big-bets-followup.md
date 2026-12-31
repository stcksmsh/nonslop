# Big bets: follow-up to the handover (2026-12-31)

> **Covers:** the 2026-12-31 additions to the big-bets handover: which public benchmarks fit nonslop, what was measured on them, CI results of the nine branches and corrections. **Read when:** you continue any `claude/big-bets-*` branch or plan a benchmark run.

Read [handover-big-bets.md](handover-big-bets.md) first. This page adds what it left out. The web pages below were read on 2026-12-31.

## The benchmark planned for January is ReviewBench

It is not a contest and not Kaggle. No prize is mentioned, and it does not test harnesses. The owner dropped the Kaggle contest on 2026-12-31; do not raise it again. No January contest for coding harnesses was found.

| | ReviewBench | SlopCodeBench |
|---|---|---|
| Tests | an AI code reviewer | a coding agent, model and harness together |
| Task | read one pull request, write findings | extend one codebase over several checkpoints |
| Scores | findings matched against known bugs | hidden tests, erosion, verbosity, cost per checkpoint |
| Size | 219 pull requests | 36 problems, 196 checkpoints |
| Fits | only the bug finder (`claude/big-bets-prove`) | nonslop as a whole |
| Our code | `eval/reviewbench/` on `claude/big-bets-prove` | `eval/bench/` on `main` |

**Recommendation:** use SlopCodeBench as the main score, plain Claude Code against Claude Code with nonslop. Use ReviewBench only for the bug finder. Neither covers undo, false refusals by the guard, or delay per tool call; those need our own measurements.

Every paid run needs the owner's yes, and the owner starts it.

## ReviewBench

Run by GitHub: [repository](https://github.com/review-bench/ReviewBench), [leaderboard](https://review-bench.ai), [plan for 1.0](https://github.com/review-bench/ReviewBench/discussions/147).

- **Timing:** "Final submissions are paused until ReviewBench 1.0", planned for January 2027 with new data and a new judging method. No day is given. Test runs and onboarding requests still work, more slowly.
- **Entry (rules of the current version, read 2026-12-27):** a container pinned by digest, network limited to declared hosts, our own model key, 3 rounds over all 219 pull requests, and a maintainer's approval.
- **Leader on 2026-12-27, high-severity bugs:** F1 83.0, precision 92.0%, recall 75.6%.

Our trial of 2026-12-27 was not an official score:

- It used 10 pull requests drawn at random from the 64 that have known high-severity bugs.
- Two reviewers together found 22 of 27 high-severity bugs (81%; 95% range 63-92%). Alone they found 21 and 20, so the second one added a single bug.
- Together they found 69% of medium and 40% of low bugs, below the leader's 72% and 52%.
- Precision on high-severity bugs was not measured, so there is no F1 to compare.
- It cost $2.31-3.24 per pull request, or about $1,500-2,100 for a full entry at that rate.
- The reviewers only read code. The present `prove` code, which also runs it, has no score.

This supports "worth finishing", not "would come first".

**To fix on `claude/big-bets-prove`:** `eval/reviewbench/` names the repository `review-bench/review-bench`, which returns 404. The right name is `review-bench/ReviewBench`. It stands in `README.md`, `entry.py` and `score.py`, and the clone command and the `--bench` folder name depend on it. The address `score.py` builds from `review-bench/<name>` is a different one, for the benchmark's copies of the reviewed projects; leave it. Recheck the container contract once 1.0 is out.

## SlopCodeBench

[Leaderboard at Snorkel](https://snorkel.ai/leaderboard/slopcode-bench/), [scbench.ai](https://www.scbench.ai/leaderboard), [runner](https://github.com/SprocketLab/slop-code-bench). How we run it: [eval/bench/README.md](../../eval/bench/README.md).

**No way to submit a result was found**, neither on the two sites nor in the runner's README and CONTRIBUTING. New agents are added as adapters by pull request; Claude Code plugins are not mentioned. Plan on publishing our own comparison. Ask the maintainers about a listing only with the owner's yes.

Some rows from Snorkel's table. Strict, isolated and core are its three solve rates; for erosion and verbosity, lower is better:

| Setup | Strict / isolated / core % | $ per checkpoint | Erosion | Verbosity |
|---|---|---|---|---|
| GPT 5.6 Sol, Codex, xhigh (first) | 14.29 / 32.14 / 70.92 | 3.84 | 0.658 | 0.376 |
| GPT 6 Astra, Codex, xhigh (second) | 16.33 / 31.63 / 69.39 | 3.87 | 0.559 | 0.158 |
| Opus 5.5, Claude Code, medium (third) | 14.29 / 29.59 / 73.98 | 0.99 | 0.700 | 0.347 |
| Opus 5.5, Claude Code, xhigh | 12.76 / 27.55 / 71.94 | 4.17 | 0.495 | 0.240 |

Even the best solve about one checkpoint in six strictly, so there is room to gain.

Our pilot of 2026-12-22: one problem (`dag_execution`), three checkpoints, one run per setup, Sonnet 5.6, nonslop 0.2.114:

| | Plain | nonslop |
|---|---|---|
| Hidden tests passed, by checkpoint | 32/33, 38/41, 48/51 | 32/33, 39/41, 47/51 |
| Tests in total | 118/125 | 118/125 |
| Lines of code at the end | 3,516 | 2,789 |
| Erosion at the end | 0.528 | 0.469 |
| Verbosity at the end | 0.212 | 0.224 |
| Cost | $2.57 | $2.56 |

Same tests and cost, 21% less code. One run each proves nothing either way, and it cannot be set beside the leaderboard, which covers all problems and other models.

Next steps, in order:

1. Merge the first improvements, then pin the benchmark to that release and run the free checks.
2. Ask for the nonslop-only rerun of `dag_execution`, twice, about $5. This problem is for tuning only.
3. Ask for the main run on problems nobody here has looked at, about $85 by the plan of 2026-12-22. Run every setup fresh, and publish the numbers whichever way they fall.

## CI on the nine branches

Results for the commits pushed on 2026-12-30. Green means the tests passed, not that the branch was reviewed.

| Branch | CI | What failed |
|---|---|---|
| `run`, `queue`, `keep`, `simplify` | green | - |
| `checks` | red | `test_selftest_hermetic.py`: three checks, among them "selftest passes without fake tools" |
| `guard` | red | tests expect `git branch -f`, `git branch -M`, `git checkout -B` and `git switch -C` to be allowed in some cases; the guard refuses them |
| `prove` | red | `test_sandbox.py`: bwrap's time limit took 21 seconds; `test_prove.py`: "proofs see no secret, no key and no home" |
| `undo` | red | `test_undo_mysql.py`: starting `mysqld` failed |
| `service` | red | `test_service_` action, billing, crashes, review, trust and upkeep |

The causes were not investigated. Look first at the `prove` secrets test: that branch runs other people's code.

## Since the handover

Another session works on `claude/amazing-hypatia-yiht8w`; its `docs/STATE.md` is newer than the one here. Read it before starting, so the same work is not done twice.

- Item 1 (fewer slop suggestions) is pull request #232, 0.2.125. That file records a clean review and green CI at 85eb7ef, waiting for the owner to merge.
- Its order after that: first-use texts, gate tests, `gh api` holes in the guard, the Rust rule, false refusals, then `prove`.

## Corrections

- The handover called the 10 ReviewBench pull requests "hand-picked". They were drawn at random. Corrected there.
- The big-bets page said nonslop could be first on ReviewBench and gave speed and cost gains as if they were known. Those were targets, not measurements. Do not quote them.
