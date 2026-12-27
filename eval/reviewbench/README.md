# The reviewer on ReviewBench

> **Covers:** `eval/reviewbench/`: the container that runs `nonslop prove` under ReviewBench's rules, its manifest, and the script that scores the 25-task practice set. **Read when:** measuring the reviewer, or changing how it is entered in the benchmark.

[ReviewBench](https://github.com/review-bench/review-bench) gives a reviewer one
pull request per container and compares its findings with a list of known ones.
No score has been measured yet. What `score.py` prints is our own, unofficial
score, never a ReviewBench result: say so wherever you quote it.

| File | What it is |
|---|---|
| `Dockerfile` | the container: the reviewer, Claude Code, and tools for Python, Node, Go, Rust, Java, Ruby and PHP |
| `entry.py` | what the container runs: reads the mounted pull request, writes the findings file |
| `nonslop-prove.json` | the manifest. The image digest is a placeholder until an image is published |
| `score.py` | scores findings files on the practice set |

## Rules for using it

- Practise only on the 25 tasks in `corpus/test`. Do not open `golden/`: it holds
  the answers to all the others. `score.py` never reads it.
- The answers to four of the 25 were seen during design. `score.py` prints every
  score a second time without them and names them; quote that one.
- Their data is under a non-commercial licence according to their site, and MIT
  according to their repository. Ask them before using it for something sold.

## Run it

It costs money: every review and every judged finding is a model call.

    docker build --platform linux/amd64 -f eval/reviewbench/Dockerfile -t nonslop-reviewbench .
    git clone https://github.com/review-bench/review-bench
    review-bench/scripts/try-agent.sh nonslop-reviewbench --pr 0 -e ANTHROPIC_API_KEY
    python3 eval/reviewbench/score.py findings --bench review-bench

Without `--pr 0`, `try-agent.sh` does all 25. Give settings with
`-e RB_CONFIG_<NAME>=<value>`:

| Setting | Values | Default |
|---|---|---|
| `MODEL` | any model name Claude Code takes | Claude Code's own default |
| `DEPTH` | as `--depth` of `nonslop prove` | `normal` |
| `MAX_COST` | dollars per pull request | `10` |
| `MAX_MINUTES` | minutes per pull request | `50`, for the benchmark's highest limit of 60 |
| `FINDINGS` | `all`, or `proven` for only the bugs a test has shown | `all` |

If any part of a review does not finish, because the time or the money ran out or
the model did not answer, the container writes no findings file, says why and ends
with code 1. A half review would otherwise be scored as a whole one.

## How the score is made

`score.py` takes the judge's instructions from the clone and follows the same
steps: match findings on the same file, label the ones that match nothing as true
or false in one conversation per pull request, then count. `pooled` adds up all
counts first; `mean per PR` averages the pull requests' own ratios.

It is close to the official judge, not the same: the instructions go in the message
and not in the system prompt, and Claude Code runs the judge. A finding that only
repeats a known one already counted is shown under `again` and lowers precision; the
official formulas would let it count as a new bug. For a number to
publish, use theirs, in the clone, with an API key:

    npm run judge -- --candidate <findings directory> --provider anthropic --model claude-sonnet-5 --output results.json

Judging stops at `--max-cost` (20 dollars). Answers are kept, so the same command
goes on where it stopped, and unchanged findings are not judged twice. The
dollars printed after the judge's name are for all judging so far, not only this
run. Repositories are kept in `~/.cache/nonslop/prove/reviewbench`; some are large.

## The container and the key

The benchmark gives the container a model key, and the reviewed project's code runs
in the same container. Proofs and installs run as another user, who cannot read the
key from the reviewer's memory or environment.

Proofs have no network, not even inside the container. That matters here: the
manifest has to allow GitHub's hosts for some packages, and the answers are public
on GitHub. If the block on the network cannot be set up, nothing is run. The
installation of packages does use the container's network, before the first proof,
with the commands of the project's own package files.
