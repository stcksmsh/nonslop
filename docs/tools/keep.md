# nonslop keep

> **Covers:** `nonslop keep`: recording what a program does right, replaying it when the agent stops, accepting or retiring a changed behaviour, the files of the record, the settings and the limits. **Read when:** you want an agent to stop breaking what worked yesterday, `nonslop keep` showed you a difference, or you change `plugin/tools/keep/`.

Agents break old features while they add new ones. `keep` writes down what your program does right, as calls that can be run again. When the agent stops, they are run again, and only what changed is shown. Each difference is either wanted, and then the record changes, or a break, and then the program is fixed.

It works with any program that has a command line or answers HTTP, and with Python functions. It needs Python 3.11 or newer.

## Start

In your project:

```
$ nonslop keep learn README.md
README.md: 1 example, 2 rules
recorded 1 behaviour
2 requirements without a check:
  readme#2 "Fewer than one person is an error with exit code 1."
  readme#3 "`--save` keeps the bill in `bills.json`."
```

The example in the README was run and recorded, because the program does what the README says. An example the program does not meet yet is listed, and becomes a check on the first run that meets it. The two rules have no example, so give them a check each:

```
$ nonslop keep add --proves readme#2 --expect-exit 1 -- python3 split.py 10 0
recorded: python3 split.py 10 0  (split-10-0-13cc30)
  exit 1
  | people must be at least 1
$ nonslop keep add --proves readme#3 -- python3 split.py 10 2 --save
recorded: python3 split.py 10 2 --save  (split-10-2-save-8f1e79)
  | each pays 5.00
  | saved bill 1
  writes bills.json
```

From then on:

```
$ nonslop keep check
3 behaviours unchanged (0.2 s)
```

Commit `.nonslop/keep/` with your code.

## When something changed

```
$ nonslop keep check
2 recorded behaviours changed.

1. python3 split.py 10 2 --save
   the same change in: python3 split.py 30 4
   output
     - each pays 5.00
     + each pays 5.00 EUR
   recorded for readme#1 `python3 split.py 30 4` gives 'each pays 7.50'
   ids: split-10-2-save-8f1e79 split-30-4-50c4fd
```

Lines with `-` are recorded, lines with `+` are what the program does now.

- **A break:** fix the program.
- **Wanted:** `nonslop keep accept split-30 --because "show the currency"`. The start of an id is enough, and `all` stands for everything that changed.
- **The recorded behaviour was a bug:** `nonslop keep accept ID --old-was-wrong "it rounded down"`.
- **No longer needed:** `nonslop keep retire ID --because "we dropped --save"`.
- **It differs from run to run:** `nonslop keep accept ID --unsteady` masks the part that does.

Your word is taken as it is. For an agent:

- It has to quote at least three words in a row from a request or from your messages, other than the ones the old behaviour was recorded for. It cannot use `all`, and recording the same call again does not get around this.
- A text it learns changes a recorded result only if you named that file in a message after it was last written, or showed the example in a message. Otherwise a new spec that the agent wrote itself would do as a request. Without the plugin's hooks your messages are not known, so the change is accepted and you are told.
- What it retires, calls wrong, changes by learning a text or removes from the record is told to you when it stops.

A crash or a hang cannot be accepted by anyone.

## Commands

| Command | What it does |
|---|---|
| `nonslop keep learn FILE...` | records the examples of a request, spec or README and lists its rules; `-` reads standard input |
| `nonslop keep learn` | tries examples that were not met yet, and lists the requirements without a check |
| `nonslop keep learn --functions FILE.py` | records what the public functions of a Python file return |
| `nonslop keep learn --session` | records the calls of your program from the latest Claude Code session here |
| `nonslop keep learn --bugs` | lists the last commits that fixed a bug as requirements |
| `nonslop keep learn --with-model` | lets Claude write checks for requirements without one, with your login; a check the program fails is shown as a possible bug and not recorded |
| `nonslop keep add -- COMMAND` | records one call; `--step CALL` runs something first |
| `nonslop keep add --request 'GET /tasks'` | records an HTTP answer; say once how the server starts with `--serve 'python3 app.py --port $PORT'` |
| `nonslop keep add --python 'from todo import parse' --python 'parse("a, b")'` | records what Python code returns |
| `nonslop keep add --bug "empty list crashes" -- COMMAND` | records a fixed bug, and checks that the version before the fix fails |
| `nonslop keep check [ID...]` | runs the record; `--strict` also fails on an example that is not met or a requirement without a check |
| `nonslop keep check --trust` | shows the commands that wait for your trust and asks whether they may run on this machine; for you, not for an agent |
| `nonslop keep accept ID...`, `nonslop keep retire ID...` | see above |
| `nonslop keep list` | requirements and their checks; with an ID, that file; `--open` for what has no check |

`nonslop keep add --help` shows the rest: files, standard input, headers, expected results, keeping only a part of the output, and many checks at once from JSON. Every command takes `--json`. Exit codes: 0 all right, 1 something changed or was not recorded, 2 wrong use.

## When the agent stops

With the plugin's hooks, the record is replayed each time the agent stops, if the files changed since the last time.

- Nothing broke: it says nothing.
- Something broke: the agent is sent back with the differences, at most twice in a turn for the same break and six times in all. After that it may stop, and you are told what is still broken.
- Copying, building and running get 20 seconds together (`budget`). The sandbox may take up to 30 seconds more to start and end.
- Checks that did not get their turn, were not allowed to run, or could not run because the build fails are not counted as passed. You are told at every stop, not only the first, and checks that did not get their turn come first next time.
- A break that was let go is not shown again while it stays the same. If it is repaired and comes back, it is a new break.

It works without git too. In a git repository, a change to a file that git ignores does not start a replay.

It never acts in a project without `.nonslop/keep/`. In one that has it, your last 20 messages to the agent are stored on this machine, up to 100,000 characters each, because an agent has to quote them. They are in `.git/nonslop-keep/`, which git does not commit or push, or without git in `~/.local/state/nonslop/keep/`. Delete the folder to forget them.

## The record

One small TOML file per behaviour in `.nonslop/keep/checks/`, one per request in `.nonslop/keep/requests/`. They are made to be read, and edited if you like: to untie a check from a requirement, take the requirement out of its `proves` line. Checks added on two branches are separate files and merge without a conflict. If two branches changed the same check, git leaves conflict markers, and `nonslop keep accept ID` settles it if the program does what one of the sides says.

A new behaviour is run five times. What differs between the runs is masked, and so are times, random ids and temporary paths. In the file a mask is a mark such as `<<time>>`, `<<uuid>>`, `<<num>>`, `<<any>>` (part of a line), `<<lines>>` or `<<any file>>`. You can write them yourself.

## Where your program runs

Each check runs in a fresh throwaway copy of the project, with an empty home directory. One check does not see what another one wrote.

- **Commands you or your agent gave to keep on this machine run on this machine,** not in the sandbox. It is your own program: you and your agent already run it here, it needs the tools installed here, and it has to be quick.
- **All other checks never run outside the sandbox,** whatever git says about them: checks that came with a clone, a pull or a merge, and commands written into the files by hand. In the sandbox they have no network, none of your environment variables and none of the project's untracked secret files. If there is no sandbox they do not run, and you are told, until you run `nonslop keep check --trust` in a terminal. It shows everything that would run and asks.
- **An example in a text you learn** runs at once if it only calls the project's own program or ordinary tools such as `sort`, and its input files are plain data. Any other waits for your trust.

Trust is a list of hashes in `~/.local/state/nonslop/keep/` (or `$XDG_STATE_HOME`), outside the project, so a repository cannot bring its own. It covers the exact command with its input, and the settings that decide what runs: `build`, `serve`, `port`, `python`, `where`, `image`, `link`, `env`, `pass_env`, `programs` and `learn_prompts`. It does not cover the code of the program: a trusted check runs whatever the program is by then. You are asked:

- once for a project with a record on each new clone, computer or cloud container, and after moving the folder; worktrees of one clone share their trust;
- after a pull or merge that brings new or changed commands or settings;
- after you edit a command or one of those settings by hand. `--serve` and `--build` on the command line need no question.

A CI job cannot answer the question, so give it `where = "sandbox"` or `NONSLOP_KEEP_WHERE=sandbox`, which sends everything to the sandbox. An agent is refused too, but that is a guard against mistakes: an agent that means to get around it can, as it can run any command here anyway.

On this machine the copy guards against accidents, not against a program that means harm. What a check can still reach:

- **Your environment variables:** only those named in `pass_env`. Their values are replaced by `<<secret>>` in the record and in differences, except values shorter than 6 characters.
- **The downloads of your toolchains** (Go, pip, uv, rustup, Volta, pyenv, rbenv, Deno, Cargo, Gradle, Bundler, npm): the real folders, and a check can write in them. The logins that Cargo, Gradle, Bundler and npm keep beside them are left out.
- **`.venv`, `venv`, `node_modules` and `vendor`,** if git ignores them, or what `link` names instead: links to the real folders, so a program that writes there changes yours.
- **Any absolute path,** and the network.

## Settings

All optional, in `.nonslop/keep/keep.toml`. Those that decide what runs take effect on this machine once you trust them, see above.

| Key | Default | Meaning |
|---|---|---|
| `build` | none | command that builds the project before the checks |
| `serve` | none | command that starts the server, on the port in `$PORT` |
| `port` | a free one | for a server that cannot take a port |
| `python` | the project's own | Python for `--python` and `--functions` |
| `where`, `image` | `"auto"` | `"local"`, `"sandbox"` or `"auto"`, as described above; the sandbox image |
| `link` | `.venv`, `venv`, `node_modules`, `vendor` | folders that are linked into the copy instead of copied |
| `env`, `pass_env` | none | variables to set, and names of variables to take from your environment |
| `ignore` | none | files a program writes that do not matter, such as `"*.log"` |
| `programs` | found | names that count as your program in examples and sessions |
| `budget` | 20 | seconds for the replay when the agent stops, 90 at most |
| `step_timeout`, `serve_timeout`, `build_timeout` | 10, 20, 300 | seconds for one command, for the server to answer, for the build |
| `learn_prompts` | false | also learn the examples and rules in your messages to the agent |
| `ask_for_checks` | false | also send the agent back once for requirements without a check |

## Limits

- It catches only what was recorded. A behaviour nobody gave as an example or added is not watched.
- It records what the program does, right or wrong. Look at what `add` prints.
- Rules are found by their wording, so a sentence that only describes the program can be listed as one. Retire it.
- A list in random order on one line is masked as a whole.
- Everything outside the copy is real: a program that writes to a database or calls a service does so on every replay. Point it at a test one with `env`.
- In a very large repository, making the copies takes most of the time.
- An HTTP answer may have 20 MB.
- What a check started is stopped when it ends. A program that moves to a session of its own is found on Linux only, and not if it also clears its environment.
- An agent can edit the files of the record by hand. You are told when it does, but it is not stopped.
