# The command guards

> **Covers:** how a tool call is checked before it runs, the second look at what a command runs in a roundabout way, the optional fast program in fast/ and its install, the adapters for other coding agents, and what none of this can catch. **Read when:** you change a guard rule, the fast program, hook.sh or an adapter, or want the guards in Codex, Gemini CLI, Cursor or OpenCode.

Before an agent runs a command, reads a file or edits one, two Python programs look at the call: `plugin/scripts/guard.py` (secrets, pushes, merges, lost work) and `plugin/tools/slopstop/slop.py` (skipped git hooks, changed gate files). Either can refuse it, with a reason the agent sees.

## The second look

`git push --force` is easy to spot. These run the same thing:

```sh
F=--force; git push $F
echo "git push --force" | sh
printf 'push\0--force' | xargs -0 git
```

So each command that passes is written out plainly (`plugin/tools/slopstop/plainly.py`): known variables filled in, loops and functions followed, pipes into a shell or `xargs`, `eval`, `find -exec`, scripts the same command writes, programs such as `flock` or `watch` that run another one, and processes started from `python3 -c`, `node -e`, `perl -e` and `awk`. The same rules then judge that text. This can only add a refusal, and the refusal shows the command as written out.

## The fast program

Starting Python for every tool call takes most of the time the guards cost. `fast/` is a small Go program that answers the clear cases itself. It has one answer: "allowed, nothing to say". It gives it only where it can tell that Python would say the same. For every refusal, every doubt and every error, Python gets the whole call and decides.

Nothing needs installing: without the program, the hooks run in Python as before. To install it:

```sh
python3 plugin/scripts/fast_install.py
```

This downloads the file of the release you have, and installs it only when it matches the checksum that came with the plugin. If anything goes wrong it says why, and Python goes on. Each plugin update is a new folder without the program, so run it again after one. To build the program from a checkout with Go instead, add `--build`; a later run without `--build` removes that one again, because no checksum vouches for it.

`plugin/scripts/hook.sh` starts a hook. It asks the program first, when there is one. Python answers when the program is missing, broken, slower than 1.5 seconds, or unsure, and when the plugin's version or any Python file the hooks load differs from what the program was compared with. To see why a call went to Python:

```sh
printf '%s' '{"tool_name":"Bash","tool_input":{"command":"git push"},"cwd":"'"$PWD"'"}' |
  NONSLOP_FAST_WHY=1 plugin/fast/nonslop-hook hook "$PWD/plugin" scripts/guard.py
```

On Windows the program builds, but hands every call to Python. It has only been run on Linux (amd64).

`hook.sh` needs `sh`. Linux and macOS have it. On Windows it comes with Git for Windows; without it no hook can start, and every guarded call is refused. `fast_install.py` says so there.

**What it costs.** TIMINGS

**What the checksum does not cover.** It is checked when the program is installed, not at every call: that would take 8 to 12 ms, more than the program itself. So a process that runs as you can replace `plugin/fast/nonslop-hook` with one that allows everything, and `git status` does not show it, because the file is ignored. The same process can change `guard.py` or `hook.sh`, which nothing checks either. The guards stop an agent's tool calls from writing there where the project's rules protect that folder; they do not stop a program that is already running. To be sure of the file, run `fast_install.py` again: it removes a program that does not match.

`python3 fast/build.py` builds all six files of a release (Linux, macOS and Windows, amd64 and arm64), writes their checksums to `plugin/scripts/fast.sums` and puts Go's licence beside them. It asks for one exact Go version, because then everyone gets the same bytes. Run it after the version bump, commit the checksums and upload the files with the release.

## Other coding agents

`plugin/scripts/adapter.py` puts another agent's tool call to the same two programs. In the project, print what to add to that agent's settings:

```sh
python3 plugin/scripts/adapter.py codex --config      # or gemini, cursor, opencode
```

**Codex ignores the hook until you trust it.** After adding the settings, start Codex, type `/hooks`, and review and trust the nonslop hook; the project must be trusted too. Until then, and again after every change of the hook's command, Codex skips it and nothing is guarded. Then ask Codex to run `git push --force` in a wired throwaway repository without a remote: it must be refused by nonslop.

On Windows, `--config` prints no settings for Codex, Gemini CLI and Cursor: the command it knows works in a POSIX shell only, and a hook that fails to start would let calls through. Use WSL.

The printed path is the plugin's folder as it is now. A plugin update may move it, so use a checkout that stays in place, or print it again after an update.

- Like the hooks, it acts only in projects wired to nonslop.
- A tool it does not know is refused, with its name. Allow one with `--harmless <name>` (or a pattern such as `mcp__docs__*`) in the hook's command; for OpenCode, put the names in `NONSLOP_HARMLESS`.
- Where the guards would ask you, the adapter refuses, because these agents have no such question.
- Any error is a refusal.

Any other agent can use `adapter.py json`:

```
in   {"cwd": "/repo", "tool": "shell", "input": {"command": "git status"}, "session": "s1"}
out  {"decision": "allow"}  or  {"decision": "deny", "reason": "..."}
```

`tool` is `shell`, `read`, `search`, `write`, `edit`, `patch`, `delete` or `harmless`.

The adapters follow each agent's public hook documentation and are tested with calls in those forms, not inside the real agents. Some of those agents do not call hooks for every tool: Codex documents that web search and some shell paths fire none, and OpenCode 1.x has an open report about calls made by subagents.

## Limits

The guards read a command; they do not run it. They stop mistakes and shortcuts, not an attacker.

- A name put together inside a program (`python3 -c "open('.e'+'nv')"`) is not seen.
- What a script does that was there before the command is not read, unless a rule says so.
- Some ways to lose work or move a secret have no rule yet: moving a branch with `git update-ref` or `git branch -f`, `git read-tree --reset`, packing a secret file with `tar`, or renaming it first.
- A command that is refused though it is harmless names a protected file or folder in most cases. Reword it, or run it yourself.

## Checking a change

After any change to a Python file the hooks load, the fast program hands every call over, and `tests/test_guard_fast.py` fails until the two have been compared again:

1. Give the new rule its test, so that its commands are among those compared.
2. Read the change against `fast/*.go`: where the program answers a call the new rule refuses, make it hand over.
3. Run `python3 tests/guard_fuzz.py record`. It compares the two, and writes `fast/rules.txt` and `fast/marks.txt` only when nothing differs. Commit both.

The checks:

- `python3 tests/test_guard_roundabout.py` and `python3 tests/test_guard_fast.py`: the rules, and that the program allows nothing Python refuses.
- `python3 tests/guard_fuzz.py hooks plugin/fast/nonslop-hook 1 20000`: the same on generated calls. `planted` in place of `hooks` takes checks out of the program and shows which of those bugs it finds.
- `python3 tests/guard_small.py plugin/fast/nonslop-hook 1 2000`: the hooks that only keep counts, and the reader of settings, against Python.
- `python3 tests/guard_effect.py run tests/guard_effect_commands.txt` (Linux, as root): runs each command in a throwaway repository without a network and compares what happened with the verdict.
