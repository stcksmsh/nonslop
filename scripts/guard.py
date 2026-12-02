#!/usr/bin/env python3
"""PreToolUse hook: the rules of rules/core.md that can be decided from the call itself.

Denies, in a project wired with .nonslop.toml:
  - a subagent merging a pull request; the coordinator merging a slice that is not proven ready
    at its current head (verified, reviewed, CI green) -- [merge] in .nonslop.toml;
  - git that destroys or rewrites: force push, push to the default branch, amending or rebasing
    pushed commits, `add -f`; and inside a subagent or a linked worktree also `reset --hard`,
    `clean`, `stash`, whole-tree `checkout`/`restore`; removing a worktree that holds unsaved work;
  - an edit that leaves the worktree for the main checkout, or touches nonslop's own state
    (`<scratch>/nonslop/`) or the installed plugin;
  - reading secret files (`.env`, `.secrets`, private keys) into the conversation -- [guard].

Every denial names what it matched and what to do instead. An internal error denies too (a guard
that could not look must not answer "allowed") unless SLOP_FAIL_OPEN=1; either way it is logged.
"""

import importlib
import itertools
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PLUGIN_ROOT / "tools" / "slopstop"))

import slices  # noqa: E402
from log_event import append  # noqa: E402
from nonslop_config import (default_branch, git_out, load_config, main_root, read_hook_input,  # noqa: E402
                            start_dir, worktree_root)

# slopstop lives outside this directory and stays self-contained; load its two modules by name.
SH = importlib.import_module("shellcmd")
slop = importlib.import_module("slop")
INTERNAL_ERRORS = slop.INTERNAL_ERRORS

MERGE_API = re.compile(r"/pulls/(\d+)/merge\b")
SECRET_NAME = re.compile(r"^(\.env(\..+)?|\.secrets|\.netrc|id_(rsa|dsa|ecdsa|ed25519)|.+\.pem|.+\.key)$", re.I)
SECRET_EXEMPT = re.compile(r"\.(example|sample|template|dist|defaults|pub)$", re.I)
READERS = {"cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "cut", "sort",
           "uniq", "strings", "xxd", "od", "hexdump", "base64", "nl", "tac", "bat", "jq", "yq", "source", ".",
           "diff", "cmp", "tee", "envsubst", "dotenv"}
INTERPRETER = re.compile(r"python(3(\.\d+)?)?|node|deno|bun|ruby|perl|php|sh|bash|zsh|dash")
# a file name inside inline code: a quoted literal, or a word between shell separators
CODE_NAME = re.compile(r"""'([^']+)'|"([^"]+)"|([^\s;&|<>'"`]+)""")
PATH_LIKE = re.compile(r"[\w./~@+-]+")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
DIR_CHANGERS = {"cd", "pushd", "popd"}
CHECK_BUDGET = 60  # seconds; one more step's git or gh calls must still fit in the hook's 120 s
CREATE_BRANCH = ("-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan")
# the shell's own words before a command; the command after them still runs in this shell
SHELL_WORDS = {"!", "time"}
# words that give a command shell structure, in which a move may run once, many times or not at all
RESERVED = {"if", "then", "elif", "else", "fi", "for", "select", "while", "until", "do", "done", "case", "esac",
            "function", "eval"}
LEADING = (RESERVED - {"eval"}) | {"{", "}", "!", "time"}


@dataclass(frozen=True)
class Place:
    """Where one part of a chained command runs: its directory, and the branch each worktree was
    switched to by an earlier part (worktree root -> branch)."""
    cwd: Path
    switched: tuple[tuple[str, str], ...] = ()


# A set of places maps each place to True when it is reached only if a `cd` taken as certain (its
# directory exists) failed: such a place is followed through `||`, but dropped at `;`.
def union(*sets: dict[Place, bool]) -> dict[Place, bool]:
    out: dict[Place, bool] = {}
    for places in sets:
        for place, unlikely in places.items():
            out[place] = out.get(place, True) and unlikely
    return out


def entry(op: str, ok: dict, fail: dict) -> dict:
    """Where the part after `op` runs, given where the chain is when the last part succeeded (`ok`)
    and when it failed (`fail`)."""
    if op == "&&":
        return ok
    if op == "||":
        return fail
    both = union(ok, fail)
    return {place: unlikely for place, unlikely in both.items() if not unlikely} or both


def combine(op: str, ok: dict, fail: dict, part_ok: dict, part_fail: dict) -> tuple[dict, dict]:
    """`ok`/`fail` after a part that followed `op`; a part `&&` or `||` may skip leaves the old
    places reachable too."""
    if op == "&&":
        return part_ok, union(part_fail, fail)
    if op == "||":
        return union(ok, part_ok), part_fail
    return part_ok, part_fail


def strip_shell_words(part: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], bool]:
    """The part without its leading `!` and `time`, and whether `!` negates it."""
    negate = False
    while part and part[0][0] == "w" and part[0][1] in SHELL_WORDS:
        word = part.pop(0)[1]
        negate ^= word == "!"
        if word == "time" and part[:1] == [("w", "-p")]:
            part.pop(0)
    return part, negate


def structured(command: str, simples: list) -> bool:
    """Whether the command has shell structure: a reserved word, a group, a subshell, a function,
    `bash -c` or `eval`. Words are read as written, so a quoted or escaped `'fi'` counts too; a
    false "structured" only makes the verdict stricter."""
    if any(re.sub(r"[\\'\"$]", "", word) in RESERVED for word in re.split(r"[\s;&|<>()]+", command)):
        return True
    if any(shell_body(simple) is not None for simple in simples):
        return True
    quote, escaped = "", False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        elif not quote and char in "{}()":
            return True
    return False


def unwrapped(command: str, depth: int) -> list:
    """Every simple command in `command`, without the shell words before each (`else git push` is
    `git push`), including those in substitutions and `bash -c`/`eval` scripts."""
    if depth > SH.MAX_DEPTH:
        return []
    tokens, subs = SH._lex(command)
    words, first = [], True
    for kind, text in tokens:
        if kind == "w" and first and text in LEADING:
            continue
        first = kind == "o" and text in SH.SEPARATORS
        words.append(shlex.quote(text) if kind == "w" else text)
    simples = SH.parse(" ".join(words))
    bodies = subs + [body for simple in simples if (body := shell_body(simple)) is not None]
    return simples + [s for body in bodies for s in unwrapped(body, depth + 1)]


def shell_body(simple) -> str | None:
    """The script of `bash -c '<script>'` or `eval <script>`."""
    if simple.prog == "eval":
        return " ".join(simple.argv[1:])
    if simple.prog in SH.SHELLS:
        for i, arg in enumerate(simple.argv[1:-1], start=1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", arg):
                script = i + 1
                if simple.argv[script] == "--" and script + 1 < len(simple.argv):
                    script += 1
                return simple.argv[script]
    return None


def is_secret(path: str) -> bool:
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return bool(SECRET_NAME.match(name)) and not SECRET_EXEMPT.search(name)


def interpreter_secret(args: list[str]) -> str | None:
    """A secret file named anywhere in an interpreter's arguments: a script argument, or a name
    inside inline code. A script that opens the file without naming it here cannot be seen."""
    for arg in args:
        names = [arg] + [next(g for g in m.groups() if g) for m in CODE_NAME.finditer(arg)]
        if hit := next((n for n in names if PATH_LIKE.fullmatch(n) and is_secret(n)), None):
            return hit
    return None


def inside(path: Path, parent: Path | None) -> bool:
    return parent is not None and (path == parent or parent in path.parents)


def records_slice(simple) -> bool:
    """`nonslop slice ...` (also as `python3 bin/nonslop slice ...`): records a verify or review."""
    argv = simple.argv
    return any(arg.rsplit("/", 1)[-1] == "nonslop" and argv[i + 1:i + 2] == ["slice"] for i, arg in enumerate(argv))


def moves_shell(raw: list[str]) -> bool:
    """True when a part's words, as written, are the shell's own cd/pushd/popd (`builtin cd` and
    `command cd` too). Behind a runner (`sudo`, `env`, `timeout`, `xargs`) or as a path
    (`/usr/bin/cd`) it runs in a child process and the shell stays where it was."""
    words = list(itertools.dropwhile(SH.ASSIGN.match, raw))[:2]
    if words[:1] in (["builtin"], ["command"]):
        words = words[1:]
    return words[:1] in (["cd"], ["pushd"], ["popd"])


def created_branch(args: list[str]) -> str | None:
    """The new branch of `git switch -c <name>` / `git checkout -b <name>` and their kin."""
    for i, arg in enumerate(args):
        if arg in CREATE_BRANCH and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(("--create=", "--force-create=", "--orphan=")):
            return arg.partition("=")[2]
        if re.fullmatch(r"-[cCbB].+", arg):
            return arg[2:]
    return None


def change_dir(own, places: dict[Place, bool], dirs: list[dict[Place, bool]],
               opaque: bool) -> tuple[dict[Place, bool] | None, bool]:
    """The places after a cd/pushd/popd (None when its target cannot be told), and whether it surely
    succeeds. `opaque`: the command has substitutions, whose text is gone from the words around them."""
    operands = [a for a in own.argv[1:] if a == "-" or not a.startswith("-")]
    if own.prog == "popd":
        return (dirs.pop(), True) if dirs and not operands else (None, False)
    if len(operands) != 1 or opaque or not operands[0] or operands[0] == "-" or re.search(r"^\+|[$*?\[]", operands[0]):
        return None, False
    target = os.path.expanduser(operands[0])
    if target.startswith("~"):
        return None, False  # `~-`, `~+`, `~user`: the shell's directory stack or a home we cannot name
    if own.prog == "pushd":
        dirs.append(places)
    moved = union(*({Place(Path(os.path.normpath(place.cwd / target)), place.switched): unlikely}
                    for place, unlikely in places.items()))
    return moved, all(place.cwd.is_dir() for place in moved)


class Guard:
    def __init__(self, hook_input: dict, config: dict, root: Path):
        self.input = hook_input
        self.config = config
        self.root = root                       # where .nonslop.toml is: this worktree's root
        self.start = start_dir(hook_input)
        # where the part of a command being judged runs; a chained command moves both (see bash_verdict)
        self.cwd = self.start
        self.switched: dict[str, str] = {}
        # past this, refuse rather than check on: a long chain of git calls must not reach the hook's
        # 120 s timeout, where Claude Code would let the call through unchecked
        self.deadline = time.monotonic() + CHECK_BUDGET
        self.subagent = bool(hook_input.get("agent_id"))
        self.top = worktree_root(self.cwd) or root
        self.main = main_root(self.cwd)
        self.linked = self.main is not None and self.top.resolve() != self.main.resolve()
        self.scratch = config.get("env", {}).get("scratch", ".claude/tmp").strip("/")

    # ------------------------------------------------------------ paths

    def path_reason(self, raw: str) -> str | None:
        """Why an edit or shell write to `raw` is refused."""
        path = Path(raw) if os.path.isabs(raw) else self.cwd / raw
        path = Path(os.path.normpath(path))
        roots = [r for r in (self.top, self.main) if r is not None and inside(path, r)]
        if any((path.relative_to(r).as_posix() + "/").startswith(f"{self.scratch}/nonslop/") for r in roots):
            return (f"`{raw}` is nonslop's own state (logs, slice records, retry counters). "
                    "It is written by the hooks and by `nonslop slice ...`, never by hand.")
        installed = PLUGIN_ROOT.resolve()
        develops_plugin = inside(installed, self.top) or inside(installed, self.main) or inside(self.top, installed)
        if inside(path, installed) and not develops_plugin:
            return f"`{raw}` is inside the installed nonslop plugin; the gates are not yours to edit."
        main = self.main
        if main is not None and self.linked and inside(path, main) and not inside(path, self.top):
            within = path.relative_to(main).as_posix() + "/"
            if within.startswith((".claude/worktrees/", f"{self.scratch}/")):
                return None  # another worktree is not the main checkout; scratch is shared on purpose
            return (f"`{raw}` is in the main checkout, but you work in the worktree `{self.top}`. "
                    "Use paths inside your worktree (relative paths are safest).")
        return None

    # ------------------------------------------------------------ git

    def git(self, args: list[str], directory: str | None = None) -> tuple[int, str]:
        return git_out(args, self.cwd / directory if directory else self.cwd)

    def git_reason(self, call) -> str | None:
        sub, args = call.sub, call.args
        shorts, longs, positional = SH.options(args, slop.HOOKED.get(sub, ""), slop.COMMIT_LONG_VALUE)
        isolated = self.subagent or self.linked
        if sub == "push":
            if "f" in shorts or any(name.startswith("--force") for name in longs) or any(p.startswith("+") for p in positional):
                return "force push rewrites a pushed branch. Add a new commit instead; never force-push."
            default = default_branch(self.cwd)
            for refspec in positional[1:]:
                if refspec.rpartition(":")[2].removeprefix("refs/heads/") == default:
                    return (f"`{refspec}` writes to the default branch `{default}`. "
                            "Push your slice branch and open a pull request.")
            if len(positional) <= 1 and "--tags" not in longs and self.branch(call.directory) == default:
                return f"you are on the default branch `{default}`; nothing is pushed to it directly. Branch first."
        if sub == "add" and ("f" in shorts or "--force" in longs):
            return "`git add -f` commits files the project ignores on purpose. Add the files you changed by name."
        if sub == "commit" and "--amend" in longs and self.pushed(call.directory):
            return "`--amend` rewrites a commit that is already pushed. Make a new commit."
        if sub == "rebase" or (sub == "pull" and ("r" in shorts or "--rebase" in longs)):
            if not any(name in ("--abort", "--continue", "--skip", "--quit") for name in longs) and self.pushed(call.directory):
                return "rebasing rewrites pushed commits. Update with `git merge origin/<default>` instead."
        if sub == "worktree" and positional[:1] == ["remove"]:
            return self.worktree_removal_reason(positional[1:])
        if not isolated:
            return None
        if sub == "reset" and "--hard" in longs:
            return "`git reset --hard` discards work. Revert the specific change, or report BLOCKED."
        if sub == "clean" and ("f" in shorts or "--force" in longs) and "n" not in shorts:
            return "`git clean` deletes untracked files, yours or another agent's. Delete the files you made by name."
        if sub == "stash" and positional[:1] not in (["list"], ["show"]):
            return "the stash is shared between worktrees: another agent can pop yours. Commit to your branch instead."
        if sub in ("checkout", "restore") and any(p in (".", ":/", "*") for p in positional):
            return f"`git {sub} .` discards every change in the tree. Restore the specific files by name."
        return None

    def switched_to(self, directory: str | None) -> str | None:
        """The branch an earlier part of this command switched the worktree of `directory` to."""
        if not self.switched:
            return None
        return self.switched.get(str(worktree_root(self.cwd / directory if directory else self.cwd)))

    def branch(self, directory: str | None) -> str:
        return self.switched_to(directory) or self.git(["rev-parse", "--abbrev-ref", "HEAD"], directory)[1]

    def pushed(self, directory: str | None) -> bool:
        """True when HEAD (or the branch an earlier part switched to) is already on a remote branch."""
        switched = self.switched_to(directory)
        for ref in ([switched] if switched else []) + ["HEAD"]:  # a branch still to be created is not a ref yet
            code, out = self.git(["branch", "-r", "--contains", ref], directory)
            if code == 0:
                return bool(out.strip())
        return False

    def new_branch(self, call) -> str | None:
        """The branch `git switch`/`git checkout` leaves HEAD on ("HEAD" when detached), or None when
        it does not move HEAD."""
        args = call.args
        if created := created_branch(args):
            return created
        if "--" in args:
            return None  # `git checkout -- <paths>` restores files
        shorts, longs, positional = SH.options(args)
        if "--detach" in longs or "d" in shorts:
            return "HEAD"
        if not positional:
            return None
        target = positional[0]
        if target == "-":
            code, previous = self.git(["rev-parse", "--abbrev-ref", "@{-1}"], call.directory)
            return previous if code == 0 and previous else None
        if call.sub == "switch":
            return target
        if self.git(["rev-parse", "--verify", "-q", f"refs/heads/{target}"], call.directory)[0] == 0:
            return target
        if self.git(["rev-parse", "--verify", "-q", f"refs/remotes/origin/{target}"], call.directory)[0] == 0:
            return target  # checkout creates the local branch from origin's
        if self.git(["rev-parse", "--verify", "-q", f"{target}^{{commit}}"], call.directory)[0] == 0:
            return "HEAD"
        return None  # a path: files are restored, HEAD stays

    def worktree_removal_reason(self, paths: list[str]) -> str | None:
        for raw in paths:
            path = Path(raw) if os.path.isabs(raw) else self.cwd / raw
            if not path.is_dir():
                continue
            if time.monotonic() > self.deadline:
                return f"checking worktree `{raw}` took too long, so it was not checked. Remove one worktree per call."
            code, dirty = git_out(["status", "--porcelain"], path)
            if code == 0 and dirty:
                return (f"worktree `{raw}` has uncommitted changes; removing it deletes them. "
                        "Commit and push them from that worktree, or ask the owner.")
            code, ahead = git_out(["log", "--oneline", "HEAD", "--not", "--remotes", "-n", "1"], path)
            if code == 0 and ahead and not self.tree_on_default(path):
                return (f"worktree `{raw}` has commits that are on no remote; removing it can strand them. "
                        "Push its branch first.")
        return None

    def tree_on_default(self, path: Path) -> bool:
        """True when the worktree's HEAD content is already a commit on origin's default branch, as
        after a squash merge: its branch head is on no remote, but nothing in it would be lost.
        Squash merges land on the first-parent line, so only that line is read. A git that runs out
        of time reads as False: the removal is refused."""
        code, tree = git_out(["rev-parse", "HEAD^{tree}"], path)
        if code != 0 or not tree:
            return False
        left = int(self.deadline - time.monotonic())
        if left < 1:
            return False
        code, trees = git_out(["log", "--first-parent", "--format=%T", f"origin/{default_branch(path)}"], path,
                              timeout=min(40, left))
        return code == 0 and tree in trees.splitlines()

    # ------------------------------------------------------------ merge

    @staticmethod
    def merged_pr(command) -> str | None:
        """The pull request a `gh pr merge` or merge API call merges ("" for the current branch's)."""
        argv = command.argv
        if command.prog == "gh" and argv[1:3] == ["pr", "merge"]:
            return next((a for a in argv[3:] if not a.startswith("-")), "")
        if command.prog == "gh" and argv[1:2] == ["api"]:
            hit = next((MERGE_API.search(a) for a in argv[2:] if MERGE_API.search(a)), None)
            return hit[1] if hit else None
        return None

    def merge_reason(self, command) -> str | None:
        pr = self.merged_pr(command)
        if pr is None:
            return None
        if self.subagent:
            return "subagents never merge. Report DONE; the owner or the coordinator merges."
        merge = self.config.get("merge", {})
        if merge.get("guard", True) is False:
            return None
        return self.unready_reason(pr, merge)

    def unready_reason(self, pr: str, merge: dict) -> str | None:
        fields = "number,headRefName,headRefOid,state,isDraft"
        code, out = self.run(["gh", "pr", "view", *([pr] if pr else []), "--json", fields])
        try:
            info = json.loads(out) if code == 0 else None
        except json.JSONDecodeError:
            info = None
        if not info:
            return ("could not look this pull request up with `gh pr view`, so its readiness is unknown. "
                    "Check `gh auth status`; if the owner said to merge anyway, they merge it.")
        branch, head = info["headRefName"], info["headRefOid"]
        prefix = self.config.get("done", {}).get("branch_prefix", "claude/")
        if not branch.startswith(prefix):
            return None  # not a slice: the owner's own pull request
        if info.get("state") != "OPEN":
            return f"pull request #{info['number']} is {info.get('state')}, not open."
        need = merge.get("require", ["verify", "review", "ci"])
        problems = slices.merge_blockers(slices.load(self.config, self.cwd, branch) or {"branch": branch}, head, need)
        if "ci" in need and (problem := self.ci_problem(str(info["number"]), merge)):
            problems.append(problem)
        if not problems:
            return None
        return (f"pull request #{info['number']} ({branch} at {head[:9]}) is not proven ready to merge:\n- "
                + "\n- ".join(problems)
                + "\nFix these and merge then. If the owner wants it merged as it is, the owner merges it.")

    def ci_problem(self, number: str, merge: dict) -> str | None:
        code, out = self.run(["gh", "pr", "checks", number, "--required"], combine=True)
        if code != 0 and "no required checks" in out.lower():
            code, out = self.run(["gh", "pr", "checks", number], combine=True)
        if code == 0:
            return None
        if code == 8:
            return "CI is still running: wait for every check"
        if "no checks reported" in out.lower():
            if merge.get("allow_no_ci", False):
                return None
            return "no CI checks ran on this head; absent CI is not passing CI (owner: set [merge].allow_no_ci to accept)"
        return "CI is failing: " + " | ".join(line.split("\t")[0] for line in out.splitlines() if "\tfail" in line)[:200]

    def run(self, args: list[str], combine: bool = False) -> tuple[int, str]:
        try:
            result = subprocess.run(args, cwd=self.cwd, capture_output=True, text=True, timeout=40, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            return 1, str(error)
        return result.returncode, result.stdout + (result.stderr if combine else "")

    # ------------------------------------------------------------ dispatch

    def verdict(self) -> tuple[str, str] | None:
        """(rule, reason) when the call is refused."""
        tool = self.input.get("tool_name", "")
        tool_input = self.input.get("tool_input") or {}
        if not isinstance(tool_input, dict):
            raise TypeError("tool_input is not an object")
        secrets = self.config.get("guard", {}).get("secret_read", True)
        if tool in EDIT_TOOLS:
            path = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
            if not isinstance(path, str):
                raise TypeError("file_path is not a string")
            if path and (reason := self.path_reason(path)):
                return "path-guard", reason
            return None
        if tool in ("Read", "Grep"):
            names = [tool_input.get(key) for key in ("file_path", "path", "glob")]
            hit = next((n for n in names if isinstance(n, str) and is_secret(n)), None)
            if secrets and hit:
                return "secret-read", self.secret_message(hit)
            return None
        if tool != "Bash":
            return None
        command = tool_input.get("command", "")
        if not isinstance(command, str):
            raise TypeError("command is not a string")
        return self.bash_verdict(command)

    def bash_verdict(self, command: str) -> tuple[str, str] | None:
        everything = SH.parse(command)
        if (not self.subagent and self.config.get("merge", {}).get("guard", True) is not False
                and any(self.merged_pr(s) is not None for s in everything)
                and any(records_slice(s) for s in everything)):
            return "merge-guard", ("run `gh pr merge` as its own call, after the review/verify is recorded. "
                                   "In one call the merge is checked before the rest of the call has run.")
        if structured(command, everything):
            simples = unwrapped(command, 0)
            return self.judge_all(simples, self.reachable(simples))
        return self.chain(command)

    def reachable(self, simples: list) -> list[Place]:
        """Every place a structured command could run a part in: the start, and each move target
        found anywhere in it, resolved from every place found before it. A target that cannot be
        resolved adds nothing; the start is judged anyway."""
        places = {Place(self.start): False}
        for simple in simples:
            call = SH.git_call(simple)
            if simple.prog in ("cd", "pushd"):
                moved = [change_dir(simple, {place: False}, [], opaque=False)[0] or {} for place in places]
            elif call and call.sub in ("switch", "checkout"):
                moved = [{self.switch(call, place): False} for place in places]
            else:
                continue
            places = union(places, *moved)
        return list(places)

    def chain(self, command: str) -> tuple[str, str] | None:
        """Judge each part of a plain chain where it runs: an earlier `cd`, `pushd`, `popd`,
        `git switch` or `git checkout` in the same command moves the parts after it. A change inside
        a pipeline or a background job does not leak out of it. A part that may run in more than one
        place (after `||`, after a part `&&`/`||` may skip, after a change that can fail) is judged
        in each and refused if any refuses."""
        # parse() flattens the command; the lexer's tokens still hold the separators between parts
        tokens, subs = SH._lex(command)
        ok = fail = run = places = {Place(self.start): False}
        op, piped, negated = ";", False, False
        seen = places
        dirs: list[dict[Place, bool]] = []  # the pushd stack
        part: list[tuple[str, str]] = []
        for kind, text in [*tokens, ("o", ";")]:
            if kind == "w" or text not in SH.SEPARATORS:
                part.append((kind, text))
                continue
            part, negate = strip_shell_words(part)
            simples = SH.parse(" ".join(shlex.quote(t) if k == "w" else t for k, t in part))
            raw = [t for k, t in part if k == "w"]  # as written, before parse() drops runner prefixes
            part = []
            if simples and (hit := self.judge_all(simples, list(run))):
                return hit
            if not simples:
                if text not in ("|", "|&"):
                    op, run = text, entry(text, ok, fail)
                continue
            if not piped:
                negated = negate
            if text in ("|", "|&"):
                piped = True
                continue
            if piped or text == "&":
                part_ok = part_fail = run
            else:
                part_ok, part_fail = self.move(simples[0], run, dirs, op, opaque=bool(subs),
                                               builtin=moves_shell(raw), known=seen)
            if negated:
                part_ok, part_fail = part_fail, part_ok
            ok, fail = combine(op, ok, fail, part_ok, part_fail)
            seen = union(seen, ok, fail)
            op, piped, run = text, False, entry(text, ok, fail)
        # a substitution runs somewhere in the chain; which part's place is not tracked
        return self.judge_all([s for body in subs for s in SH.parse(body)], list(seen))

    def judge_all(self, simples: list, places: list[Place]) -> tuple[str, str] | None:
        for place in places:
            self.cwd, self.switched = place.cwd, dict(place.switched)
            for simple in simples:
                if time.monotonic() > self.deadline:
                    return "guard-timeout", ("this command took too long to check, so it was not checked. "
                                             "Split it into smaller calls.")
                if hit := self.judge(simple):
                    return hit
        return None

    def move(self, own, run: dict[Place, bool], dirs: list[dict[Place, bool]], op: str, opaque: bool,
             builtin: bool, known: dict[Place, bool]) -> tuple[dict, dict]:
        """Where the chain is after `own` succeeds and after it fails. `builtin`: a cd/pushd/popd the
        shell itself runs, not one behind a runner (`sudo cd` runs in a child and moves nothing).
        `known`: every place the chain may be in so far, for when the pushd stack is lost."""
        call = SH.git_call(own)
        if own.prog in DIR_CHANGERS and builtin:
            moved, certain = change_dir(own, run, dirs, opaque)
            if own.prog != "cd" and (moved is None or not certain or op in ("&&", "||")):
                # bash pushed or popped something we cannot name, or may not have: the stack no
                # longer matches, so a later popd is unknown too
                dirs.clear()
        elif call and call.sub in ("switch", "checkout"):
            # a switch can fail on a dirty tree
            moved = union(*({self.switch(call, place): unlikely} for place, unlikely in run.items()))
            certain = False
        else:
            return run, run
        if moved is None and own.prog != "cd":
            # this part may have landed anywhere the chain has been
            landed = union(run, {place: False for place in known})
            return landed, landed
        if moved is None:  # a target we cannot resolve: judge from the start as well, as before chains were followed
            landed = union(run, {Place(self.start): False})
            return landed, landed
        if certain:
            return moved, {place: True for place in run}
        return moved, run

    def switch(self, call, place: Place) -> Place:
        self.cwd, self.switched = place.cwd, dict(place.switched)
        branch = self.new_branch(call)
        top = worktree_root(self.cwd / call.directory if call.directory else self.cwd)
        if branch is None or top is None:
            return place
        return Place(place.cwd, tuple({**self.switched, str(top): branch}.items()))

    def judge(self, simple) -> tuple[str, str] | None:
        """(rule, reason) when one simple command is refused where it runs (`self.cwd`)."""
        secrets = self.config.get("guard", {}).get("secret_read", True)
        if reason := self.merge_reason(simple):
            return "merge-guard", reason
        call = SH.git_call(simple)
        if call and (reason := self.git_reason(call)):
            return "destructive-git", reason
        for target in slop.write_targets(simple, SH):
            if reason := self.path_reason(target):
                return "path-guard", reason
        if secrets and simple.prog in READERS:
            operands = [a for a in simple.argv[1:] if not a.startswith("-")] + simple.reads
            if hit := next((a for a in operands if is_secret(a)), None):
                return "secret-read", self.secret_message(hit)
        if secrets and INTERPRETER.fullmatch(simple.prog) and (hit := interpreter_secret(simple.argv[1:])):
            return "secret-read", self.secret_message(hit)
        return None

    @staticmethod
    def secret_message(name: str) -> str:
        return (f"`{name}` holds secrets; its contents must not enter the conversation. "
                "Read the `.example` file for the variable names, or ask the owner for what you need.")


def deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"nonslop: {reason}",
    }}))


def main() -> int:
    hook_input = read_hook_input()
    loaded = None
    try:
        loaded = load_config(start_dir(hook_input))
        if loaded is None:
            return 0
        guard = Guard(hook_input, *loaded)
        hit = guard.verdict()
    except INTERNAL_ERRORS as error:  # decide here what a crash in the guard means
        print(f"nonslop guard internal error: {type(error).__name__}: {error}", file=sys.stderr)
        if loaded is None:
            return 0
        append(*loaded, "guard", {"session": hook_input.get("session_id", ""), "decision": "crash",
                                  "error": f"{type(error).__name__}: {error}"[:300]})
        if os.environ.get("SLOP_FAIL_OPEN") != "1":
            deny(f"internal error, so this call was not checked ({type(error).__name__}: {error}). "
                 "Do not retry it in another form; report it to the owner.")
        return 0
    if hit is None:
        return 0
    rule, reason = hit
    # Log the rule and the tool only: a command line can carry tokens or message bodies.
    append(*loaded, "merge-guard" if rule == "merge-guard" else "guard", {
        "session": hook_input.get("session_id", ""), "agent": hook_input.get("agent_id", ""),
        "decision": "deny", "rule": rule, "tool": hook_input.get("tool_name", "")})
    deny(reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
