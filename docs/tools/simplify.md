# Simplify

> **Covers:** the `nonslop simplify` command: ranking code that could shrink, rewriting it with a model, comparing two versions on generated inputs, what each verdict means, the measured catch rate and the limits. **Read when:** you want to make code smaller without changing what it does, check that a change left behaviour alone, or change plugin/tools/simplify/.

It lists the parts of a codebase that could be shorter, asks a model for a simpler version of one part at a time, runs
the old and the new version side by side on many generated inputs, and commits only the rewrites that showed no
difference. The comparison also works on its own, without a model.

"No difference found" is evidence, not proof. Every result therefore says how many inputs were tried, how many faults
planted in the old code those inputs noticed, and what was not covered.

## Start here

```
nonslop simplify src --rank
```

This only reads the code: no model, nothing is run, nothing is changed. It prints the parts with the most to gain, with
the lines and the reasons. The line counts are estimates that decide the order, not promises.

Did your last commit change what the code does?

```
nonslop simplify --check-only HEAD~1 HEAD --report result.html
```

Let a model do the rewriting:

```
nonslop simplify src --tests "python3 -m pytest -q"
```

The code runs in a sandbox without network. If this machine has none, the command stops and says so. `--no-sandbox`
runs the code directly here; use it only for code you would run on this machine anyway.

## Comparing two versions

`--check-only OLD NEW` takes two files, two folders, two git revisions, or `REVISION:PATH`. Every Python, JavaScript or
TypeScript file that differs in code gets its own result:

| Verdict | Meaning |
| --- | --- |
| no difference found | The inputs noticed enough planted faults, and old and new gave the same answers on all that count. |
| different | At least one input shows a difference. The report has the shortest one found, both results, and which side looks wrong when there is evidence for it. |
| slower | Same answers, but the new version takes more than twice as long on some input. |
| refused | The comparison would say too little, and the reason is given. |

What is compared for Python: results and their types, exceptions with type and text, changes to arguments, what is
printed or logged, warnings, files written, global and module state, the order of results, what a generator does before
and between its items, sequences of calls on one object, and processor time.

How it finds inputs: from annotations, from how the code uses its parameters, from the project's tests, doctests and
literals, and by keeping inputs that reach new lines. The clock, random numbers, environment variables and files are the
same for both sides.

How it shows its own strength: it plants small faults in the old code, one at a time, and counts how many the inputs
notice. Below 80% (`--min-caught`) the answer is "refused", not "no difference found".

Some differences are listed but do not count, because the code was probably not made for the input: a value of a type
the code never handles, a collection where the code expects a single value, or a number so large that it fills the
memory. `--strict` counts them. If a difference shows an input that no caller passes, write a type annotation in both
versions: inputs that do not fit the annotations are not counted.

Useful options: `--seconds` (time per file, default 60), `--digits N` (compare floats to N digits), `--ignore KIND`
(leave out one kind of difference, as named in the output), `--max-slowdown`, `--seed`, `--python`, `--image`, `--json`.

### Command line programs in any language

```
nonslop simplify --check-only old.sh new.sh --run "sh {program}"
```

Both programs get the same arguments, input and files. Output, error output, exit code and files left behind are
compared.

## Rewriting

Needs a git repository with a commit, and your Claude Code login. Work starts from the last commit on a new branch
`nonslop/simplify-DATE-TIME`, in a separate working copy, so your files stay as they are.

For each part, in the order of the ranking:

1. The strength check runs first. A part whose faults go unnoticed is not sent to the model.
2. The model proposes a version. It is rejected when it is not really less code, packs more into each line, has long
   lines, or nests or branches more than before.
3. Old and new are compared. A difference goes back to the model, up to three times (`--tries`).
4. The project's tests run, if you gave `--tests`.
5. The rewrite becomes one commit with its evidence in the message.

If the versions differ and it is the old code that looks wrong, nothing is committed: the part is listed as "needs your
decision" and the patch is kept with the records inside the git folder; the output says where.

`--max-parts` (default 5), `--only NAME` and `--budget-usd` (default 5) limit the work. The budget is checked before
each request, so the last one can go over it.

Exit codes: 0 fine, 1 a difference, a refusal or a failure, 2 the command cannot run. `--report FILE` writes a page that
can be passed on, HTML for `.html` and Markdown otherwise.

RESULTS

## Limits

- **Never looked at:** the network and other programs (in Python, calls to them are stopped and compared as attempts), work done in
  extra threads, output written past Python's own functions, memory use, and slowdowns on inputs larger than the ones
  tried.
- **Speed** is judged by a factor on the inputs tried. A rewrite that does the same steps in a slower way can be close to
  the limit and pass one time and fail the next; `--max-slowdown` sets the limit.
- **Code that needs special input** (a database, a parsed document, a framework's objects) is often refused, because
  generated inputs do not get far into it. Tests that build such objects help for Python.
- **Answers that change from run to run** are left out, and the result says how many. Above 20% of the inputs the
  comparison is refused.
- **JavaScript and TypeScript** compare at the level of a module's exports: results, exceptions, changed arguments,
  console output, promises and call sequences on classes. Inputs come from parameter use, types and literals, not from
  your tests.
  Files and timers are not compared, and only the sandbox stops the code from writing files, starting programs or using
  the network, so use `--no-sandbox` only for JavaScript you trust. TypeScript needs a Node that can strip types. New imports
  in a rewrite are not accepted.
- **Programs (`--run`)** are seen only from outside: the clock and random numbers are the real ones, and there is no
  terminal. Faults are planted by changing signs, numbers and texts in the source, so a compiled program cannot be
  checked for strength and is refused. Faults in a language other than Python and JavaScript are planted only in a
  sandbox, since a changed script could do anything.
- **Secret files** (`.env`, keys, certificates) are never copied into the comparison, and the output names what was left
  out.
