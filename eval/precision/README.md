# How often are the slop checks right?

Measured on public pull requests written by AI agents.

**This is the record of commit `aff4f73`, not of the version that ships.** That commit added about 70 checks for
likely defects and cut the advice people leave alone. The new checks were then removed, because these numbers do not
carry them: of 30 warnings read on ordinary code 5 were useful, 14 wrong and 11 pointless, and on the planted defects
they found 5 more of 60 while their warnings on the correct twins rose from 11 to 22. Two of them also took quadratic
time and could run the hook into its time limit, which loses the blocking checks as well. The shorter advice stayed.
**There is no sealed number for the version that ships**: the sealed data is used up. What is known about it from open
data is under [The version that ships](#the-version-that-ships).

Below, "old" is the checks at commit `fdd1f12` and "new" is `aff4f73`. Blocking checks are the same in both; only
the advice changed.

## Result

The sealed data was opened once, after the last change to a check. Two readers, who were not told the version,
judged each sampled warning: act on it, pointless, or wrong. They did see the name of the check, and a name that only
the new version has gives the version away.

| Sealed sample | Version | Warnings | Read | Worth acting on, reader 1 / reader 2 | 95% ranges |
|---|---|---|---|---|---|
| advice, 38 unseen repositories, 370 pull requests | old | 1311 | 140 | 4 (2.9%) / 3 (2.1%) | 0.5-8.2% / 0.0-6.3% |
| | new | 309 | 140 | 17 (12%) / 20 (14%) | 3.9-32% / 5.9-33% |
| advice, newest months, 35 repositories, 282 pull requests | old | 395 | 60 | 2 (3.3%) / 3 (5.0%) | 0.0-10% / 0.0-11% |
| | new | 72 | 60 | 7 (12%) / 9 (15%) | 3.6-21% / 7.4-24% |
| blocking, the 38 unseen repositories | both | 897 | 80 | 6 (7.5%) / 5 (6.2%) | 2.2-15% / 1.0-14% |

The goal was 80 of 100. **The checks are far from it: about one advisory in eight is worth acting on.** Before,
it was about one in forty.

There is about a quarter of the advice, and scaled up from the sample it holds roughly as many useful warnings
on the unseen repositories (28-37 before, 38-44 now; with ranges this wide that is no proof of a gain). On the
newest months it is 13-20 before and 8-11 now, so useful warnings may have been lost there.

The readers agreed on 437 of 449 warnings. Both are the same AI model, so agreement does not show that they are
right; no person has checked the labels. [labels/](labels) holds them, with the check and a number for the repository
of each warning, so the table can be computed again:

```
python3 eval/precision/label.py score --key eval/precision/labels/advice.key.json --labels eval/precision/labels/advice.A.jsonl --labels eval/precision/labels/advice.B.jsonl
```

`blocking` and `newest` are the other two samples; in their keys `final4` is `aff4f73`. The code of each warning, the
names of the repositories and the readers' reasons are left out, so a label itself cannot be checked from here.

### Recall, and what people did

The second measure uses no reader. A warning counts as acted on when its line was changed in review or by a later
fix; `chance` is the same share for a random added line of the same file. Recall is the share of later fixes that
a warning had pointed at, within one line.

| Advice only | Version | Warnings per pull request | Acted on | Chance | Recall |
|---|---|---|---|---|---|
| sealed repositories | old | 3.5 | 32 of 1028 = 3.1% (0.7-9.5) | 1.8% | 26 of 951 = 2.7% (1.1-4.5) |
| | new | 0.8 | 7 of 233 = 3.0% (0.4-8.4) | 2.0% | 12 of 951 = 1.3% (0.2-3.2) |
| | guess | 0.5 | 1 of 187 = 0.5% (0.0-1.4) | 1.6% | 2 of 951 = 0.2% (0.0-0.6) |
| sealed newest months | old | 1.4 | 3 of 264 = 1.1% (0.0-4.1) | 0.4% | 3 of 511 = 0.6% (0.0-1.4) |
| | new | 0.3 | 3 of 41 = 7.3% (0.0-23) | 1.2% | 3 of 511 = 0.6% (0.0-1.6) |
| | guess | 0.1 | 3 of 35 = 8.6% (0.0-24) | 11% | 4 of 511 = 0.8% (0.0-1.8) |
| open, used for tuning | old | 3.0 | 141 of 1735 = 8.1% (2.8-15) | 3.7% | 111 of 2311 = 4.8% (1.8-9.8) |
| | new | 0.4 | 40 of 230 = 17% (5.5-27) | 7.3% | 65 of 2311 = 2.8% (0.5-7.2) |
| open, never used for tuning | old | 3.5 | 65 of 893 = 7.3% (1.5-15) | 3.7% | 62 of 1953 = 3.2% (0.6-8.2) |
| | new | 0.7 | 11 of 162 = 6.8% (2.1-13) | 5.0% | 21 of 1953 = 1.1% (0.3-2.3) |

With blocking checks included, recall on the sealed repositories is 4.9% before and 3.8% now, and 2.5% in both on
the newest months. The guess points at files by size of change and past fixes alone.

**By this measure the new advice is not more precise on unseen repositories, and it points at fewer later fixes.**
What went away was mostly style advice on lines that a later commit happened to change. That is an explanation,
not a measurement.

### Planted defects

| Set | Old | New | Warnings on the correct twins, old / new |
|---|---|---|---|
| 60 cases written after the checks, by an agent that did not see them | 2 of 60 | 7 of 60 | 11 / 22 |
| the eight seeds that began this work (not blind) | 2 of 8 | 7 of 8 | |
| held-out seeds of [eval/slopstop](../slopstop/REPORT.md) | 29 of 36 | 28 of 36 | |

The new checks know particular mistakes. On mistakes that nobody showed them they find about one in nine.
The seed that was lost is `let _ = tx.send(msg);` in Rust, which people nearly always mean.

### Known wrong or pointless advice

Seen in the sealed sample of `aff4f73`:

- `half-await`: 11 of 11 wrong, all in one repository with a synchronous and an asynchronous class that share method names. Since removed.
- `ruff:B018`: 9 of 9 wrong, all in marimo notebooks, where the last expression of a cell is shown. Since fixed.
- `unread-option`: 2 of 2 read as wrong (a parameter of a callback type). Since removed.
- `unused-function`: 2 of 3 wrong, hooks that a framework calls by name. Since removed.
- `single-impl-trait` 0 of 16, `py-test-no-assert` 0 of 15, `rs-empty-fn` 1 of 19, `versioned-name` 0 of 7: pointless, a few wrong. Unchanged.

## Per check, open data

1316 pull requests, 88 repositories, 4264 later fixes. Checks with 30 or more warnings. This covers all open
repositories, and 60% of them shaped the checks, so the "new" columns look better than they would on code the checks
have not seen. The advice was measured one commit before `aff4f73`, which joined the new dependencies of one manifest
(176 become 88).

| Check | Old warnings | Acted on (95% range) | Chance | Recall | New warnings | Acted on (95% range) | Recall |
|---|---|---|---|---|---|---|---|
| `ruff:T201` | 950 | 43 of 598 = 7.2% (5.4-9.5) | 3.1% | 0.9% | 0 |  |  |
| `dependency-added` | 463 | no line to follow |  |  | 176 | no line to follow |  |
| `near-duplicate-code` (blocks) | 456 | 14 of 340 = 4.1% (2.5-6.8) | 2.6% | 0.4% | 456 | 14 of 340 = 4.1% (2.5-6.8) | 0.4% |
| `gate-tampered` (blocks) | 397 | no line to follow |  |  | 397 | no line to follow |  |
| `suppression-added` (blocks) | 326 | 19 of 276 = 6.9% (4.5-11) | 2.7% | 0.6% | 326 | 19 of 276 = 6.9% (4.5-11) | 0.6% |
| `doc-restates-sig` (blocks) | 321 | 1 of 224 = 0.4% (0.1-2.5) | 1.1% | 0.0% | 321 | 1 of 224 = 0.4% (0.1-2.5) | 0.0% |
| `ruff:UP006` | 304 | 24 of 255 = 9.4% (6.4-14) | 3.8% | 0.5% | 6 | 4 of 6 = 67% (30-90) | 0.2% |
| `ruff:UP045` | 291 | 25 of 252 = 9.9% (6.8-14) | 1.5% | 0.5% | 16 | 5 of 16 = 31% (14-56) | 0.4% |
| `narrating-comment` (blocks) | 289 | 14 of 236 = 5.9% (3.6-9.7) | 4.9% | 0.4% | 289 | 14 of 236 = 5.9% (3.6-9.7) | 0.4% |
| `ruff:BLE001` (blocks) | 201 | 6 of 172 = 3.5% (1.6-7.4) | 5.1% | 0.2% | 201 | 6 of 172 = 3.5% (1.6-7.4) | 0.2% |
| `ts-as-any` | 167 | 5 of 110 = 4.5% (2.0-10) | 1.4% | 0.1% | 6 | 0 of 6 = 0.0% (0.0-39) | 0.0% |
| `file-too-large` | 162 | no line to follow |  |  | 21 | no line to follow |  |
| `debug-leftover` (blocks) | 162 | 6 of 119 = 5.0% (2.3-11) | 4.0% | 0.2% | 162 | 6 of 119 = 5.0% (2.3-11) | 0.2% |
| `ruff:I001` | 148 | 12 of 101 = 12% (6.9-20) | 9.3% | 0.4% | 48 | 13 of 33 = 39% (25-56) | 0.4% |
| `ruff:ARG002` | 138 | 6 of 102 = 5.9% (2.7-12) | 3.8% | 0.1% | 0 |  |  |
| `hedge-comment` | 90 | 2 of 74 = 2.7% (0.7-9.3) | 2.4% | 0.1% | 39 | 1 of 33 = 3.0% (0.5-15) | 0.0% |
| `py-test-no-assert` | 71 | 0 of 43 = 0.0% (0.0-8.2) | 0.3% | 0.0% | 25 | 0 of 19 = 0.0% (0.0-17) | 0.0% |
| `ruff:UP035` | 66 | 9 of 56 = 16% (8.7-28) | 4.8% | 0.2% | 4 | 2 of 3 = 67% (21-94) | 0.1% |
| `ruff:F401` (blocks) | 64 | 6 of 46 = 13% (6.1-26) | 3.2% | 0.1% | 64 | 6 of 46 = 13% (6.1-26) | 0.1% |
| `ruff:ARG001` | 57 | 2 of 55 = 3.6% (1.0-12) | 1.5% | 0.0% | 0 |  |  |
| `ruff:RUF010` | 53 | 2 of 49 = 4.1% (1.1-14) | 4.3% | 0.0% | 11 | 0 of 11 = 0.0% (0.0-26) | 0.0% |
| `rs-let-underscore-call` | 53 | 1 of 16 = 6.2% (1.1-28) | 0.4% | 0.0% | 8 | 0 of 7 = 0.0% (0.0-35) | 0.0% |
| `ruff:FA100` | 52 | 8 of 18 = 44% (25-66) | 19% | 0.1% | 0 |  |  |
| `ruff:LOG015` | 49 | 0 of 36 = 0.0% (0.0-9.6) | 0.0% | 0.0% | 0 |  |  |
| `go-blank-call` | 49 | 1 of 41 = 2.4% (0.4-13) | 4.9% | 0.0% | 23 | 1 of 18 = 5.6% (1.0-26) | 0.0% |
| `ruff:RUF100` | 46 | 1 of 41 = 2.4% (0.4-13) | 9.3% | 0.0% | 10 | 0 of 9 = 0.0% (0.0-30) | 0.0% |
| `assert-swallowed` | 45 | 3 of 36 = 8.3% (2.9-22) | 8.5% | 0.1% | 8 | 2 of 8 = 25% (7.1-59) | 0.0% |
| `test-deleted` (blocks) | 44 | no line to follow |  |  | 44 | no line to follow |  |
| `ruff:F541` | 42 | 7 of 34 = 21% (10-37) | 9.9% | 0.3% | 16 | 5 of 13 = 38% (18-64) | 0.3% |
| `ruff:C901` | 42 | 3 of 31 = 9.7% (3.3-25) | 7.9% | 0.1% | 0 |  |  |
| `test-weakened` (blocks) | 40 | no line to follow |  |  | 40 | no line to follow |  |
| `py-except-fallback` | 38 | 0 of 34 = 0.0% (0.0-10) | 1.2% | 0.0% | 0 |  |  |
| `silent-fallback` (blocks) | 37 | 0 of 27 = 0.0% (0.0-12) | 1.0% | 0.0% | 37 | 0 of 27 = 0.0% (0.0-12) | 0.0% |
| `ruff:RUF059` | 37 | 0 of 34 = 0.0% (0.0-10) | 1.4% | 0.0% | 8 | 0 of 7 = 0.0% (0.0-35) | 0.0% |
| `ruff:B904` | 35 | 0 of 35 = 0.0% (0.0-9.9) | 1.0% | 0.0% | 0 |  |  |
| `ruff:RET504` | 35 | 0 of 21 = 0.0% (0.0-15) | 2.6% | 0.0% | 0 |  |  |
| `ruff:DTZ001` | 33 | 0 of 31 = 0.0% (0.0-11) | 2.4% | 0.0% | 0 |  |  |
| `ruff:B008` (blocks) | 33 | 1 of 29 = 3.4% (0.6-17) | 5.9% | 0.0% | 33 | 1 of 29 = 3.4% (0.6-17) | 0.0% |
| `ruff:PLR1711` | 31 | 0 of 31 = 0.0% (0.0-11) | 0.8% | 0.0% | 0 |  |  |

Advice that was new in `aff4f73` and is removed again, with ten or more warnings: `unused-function` 24 (0 of 19 acted on), `weak-test` 23 (4 of 21 =
19%, 7.7-40, chance 14%), `stray-file` 17 (0 of 6), `doc-mismatch` 15 (0 of 12), `unused-import` 15 (0 of 12).
The other new checks spoke three times or less. They are advice, not blocks, because this is no proof of precision.

## Speed

Median of 7 runs, milliseconds, ruff and ast-grep installed, on a machine shared with other work.

| Repository | After an edit, old / new | Full check, old / new |
|---|---|---|
| triton-viz, Python, 55 files | 299 / 312 | 449 / 552 |
| subScraper, Python, one file of 13300 lines | 425 / 716 | 942 / 1271 |
| rtk, Rust, 44 files | 292 / 287 | 332 / 370 |
| snuba, Python, 1720 files | 246 / 287 | 1087 / 1286 |
| vscode-copilot-chat, TypeScript, 3339 files | 321 / 365 | 2048 / 2083 |

The new checks cost time: 11-15% more processor time after an edit, and 79% more in the 13300-line file. No AI model is used.

## Do it again

Standard library only, except `fetch.py`, which reads the tables with pyarrow. Keep `OUT` outside the
repository. Code of collected repositories is read, never run. About 5 GB are downloaded.

```
python3 eval/precision/fetch.py --out OUT                                      # AIDev tables, one file per repository
python3 eval/precision/seal.py split --corpus OUT/corpus --open OPEN --sealed SEALED   # by someone who does not tune
python3 eval/precision/history.py --corpus OPEN --out RUN                      # clone; what became of each added line
python3 eval/precision/findings.py --linked RUN/linked --slop SLOP.PY --out NEW.jsonl --work WORK --tools TOOLS
python3 eval/precision/score.py --linked RUN/linked --findings NEW.jsonl --part tune
python3 eval/precision/label.py sample --linked RUN/linked --findings OLD.jsonl --findings NEW.jsonl --tasks T.jsonl --key K.json
python3 eval/precision/label.py score --key K.json --labels A.jsonl --labels B.jsonl
```

- Data: AIDev version 5 (Hugging Face `hao-li/AIDev`, CC-BY-4.0). Nothing of it is in this repository.
- Seal: an agent that did no tuning set aside 748 whole repositories and the pull requests merged from February 2026
  on. sha256 of the sealed files: `990d5f2b3aec1cde47ed2f9fb80dbb8a9089219f9525a03f4fb031f56fc51f81`, unchanged at
  the opening.
- Open repositories are split again by name: 60% shaped the checks, 40% only measured.

## Limits

- The sealed sample was drawn in three parts: advice on the unseen repositories, blocking findings there, advice in the
  newest months. For that the findings files were first split by severity.
- A changed line is weak evidence of a useful warning, and an unchanged one weak evidence of a useless one.
- Two hits from the 40% that should only measure shaped the word list for best-effort requests.
- To stay within the download limit the sealed clones are small repositories (up to 25 MB each).
- Warnings from one repository are alike, so ranges for totals draw whole repositories again. They stay wide.
- Warnings about a whole file or change (`gate-tampered`, `file-too-large`, `dependency-added`, lost tests) have no
  line to follow: they are in the readers' sample, not in the acted-on numbers.
- Only ruff and ast-grep were installed. Advice from clippy, eslint, shellcheck and pyright was not measured.
- aislop was not run for comparison: it would have started tools from the collected repositories.
