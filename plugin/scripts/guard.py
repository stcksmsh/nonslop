#!/usr/bin/env python3
"""PreToolUse hook: the rules of rules/core.md that can be decided from the call itself.

Denies, in a project wired with .nonslop.toml:
  - a subagent merging a pull request; the coordinator merging a slice that is not proven ready
    at its current head (verified, reviewed, CI green) -- [merge] in .nonslop.toml;
  - git that destroys or rewrites: force push, push to the default branch, amending or rebasing
    pushed commits, `add -f`, `git add`/`git commit` of a file in the scratch directory; and inside
    a subagent or a linked worktree also `reset --hard`, `clean`, `stash`, whole-tree `checkout`/`restore`; removing a worktree that holds unsaved work;
  - deleting or moving the local branch of an open slice that has commits on no remote (not the branch
    checked out here), pushing over an open slice's branch from a source that is another open slice
    or does not contain what origin holds of it, and removing (`rm -r`, `mv`) the
    folder of slice records, or a parent of it, while a slice is open;
  - an edit that leaves the worktree for the main checkout, or touches nonslop's own state
    (`<scratch>/nonslop/`), the installed plugin or the machine owner's machine.toml;
  - a heavy build (machine.heavy_kind) run without `nonslop heavy`, unless machine.toml says `enforce = false`;
  - a symlink made in the scratch directory (`ln -s`, `cp -s`), and anywhere a deletion that follows
    a symlink: a removed path with a trailing `/` on a link or a symlinked parent; one the shell may
    expand (a pattern or brace, any `$`, quoted or not, a substitution, a `~user`), or one run after a
    `cd` the shell expands, while the project holds any symlink outside `.git` (and outside scratch and
    `.claude/worktrees/` when it cannot reach `.claude`), or more than 200000 entries to look through;
    one run after a `cd` through a link;
    `find -L`/`-H`/`-follow` with a deleting action, `rsync --delete` with `-L` or `-K` or into a link;
  - reading secret files (`.env`, `.secrets`, private keys) into the conversation -- [guard];
  - a subagent running `nonslop slice new|review|close`, or naming nonslop in a command anywhere but
    as a plain top-level call with literal words (or a word to search for).

Every denial names what it matched and what to do instead. An internal error denies too (a guard
that could not look must not answer "allowed") unless SLOP_FAIL_OPEN=1; either way it is logged.
"""

# annotations stay unevaluated, so an older Python loads this far and the guard can say it is too old
from __future__ import annotations

import ast
import base64
import builtins
import fnmatch
import functools
import glob
import importlib
import itertools
import math
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN_ROOT = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(PLUGIN_ROOT / "tools" / "slopstop"))

from nonslop_config import (TOO_OLD, ConfigError, attribution_lines, attribution_problem,  # noqa: E402
                            branch_pulls_path, ci_polling, default_branch, find_config, git_out, load_config, main_root,
                            no_attribution, pull_from_rest, read_hook_input, start_dir, wired_elsewhere, worktree_root)

if TOO_OLD and __name__ == "__main__":  # the modules below may not load on this Python; only a wired project gets here
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"{TOO_OLD}. Install Python 3.11 or newer as `python3`; until then every call here is refused."}}))
    sys.exit(0)

import machine
import slices  # noqa: E402
from log_event import append  # noqa: E402

# slopstop lives outside this directory and stays self-contained; load its two modules by name.
SH = importlib.import_module("shellcmd")
polling = importlib.import_module("polling")  # reads SH, so it loads after the path and Python check
slop = importlib.import_module("slop")
INTERNAL_ERRORS = slop.INTERNAL_ERRORS

MERGE_API = re.compile(r"/pulls/(\d+)/merge\b")
# gh api options that take a value; the rest are switches (--paginate, --silent, -i ...)
GH_API_VALUED = {"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "--input", "-q", "--jq",
                 "-t", "--template", "--cache", "--hostname", "-p", "--preview"}
GH_API_FIELDS = {"-f", "--raw-field", "-F", "--field"}
# GraphQL mutations that merge outside the merge guard, refused for everyone
GRAPHQL_MERGES = re.compile(r"\b(mergePullRequest|enablePullRequestAutoMerge|mergeBranch)\b")
# the GitHub writes a subagent's slice flow makes: open its pull request, edit it, comment on it
SUBAGENT_WRITES = (("POST", re.compile(r"repos/[^/]+/[^/]+/pulls")), ("PATCH", re.compile(r"repos/[^/]+/[^/]+/pulls/\d+")),
                   ("POST", re.compile(r"repos/[^/]+/[^/]+/issues/\d+/comments")))
# -c keys that change where a push goes, or what a git subcommand runs
PUSH_CONFIG = ("remote.", "push.", "branch.")
ALIAS_CONFIG = ("alias.", "include.", "includeif.")
ALIAS_DEPTH = 4
# bash spells a GIT_CONFIG_* assignment many ways (quotes, `read`, `printf -v`), so it is matched coarsely:
# GIT_CONFIG in the text with its quotes removed, beside a word that can set a variable
SETS_VARIABLE = re.compile(r"\b(export|read|declare|env)\b|\bprintf\s+-v\b")
# read-only filters a `gh api graphql` with an @file query may be piped into (see graphql_query)
READ_FILTERS = frozenset({"jq", "head", "tail", "cat", "grep"})
# Secret file names, written as globs so a glob in a command can be matched against them (glob_secret).
SECRET_GLOBS = (".env", ".env.?*", ".envrc", ".secrets", ".netrc", ".npmrc", ".pypirc", ".pgpass", "id_rsa",
               "id_dsa", "id_ecdsa", "id_ed25519", "?*.pem", "?*.key", "credentials*.json", "client_secret*.json",
               "secrets.yml", "secrets.yaml", "?*.tfvars")
# the leading characters of a form that a glob must spell, not take by a `*`: `*.json` and `*.yml` are ordinary
SECRET_STEMS = {"credentials*.json": 11, "client_secret*.json": 13, "secrets.yml": 7, "secrets.yaml": 7}
# secret files known by their place, whose name alone is too common to refuse
SECRET_PATH = re.compile(r"(?:^|/)\.aws/credentials$"
                         r"|(?:^|/)\.ssh/(?!(?:known_hosts[^/]*|authorized_keys|config)$)[^/*?\[{$]+$")
# a `.pem` or `.key` file holding only these is public
PUBLIC_PEM = re.compile(rb" (?:(?:X509 |TRUSTED )?CERTIFICATE|(?:NEW )?CERTIFICATE REQUEST|(?:RSA )?PUBLIC KEY"
                        rb"|PGP PUBLIC KEY BLOCK)-----[ \t]*")
PEM_ENDS = (".pem", ".key")
PEM_MAX = 1 << 20
# cleared for a Bash call that can change files (only_reads): its public files are then judged by name
PUBLIC_OK = True
# programs that only read and print (only_reads); not `sort`, `uniq`, `xxd` or `diff`, which can write
PLAIN_READERS = frozenset({"cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "cut", "strings", "od", "hexdump",
                           "base64", "nl", "tac", "paste", "column", "fold", "rev", "join", "comm", "expand",
                           "unexpand", "fmt", "pr", "cmp", "jq", "ls", "wc", "echo"})
# text the lexer may read otherwise than the shell does: `$'...'`, and a heredoc whose delimiter is not one plain
# or quoted word, as it can hide lines
UNSURE_LEX = re.compile(r"""\$'|(?<!<)<<(?!<)(?!-?[ \t]*(?:\\?[\w.-]+|'[\w.-]+'|"[\w.-]+")(?:[\s|;&<>)]|$))""")
# the one call whose `tee` targets are excused, as it is a single write and nothing else: literal words only
LITERAL_WORD = r"""(?:[ \t]+(?:[\w./=:,@%+-]|'[^']*'|"(?:[^"$`\\]|\\\w)*")+)"""
PLAIN_TEE = re.compile(rf"\s*(?:(?:echo|printf){LITERAL_WORD}*[ \t]*\|[ \t]*)?tee{LITERAL_WORD}+\s*")
# strings in source code (string_literals): what opens one, and the inside of a quoted one, which ends with its line
STRING_OPEN = re.compile(r'"""|\'\'\'|["\'`]')
STRING_INSIDE = {quote: re.compile(rf"(?:\\.|[^{quote}\\\n])*+", re.DOTALL) for quote in "\"'"}
# an interpreter argument after one of these names a file to write
OUTPUT_OPTIONS = {"-o", "--out", "--output"}
# jq's options that take two words, a name and a value; for those in JQ_FILES the value is a file it reads
JQ_NAMED = {"--arg", "--argjson", "--slurpfile", "--rawfile", "--argfile"}
JQ_FILES = {"--slurpfile", "--rawfile", "--argfile"}
SECRET_NAME = re.compile("|".join(fnmatch.translate(g) for g in SECRET_GLOBS), re.IGNORECASE)
SECRET_EXEMPT_ENDS = (".example", ".sample", ".template", ".dist", ".defaults", ".pub")
SECRET_EXEMPT = re.compile("(" + "|".join(re.escape(e) for e in SECRET_EXEMPT_ENDS) + ")$", re.IGNORECASE)
GLOB_CHARS = re.compile(r"[*?\[{]")
VARIABLE = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
MAX_BRACES = 256
DECLARE = {"export", "declare", "typeset", "local", "readonly"}
MAX_GLOB = 64  # longer globs are not walked (glob_secret)
# programs whose first operand is a pattern or a program, not a file, unless one is given by option
PATTERN_FIRST = {"grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "jq", "yq"}
PATTERN_OPTION = re.compile(r"--(regexp|expression|file|from-file)(?:=(.*))?")
READERS = {"cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "cut", "sort",
           "uniq", "strings", "xxd", "od", "hexdump", "base64", "nl", "tac", "bat", "jq", "yq", "source", ".",
           "diff", "cmp", "tee", "envsubst", "dotenv", "paste", "column", "fold", "rev", "join", "comm", "expand",
           "unexpand", "fmt", "pr", "iconv", "cp", "dd"}
GREPS = {"grep", "egrep", "fgrep"}
# grep's short options that take a value: letters after one in a cluster are that value
GREP_VALUED = set("efABCmdD")
# short options that take a value, per pattern-first program; any other program's are `-e` and `-f`
SHORT_VALUED = {**dict.fromkeys(GREPS, GREP_VALUED), "rg": set("efABCmtTgjMErd"), "ag": set("ABCmGg")}
# ag's -A, -B and -C take the next word only when it is a number; otherwise that word is the pattern
AG_NUMERIC = set("ABC")
# ag's long options that take a value only with `=`, and those that take the next word as one
AG_LONG_OPTIONAL = {"--after", "--before", "--context"}
AG_LONG_VALUED = {"--ignore", "--ignore-dir", "--depth", "--path-to-ignore"}
# long options of grep, rg and ag that take a value, as the next word when not given with `=`
LONG_VALUED = {"--after-context", "--before-context", "--context", "--max-count", "--type", "--type-not", "--glob",
               "--iglob", "--replace", "--max-depth", "--threads", "--max-columns", "--encoding", "--sort", "--sortr",
               "--include", "--exclude", "--exclude-dir", "--file-search-regex", "--label", "--devices",
               "--directories", "--binary-files", "--colors", "--type-add", "--pre", "--pre-glob"}
# options with which a search tool reads no file's contents: it prints help, its version or file names
NO_CONTENT = {"rg": {"--version", "-V", "--help", "-h", "--type-list", "--files"},
              "ag": {"--version", "--help", "--list-file-types", "-g"}}
NO_CONTENT.update({grep: {"--version", "-V", "--help"} for grep in GREPS})
# options that make rg or ag read files their ignore rules (.gitignore) would skip, long and short
NO_IGNORE = re.compile(r"--no-ignore(-vcs)?|--unrestricted|--skip-vcs-ignores|--all-types")
NO_IGNORE_LETTERS = {"rg": {"u"}, "ag": {"u", "U", "a"}}
SCAN_MAX = 2000  # entries a recursive search's tree is scanned for, at most (secrets_below)
SUBSTITUTION = re.compile(r"\$\([^()]*\)|`[^`]*`")
SUBSTITUTED = "\x01"  # stands for a substitution's output in a word (substituted_secret)
INTERPRETER = re.compile(r"python(3(\.\d+)?)?|node|deno|bun|ruby|perl|php|sh|bash|zsh|dash|fish")
# a file name inside inline code: a quoted literal, or a word between shell separators
CODE_NAME = re.compile(r"""'([^']+)'|"([^"]+)"|([^\s;&|<>'"`]+)""")
# builtins that change the shell's own state (directory, variables, how `cd` resolves): a `&&` chain
# is not followed past one
SHELL_STATE = {"export", "declare", "typeset", "local", "readonly", "set", "shopt", "alias", "unalias", "unset",
               "enable", "source", ".", "eval", "exec", "builtin", "command", "popd", "dirs", "hash", "trap"}
URL_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
SCP_URL = re.compile(r"(?:[^@/:]+@)?([^/:]+):(.*)")
PATH_LIKE = re.compile(r"[\w./~@+-]+")
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
# a longer command is judged only where it starts: following its moves could outrun the time budget
MAX_TRACKED = 16384
CHECK_BUDGET = 60  # seconds; one more step's git or gh calls must still fit in the hook's 120 s
CREATE_BRANCH = ("-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan")
# programs that only pass a heredoc's text on or store it: a body naming a secret is not read by them
TEXT_ONLY = {"cat", "tee", "echo", "printf", "gh", "git", "cd", "pushd", "popd", "mkdir", "true", ":"}
# `nonslop` as a word or a path's last part; not `.nonslop.toml`, `nonslop_config`, `tmp/nonslop/` or an
# agent's or skill's name
NONSLOP = re.compile(r"(?<![\w.-])nonslop(?![\w./-]|:(?:builder|reviewer|coordinator|wire)\b)")
# in a heredoc body: a path other than the CLI's, not called with `slice`
NONSLOP_PATH = re.compile(r"(?<=/)(?<!bin/)(?<!cli/)" + NONSLOP.pattern + r"(?![\s,]+slice\b)")
NONSLOP_PROG = re.compile(r"(?:.*/)?(?:bin|cli)/nonslop|nonslop")
NONSLOP_WORD = re.compile(r"[^\s\"'`;&|()]*" + NONSLOP.pattern + r"[^\s\"'`;&|()]*")  # for the deny text
# a GitHub repo slug or path given to gh (`--repo o/nonslop`, `repos/o/nonslop/pulls/5`, a URL), and a
# remote URL with its host given to git: names of a repository, which gh and git do not run
GH_REPO = re.compile(r"(?:https://[\w.-]+/|repos/)?\w[\w.-]*/nonslop(?:/[\w.-]+)*/?")
GIT_URL = re.compile(r"(?:(?:https|ssh|git)://\w[\w.-]*(?::\d+)?/|\w[\w.-]*@\w[\w.-]*:)(?:[\w.-]+/)*nonslop(?:\.git)?/?")
REPO_CALLS = {"gh": {"pr", "issue", "api", "run", "workflow", "search", "label"},
              "git": {"clone", "fetch", "ls-remote", "pull", "remote"}}
# the programs a subagent may name nonslop to: they only read, and run nothing they are given
SEARCHERS = {"grep", "egrep", "fgrep", "cat", "head", "tail", "wc", "diff"}
NOT_LITERAL = re.compile(r"[$`*?\[{]")  # a word the shell may expand into other words
# folders of installed packages, full of links: walked only for a removal that may reach into them
DEPENDENCIES = {"node_modules", ".venv", "venv"}
SCAN_CAP = 200000  # entries the guard lists, once per command, to find a symlink in the project (project_link)
TOO_MANY = "\0too many"  # project_link: the walk passed SCAN_CAP
FILE_GIT = {"add", "diff", "log", "show", "blame", "status", "restore", "checkout"}
# words that set what a later call runs: a variable, an alias, a sourced file, git's config or helpers
SETTERS = {"export", "declare", "typeset", "readonly", "local", "set", "env", "alias", "source", ".", "eval", "exec"}
GIT_RUNS = re.compile(r"--ext-diff|--textconv|-c|--config-env(=.*)?|--exec-path(=.*)?")
# git subcommands that change the work tree, the index or HEAD of the checkout they run in, and their
# first arguments that only read
CHECKOUT_WRITES = {"add", "am", "apply", "bisect", "checkout", "checkout-index", "cherry-pick", "clean", "commit",
                   "filter-branch", "merge", "mv", "pull", "read-tree", "rebase", "reset", "restore", "revert", "rm",
                   "sparse-checkout", "stash", "switch", "update-index"}
READ_FORMS = {"stash": {"list", "show"}, "bisect": {"log", "view", "visualize"}, "sparse-checkout": {"list"}}
APPLY_READS = {"--check", "--stat", "--numstat", "--summary"}
# those that add commits to a branch, and those that take some off
ADDS_COMMITS = {"am", "cherry-pick", "commit", "merge", "pull", "revert"}
DROPS_COMMITS = {"filter-branch", "rebase", "reset", "update-ref"}
REBASE_VALUED = ("--onto", "--exec", "--strategy", "--strategy-option", "--empty", "--whitespace")
PULL_VALUED = ("--strategy", "--strategy-option", "--depth", "--deepen", "--shallow-since", "--shallow-exclude",
               "--upload-pack", "--server-option", "--jobs", "--negotiation-tip", "--refmap")
FILTER_VALUED = ("--setup", "--subdirectory-filter", "--env-filter", "--tree-filter", "--index-filter",
                 "--parent-filter", "--msg-filter", "--commit-filter", "--tag-name-filter", "--original", "--state-branch")
PULL_MERGES = re.compile(r"(--rebase=|-r)(false|no|off|0)|--no-rebase")
REWRITE_GIT_LIMIT = 5  # seconds for one git call that judges a rewrite; the first to fail ends the judging
# a command that points git at a repository other than the one of its directory
GIT_ELSEWHERE = re.compile(r"GIT_(COMMON_)?DIR|GIT_WORK_TREE|--(git-dir|work-tree)[= ][^\s;&|-]")
# data_only: programs that only read, whatever they are given
READ_PROGRAMS = {"ls", "stat", "du", "realpath", "readlink", "basename", "dirname", "cmp", "diff", "md5sum", "sha256sum",
                 "cat", "head", "tail", "wc", "cd", "pwd", "true", "false", ":", "echo"}
# and those that only read without these options, which run something or write a file. Their words must be
# literal: an expansion could be such an option. `test -v` and `printf -v` evaluate a subscript.
READ_UNLESS = {**dict.fromkeys(("grep", "egrep", "fgrep"), re.compile(r"--(pager|filter|view|save-config).*")),
               "find": re.compile(r"-(exec|ok|delete|fprint|fls).*"), "file": re.compile(r"-[^-]*C.*|--c.*"),
               "date": re.compile(r"-[^-]*s.*|--s.*"), **dict.fromkeys(("test", "[", "printf"), re.compile(r"-v.*"))}
READ_GIT = {"blame", "describe", "diff", "grep", "log", "ls-files", "ls-tree", "merge-base", "rev-list", "rev-parse",
            "shortlog", "show", "status"}
GIT_LISTS = (["branch"], ["branch", "-a"], ["branch", "-vv"], ["branch", "--show-current"], ["remote", "-v"],
             ["stash", "list"], ["worktree", "list"])
GIT_HANDS_OVER = re.compile(r"-[^-]*O.*|--(ou|ext|textc|op).*")
CLONE_URL = re.compile(r"(?:(?:https|ssh|git)://\w[\w.-]*(?::\d+)?/|\w[\w.-]*@\w[\w.-]*:)\S+")
CLONE_OPTION = re.compile(r"-q|--quiet|--depth=\d+|--branch=[\w./-]+")
# the operators data_only reads; any other (a subshell, `case`, `&`, a heredoc) is judged as a mention
PLAIN_OPERATORS = {"&&", "||", ";", "|", "\n", "<", ">", ">>", ">&", "&>"}
# an expansion other than `$name` or `${name}`, which the lexer may read otherwise than the shell, and the
# names git reads from its environment
ODD_WORDS = re.compile(r"GIT_|`|<<|\$(?!\w|\{\w+\})")


# a program that only edits text (text_program): the modules, builtins and attribute names it may use. Any other
# name, however harmless, makes it a program that may start another
TEXT_MODULES = frozenset("__future__ ast collections difflib glob hashlib itertools json math os.path pathlib re string "
                         "sys textwrap tomllib os".split())
TEXT_BUILTINS = frozenset(
    "AssertionError Exception FileNotFoundError IndexError KeyError OSError StopIteration SyntaxError SystemExit "
    "UnicodeDecodeError ValueError abs all any bool bytes chr dict divmod enumerate filter float frozenset hash int isinstance "
    "iter len list map max min next open ord print range repr reversed round set slice sorted str sum tuple zip".split())
TEXT_ATTRIBUTES = frozenset(
    "DOTALL IGNORECASE M MULTILINE Path S VERBOSE add append argv basename center chain compile copy count cwd decode dedent "
    "deque defaultdict Counter difference dirname dump dumps encode end endswith escape exists exit extend find findall "
    "finditer flush format fromkeys fullmatch get glob group groupby groups hexdigest indent index insert intersection is_dir "
    "is_file isalnum isalpha isdigit isdir isfile isspace items iterdir join keys lineno listdir ljust load loads lower lstrip "
    "makedirs match mkdir most_common name parent parents partition parts path pop product read read_bytes read_text readlines "
    "relative_to remove removeprefix removesuffix replace resolve reverse rfind rglob rindex rjust rpartition rsplit rstrip "
    "search setdefault sha256 sort span split splitlines start startswith stderr stdout stem strip sub subn suffix title "
    "unified_diff union update upper values with_name with_suffix write write_bytes write_text writelines zfill".split())
FILE_ATTRIBUTES = {"read_text", "read_bytes", "write_text", "write_bytes", "replace", "remove", "mkdir", "makedirs", "copy"}
SETS_NAMED = DECLARE | {"read", "printf", "let", "unset", "mapfile", "readarray", "getopts"}
SETTLED_VALUE = re.compile(r"[\w./][\w./@+-]*")
# programs that start no other and run nothing they are given, beside those of reads_only; the words with which
# git and gh do the same; the wrappers that change only how a program runs
INERT = {"chmod", "column", "cp", "cut", "df", "free", "jq", "mkdir", "mv", "nl", "nproc", "pgrep", "ps", "rm", "ruff", "seq", "sleep",
         "tee", "touch", "tr", "uniq", "uptime", "wait", "which"}
INERT_GIT = {"add", "branch", "checkout", "clone", "commit", "fetch", "mv", "push", "restore", "rm", "switch"}
INERT_GIT_OPTION = re.compile(r"-[qbBmFAr]|-qm|--quiet|--cached|--staged|--shared|--local|--no-local|--depth(=\d+)?|--")
INERT_GH = {("issue", "view"), ("issue", "list"), ("pr", "checks"), ("pr", "create"), ("pr", "list"), ("pr", "view"), ("run", "list"),
            ("run", "view")}
INERT_PREFIX = re.compile(r"timeout|nice|time|nohup|env|\d+[smh]?|-n|-k|-u|[A-Z]+|[a-z]+=\w*")
SED_LINE = r"(?:\d+|\$|/(?:[^/\\\n]|\\.)*/)"
SED_COMMAND = rf"\s*(?:{SED_LINE}(?:,\+?{SED_LINE})?)?!?(?:[pdq=]|s(?P<sep%d>[|/#,@])(?:(?!(?P=sep%d))[^\\\n]|\\.)*(?P=sep%d)(?:(?!(?P=sep%d))[^\\\n]|\\.)*(?P=sep%d)[gIp\d]*)\s*"
SED_EDIT = re.compile(SED_COMMAND.replace("%d", "1"))
AWK_RUNS = re.compile(r"system|getline|[|@]|print[^;}\n]*>")
# a variable no program reads from its environment to choose what it runs
OWN_VARIABLE = re.compile(r"[A-Z]\d?|(?!path$)[a-z_]\w*|CLAUDECODE|TMPDIR|LC_ALL|LANG|PYTHONDONTWRITEBYTECODE")
# where a file written now is run later without being named
RUN_LATER = re.compile(r"\bhooks\b|\.husky|\.git(?:/|config|attributes)|\bbin/|/\.\w*(?:rc|profile)\b")
# a call whose subcommand is written out right after the name: no quote, expansion or redirection between
LITERAL_CALL = re.compile(NONSLOP.pattern + r"[\"']?[ \t]+[a-z][a-z-]*(?![^\s;&|)])")
# a directory `nonslop`, which cannot be the CLI
NONSLOP_DIRECTORY = re.compile(r"(?!(?:.*/)?(?:bin|cli)/nonslop$)[\w./~@+-]*/nonslop")


@dataclass(frozen=True)
class Place:
    """Where a part of a command may run: its directory, and the branch each worktree may have been
    switched to by a `git switch`/`git checkout` in the command (worktree root -> branch)."""
    cwd: Path
    switched: tuple[tuple[str, str], ...] = ()
    unknown: bool = False  # a cd to a variable went where this hook cannot tell (change_dir)
    tail: str = ""  # when unknown: the literal path the cds walked below that variable (`$D/tools` -> tools)


class Unjudged(Exception):
    """A git call that judges a history rewrite failed or ran too long."""


def raw_segments(command: str) -> list[list[str]] | None:
    """The words of each command as written, wrappers and keywords included. None when one holds a
    substitution or a redirect to a file, or when the lexer may read the text otherwise than the shell."""
    if "`" in command or "$(" in command or UNSURE_LEX.search(command):
        return None
    tokens, subs = SH._lex(command)
    segments: list[list[str]] = [[]]
    operator = ""
    for kind, text in tokens:
        if kind == "w" and operator:  # the target of a redirection
            harmless = text == "/dev/null" or (operator == ">&" and (text.isdigit() or text == "-"))
            if ">" in operator and not harmless:
                return None
            operator = ""
        elif kind == "w":
            segments[-1].append(text)
        elif text in SH.SEPARATORS:
            segments.append([])
            operator = ""
        else:
            operator = text
    return None if subs else [words for words in segments if words]


def only_reads(segments: list[list[str]] | None) -> bool:
    """Whether nothing in the call can change a file or the directory: every command in it is a plain
    reader. A file is judged before the call runs, so only then is it the file that gets read."""
    return segments is not None and all(plain_read(words) for words in map(in_loop, segments) if words)


def runs_one_script(segments: list[list[str]] | None) -> bool:
    """Whether the call is one interpreter beside plain readers and `cd`, so that nothing before it can
    make a file. Its script or its inline code must come first: an option in front, or one after the
    code, may set the directory it reads from."""
    others = [words for words in segments or [] if words[0] != "cd" and not plain_read(words)]
    if len(others) != 1:
        return False
    prog, *args = others[0]
    prog = prog.rsplit("/", 1)[-1]
    if not INTERPRETER.fullmatch(prog) or prog in SH.SHELLS:
        return False
    if args[:1] in ([], ["-"]):
        return True
    if args[0] in ("-c", "-e", "-p"):
        operands = args[2:]
    elif "." in args[0] or "/" in args[0]:
        operands = args[:1]
    else:
        return False  # a subcommand (`bun run`), whose options may follow
    return all(PATH_LIKE.fullmatch(word) and word[0] != "-" for word in operands)


def in_loop(words: list[str]) -> list[str]:
    """The command a segment holds behind shell keywords; a `for` header runs none. A loop variable in
    capitals may be `PATH`, so such a header is not passed over."""
    while words and words[0] in SH.KEYWORDS:
        words = words[1:]
    header = words[:1] == ["for"] and words[2:3] == ["in"] and words[1].islower()
    return [] if header else words


def plain_read(words: list[str]) -> bool:
    """One command, as written, that only reads: a wrapper or a path to a program is not one."""
    if words[0] == "openssl":
        return words[1:2] == ["x509"] and "-in" in words and not any(
            re.match(r"--?(?:(?:out|writerand)(?:=|$)|CA)", word) for word in words)
    if words[0] == "rg" and any(word.startswith(("--pre", "--hostname-bin")) for word in words):
        return False  # these run a program
    return words[0] in PLAIN_READERS


def is_secret(path: str, base: Path | None = None) -> bool:
    """`path` names a secret file. A relative one is looked at on disk only when `base`, the directory
    it is read from, is known."""
    name = path.rstrip("/").rsplit("/", 1)[-1]
    named = bool(SECRET_NAME.match(name))
    if not (named or SECRET_PATH.search(path)) or SECRET_EXEMPT.search(name):
        return False
    full = os.path.join(base or "", expand_home(path))
    if not os.path.isabs(full):
        return True
    # a directory below ~/.ssh is not a file directly in it
    return not (PUBLIC_OK and is_public(full) or (not named and os.path.isdir(full)))


def is_public(path: str) -> bool:
    """A `.pem` or `.key` file that exists and holds certificates, requests or public keys only."""
    if not path.lower().endswith(PEM_ENDS):
        return False
    try:
        if not os.path.isfile(path) or os.path.getsize(path) >= PEM_MAX:
            return False
        with open(path, "rb") as handle:
            data = handle.read(PEM_MAX)
    except OSError:
        return False
    labels = re.findall(rb"-----BEGIN([^\r\n]*)", data)
    return bool(labels) and all(PUBLIC_PEM.fullmatch(label) for label in labels)


def names_secret(word: str, base: Path | None = None) -> bool:
    """`word` can name a secret file once the shell expands it: as written, or any name one of its
    brace alternatives can match as a glob. A last path part made only of `*` and `?` is the
    ordinary "every file" glob, not one aimed at a secret, and passes."""
    if not GLOB_CHARS.search(word):
        return is_secret(word, base)
    for alternative in braces(word):
        name = alternative.rstrip("/").rsplit("/", 1)[-1]
        if not GLOB_CHARS.search(name):
            if is_secret(alternative, base):
                return True
        elif set(name) - {"*", "?"} and glob_secret(name):
            return True
    return False


def braces(word: str) -> list[str]:
    """The words shell brace expansion makes of `word` (`{a,b}`; `{a..b}` stays as written), at most
    MAX_BRACES; past that the rest stay unexpanded."""
    done, todo = [], [word]
    while todo and len(done) + len(todo) < MAX_BRACES:
        current = todo.pop()
        group = brace_group(current)
        if group is None:
            done.append(current)
            continue
        start, end, parts = group
        todo += [current[:start] + part + current[end + 1:] for part in parts]
    return done + todo


def brace_group(word: str) -> tuple[int, int, list[str]] | None:
    """The first `{...}` in `word` with a comma at its own level: (start, end, its alternatives)."""
    for start, char in enumerate(word):
        if char != "{":
            continue
        depth, parts, last = 0, [], start + 1
        for end in range(start, len(word)):
            if word[end] == "{":
                depth += 1
            elif word[end] == "}":
                depth -= 1
                if depth == 0:
                    if parts:
                        return start, end, [*parts, word[last:end]]
                    break
            elif word[end] == "," and depth == 1:
                parts.append(word[last:end])
                last = end + 1
    return None


def glob_tokens(pattern: str) -> tuple:
    """A glob as tokens: None for `*`, else (negated, ranges) for the one character it takes."""
    tokens, i = [], 0
    while i < len(pattern):
        char = pattern[i]
        if char == "*":
            tokens.append(None)
        elif char == "?":
            tokens.append((True, ()))
        elif char == "[" and (bracket := glob_class(pattern, i)):
            negated, ranges, i = bracket
            tokens.append((negated, tuple(ranges)))
        else:
            tokens.append((False, ((char, char),)))
        i += 1
    return tuple(tokens)


def glob_class(pattern: str, start: int) -> tuple[bool, list[tuple[str, str]], int] | None:
    """The bracket expression at `pattern[start]`: (negated, ranges, index of its `]`); None when the
    `[` is unclosed and so a plain character."""
    i = start + 1
    negated = i < len(pattern) and pattern[i] in "!^"
    i += negated
    first = i
    while i < len(pattern) and (pattern[i] != "]" or i == first):
        i += 1
    if i >= len(pattern):
        return None
    body, ranges, k = pattern[first:i], [], 0
    while k < len(body):
        if k + 2 < len(body) and body[k + 1] == "-":
            ranges.append((body[k], body[k + 2]))
            k += 3
        else:
            ranges.append((body[k], body[k]))
            k += 1
    return negated, ranges, i


def glob_secret(pattern: str) -> bool:
    """Whether some secret name that is not exempt matches the glob `pattern`, decided against the
    secret name forms, not the directory. Walks the glob, one secret form and the exempt endings
    together over the characters any of them names plus one stand-in (None) for every other. As in
    the shell, a leading `.` is only matched by a `.` written in the glob. For the extension forms
    (`?*.pem`) the extension must be spelled by the glob, not taken by a `*`: `*.pe?` is a key,
    `README*` is not. A glob too long to walk in time counts as a hit."""
    if len(pattern) > MAX_GLOB:
        return True
    tokens = glob_tokens(pattern)
    known = {c for g in SECRET_GLOBS + SECRET_EXEMPT_ENDS for c in g + g.upper()}
    known |= {c for token in tokens if token for pair in token[1] for c in pair}
    symbols = [*sorted(known), None]
    dot = (False, ((".", "."),))

    def takes(token, symbol) -> bool:
        negated, ranges = token
        if symbol is None:  # some character outside `known` falls in (or outside) the brackets
            return negated or any(ord(hi) - ord(lo) + 1 > sum(lo <= c <= hi for c in known) for lo, hi in ranges)
        return any(lo <= symbol <= hi for lo, hi in ranges) != negated

    @functools.cache
    def moves(glob: tuple, i: int, symbol) -> list[tuple[int, int, bool]]:
        """(token index, next position, whether a `*` took it) for each way `symbol` is taken."""
        return [(k, k, True) if glob[k] is None else (k, k + 1, False) for k in skips(glob, i)
                if k < len(glob) and (glob[k] is None or takes(glob[k], symbol))]

    for secret in SECRET_GLOBS:
        form, extension, stem = glob_tokens(secret), secret.startswith("?*"), SECRET_STEMS.get(secret, 0)
        todo = [(0, 0, "", True)]
        seen = set(todo)
        while todo:
            i, j, tail, first = todo.pop()
            if len(tokens) in skips(tokens, i) and len(form) in skips(form, j) and not tail.endswith(SECRET_EXEMPT_ENDS):
                return True
            for symbol in symbols:
                lower = symbol.lower() if symbol else None
                after = exempt_tail(tail + (lower or "\0"))
                for k, i2, starred in moves(tokens, i, symbol):
                    if first and symbol == "." and not (k == 0 and tokens[0] == dot):
                        continue
                    for spot, j2, _ in moves(form, j, lower):
                        if starred and (extension and spot >= 2 or spot < stem):
                            continue
                        state = (i2, j2, after, False)
                        if state not in seen:
                            seen.add(state)
                            todo.append(state)
    return False


def skips(glob: tuple, i: int) -> list[int]:
    """`i` and every position a run of `*` from it can be skipped to."""
    out = [i]
    while i < len(glob) and glob[i] is None:
        i += 1
        out.append(i)
    return out


@functools.cache
def exempt_tail(text: str) -> str:
    """The longest ending of `text` that can still grow into an exempt ending."""
    return next(text[k:] for k in range(len(text) + 1) if any(e.startswith(text[k:]) for e in SECRET_EXEMPT_ENDS))


def reader_secret(simple, literal: frozenset = frozenset(), base: Path | None = None) -> str | None:
    """A secret file a reading program is given, or one a redirection with no program reads
    (`$(< .env)`). A pattern or program operand, and a word in `literal` (its glob characters were
    quoted), is only checked as written, not as a glob."""
    if simple.prog not in READERS and simple.argv:
        return None
    operands = [a for a in simple.argv[1:] if not a.startswith("-")]
    if simple.prog in PATTERN_FIRST:
        operands = pattern_files(simple.argv)
    elif simple.prog == "cp" and operands and not any(a.startswith(("-t", "--target-directory")) for a in simple.argv):
        operands = operands[:-1]  # the last one is where it copies to
    elif simple.prog == "dd":
        operands = [a[3:] for a in simple.argv[1:] if a.startswith("if=")]
    return next((a for a in operands + simple.reads
                 if (is_secret if a in literal else names_secret)(a, base)), None)


def pattern_files(argv: list[str]) -> list[str]:
    """The files a program whose first operand is a pattern or program (`grep`, `jq`, `sed`) reads:
    the value of `-f`/`--file`, and the operands after the pattern. A pattern given by `-e` or `-f`
    makes every operand a file. Other options' values count as operands, so a value can only make
    the guard take a word for a file, never miss one."""
    return search_words(argv)[0]


def search_words(argv: list[str]) -> tuple[list[str], list[tuple[str, str | None, str | None]]]:
    """pattern_files of `argv`, and its options in order as (word, letter, value): the letter of a
    short option that takes a value ("" for a long one) and that value; None and None for a flag."""
    prog = argv[0].rsplit("/", 1)[-1] if argv else ""
    files, operands, options, given, i = [], [], [], False, 1
    while i < len(argv):
        arg, i = argv[i], i + 1
        if arg == "--":
            operands += argv[i:]
            break
        if prog == "jq" and arg in JQ_NAMED:
            if arg in JQ_FILES:
                files += argv[i + 1:i + 2]
            i += 2
            continue
        if not arg.startswith("-") or arg == "-":
            operands.append(arg)
            continue
        kind, value = pattern_option(arg, prog) or (None, None)
        if kind is not None and value is None:
            following = argv[i] if i < len(argv) else ""
            if not (prog == "ag" and kind in AG_NUMERIC and not following.isdigit()):
                value, i = following, i + 1
        if kind == "f":
            files.append(value)
        given = given or kind in ("e", "f")
        options.append((arg, kind, value))
    return files + (operands if given else operands[1:]), options


def short_flags(arg: str, prog: str) -> set[str]:
    """The letters of a short option cluster (`-rn`) that take no value: those before the first that does."""
    if arg[:1] != "-" or arg[1:2] in ("", "-"):
        return set()
    valued = SHORT_VALUED.get(prog, "ef")
    return set(arg[1:next((k for k, c in enumerate(arg) if k and c in valued), len(arg))])


def pattern_option(arg: str, prog: str) -> tuple[str, str | None] | None:
    """For an option of `prog` that takes a value: its letter ("e" for a pattern, `-e`/`--regexp`; "f"
    for a file of them, `-f`/`--file`; "" for a long one) and its value when it is in the same word."""
    if long := PATTERN_OPTION.fullmatch(arg):
        return ("f" if "file" in long[1] else "e"), long[2]
    if arg.startswith("--"):
        if prog == "ag" and arg in AG_LONG_OPTIONAL:
            return None
        return ("", None) if arg in LONG_VALUED or prog == "ag" and arg in AG_LONG_VALUED else None
    valued = SHORT_VALUED.get(prog, "ef")
    k = next((k for k, c in enumerate(arg) if k and c in valued), None)
    return None if k is None else (arg[k], arg[k + 1:] or None)


def substituted_secret(texts: list[str]) -> str | None:
    """A secret file a reader is given through a word built around a command substitution
    (`cat "$(printf .e)nv"`): the substitution may print anything, so it is read as a glob, `*`
    or, where it starts a name, `.*` too. A name that is only a substitution (`cat "$(ls)"`) is
    the ordinary every-file case and passes."""
    def readings(word: str) -> list[str]:
        name = word.rsplit("/", 1)[-1]
        if SUBSTITUTED not in word or not name.replace(SUBSTITUTED, ""):
            return [word.replace(SUBSTITUTED, "*")]
        dotted = word[:len(word) - len(name)] + "." + name if name.startswith(SUBSTITUTED) else word
        return [word.replace(SUBSTITUTED, "*"), dotted.replace(SUBSTITUTED, "*")]

    for text in texts:
        masked, previous = text, None
        while masked != previous:
            previous, masked = masked, SUBSTITUTION.sub(SUBSTITUTED, masked)
        if masked == text:
            continue
        for simple in SH.parse(masked, keywords=True):
            argv = [list(w) for w in itertools.product(*(readings(a) for a in simple.argv))]
            for words in argv[:MAX_BRACES]:
                if hit := reader_secret(SH.Simple(words, reads=[r.replace(SUBSTITUTED, "*") for r in simple.reads])):
                    return hit
    return None


def recursive_search(simple, cwd: Path, piped: bool) -> tuple[list[str], str] | None:
    """The directories a recursive grep, rg or ag run in `cwd` searches, and the option that would
    leave a file `{}` out of it; None for a call that searches no tree. rg and ag given no path read
    their input when it is `piped` (or redirected) instead of searching `.`; grep -r searches `.`."""
    prog = simple.prog
    operands, options = search_words(simple.argv)
    # a word counts as an option only where one stands, not as the value of -e and the like
    if any(word in NO_CONTENT.get(prog, ()) for word, _, _ in options):
        return None
    if prog in GREPS:
        recursive = any(word in ("--recursive", "--dereference-recursive", "--directories=recurse")
                        or {"r", "R"} & short_flags(word, prog)
                        or (value == "recurse" and (kind == "d" or word == "--directories"))
                        for word, kind, value in options)
        flag = "--exclude={}"
    else:
        recursive, flag = prog in ("rg", "ag"), "-g '!{}'" if prog == "rg" else "--ignore {}"
    if not recursive:
        return None
    # an operand that is no path may be an option's value read as the pattern (`rg -m 1 TOKEN`)
    if any(GLOB_CHARS.search(a) or "/" in a or os.path.lexists(cwd / os.path.expanduser(a)) for a in operands):
        return [a for a in operands if os.path.isdir(cwd / os.path.expanduser(a))], flag
    if simple.prog not in GREPS and (piped or simple.reads or simple.heredocs):
        return None
    return ["."], flag


def search_skips(simple, name: str, relative: str) -> bool:
    """`simple`'s own options leave the file `relative` (base name `name`) out of its search."""
    def hits(pattern: str) -> bool:
        return any(fnmatch.fnmatch(t, pattern) or fnmatch.fnmatch(t, pattern.removeprefix("**/"))
                   for t in (name, relative))
    values: dict[str, list[str]] = {}
    for word, kind, value in search_words(simple.argv)[1]:
        key, eq, attached = word.partition("=")
        if kind:
            key = "-" + kind
        elif kind is None:
            value = attached if eq else None
        if value is not None:
            values.setdefault(key, []).append(value)
    if simple.prog in GREPS:
        includes = values.get("--include", [])
        return (any(hits(g) for g in values.get("--exclude", []))
                or bool(includes) and not any(hits(g) for g in includes)
                or any(relative.startswith(d.rstrip("/") + "/") for d in values.get("--exclude-dir", [])))
    # rg's type filter keeps only files of that type, and no type is a secret file; ag's -t is a flag
    if simple.prog == "rg" and (values.get("-t") or values.get("--type")):
        return True
    globs = values.get("-g", []) + values.get("--glob", []) + values.get("--iglob", [])
    if any(g.startswith("!") and hits(g[1:]) for g in globs) or any(hits(g) for g in values.get("--ignore", [])):
        return True
    return any(not g.startswith("!") for g in globs) and not any(hits(g) for g in globs if not g.startswith("!"))


def secrets_below(top: Path) -> list[Path]:
    """Secret files in `top` and in its subdirectories, two levels down at most: a search deeper
    than that is not followed, to keep the hook fast."""
    found, todo, seen = [], [(top, 0)], 0
    while todo:
        folder, depth = todo.pop()
        try:
            entries = [(e, e.is_dir(follow_symlinks=False)) for e in sorted(os.scandir(folder), key=lambda e: e.name)]
        except OSError:
            continue
        for entry, is_dir in entries:
            seen += 1
            if seen > SCAN_MAX:
                return found
            if is_dir:
                if depth == 0 and entry.name != ".git":
                    todo.append((Path(entry.path), 1))
            elif is_secret(entry.path):
                found.append(Path(entry.path))
    return found


def piped_argvs(texts: list[str]) -> Counter:
    """How often each command in `texts` (by its words) reads a stream on its stdin: one after `|`
    or `|&`, also as the first command of a `( ... )` or `{ ...; }` group there, or one given a `<<<`
    string."""
    found: Counter = Counter()
    texts = list(texts)
    for text in texts:
        try:
            tokens, subs = SH._lex(text)
        except ValueError:
            continue
        texts += subs  # appended while iterating, so substitutions within substitutions are read too
        argv, piped, target = [], False, False
        for kind, word in [*tokens, ("o", "\n")]:
            if kind == "o":
                if word in SH.SEPARATORS:
                    while argv and SH.ASSIGN.match(argv[0]):
                        argv.pop(0)
                    if piped and argv:
                        found[tuple(argv)] += 1
                    piped = word in ("|", "|&") or (word == "(" and piped and not argv)
                    argv = []
                piped = piped or word == "<<<"
                target = word not in SH.SEPARATORS  # a redirection: the next word is its target
            elif target:
                target = False
            elif not (word == "{" and piped and not argv):
                argv.append(dequoted(word))
    return found


# `cat` options that leave it reading stdin; `--help` and `--version` are not among them
CAT_READS = re.compile(r"-[A-Za-z]*|--(number|number-nonblank|squeeze-blank|show-(all|ends|tabs|nonprinting))?")
BLOCK_OPENS = {"{", "if", "while", "until", "for", "select", "[["}
BLOCK_CLOSES = {"}", "fi", "done"}


def piped_parts(tokens: list, heredocs: set[int]) -> Iterator[tuple[list[str], str, bool]]:
    """(words, the separator after them, whether something is fed to their stdin) of each part of a
    command. `heredocs` holds the token index after each `<<`."""
    words, start, target, fed, piped, last = [], 0, False, False, False, ""
    for index, (kind, word) in enumerate([*tokens, ("o", "\n")]):
        if kind == "w" or word not in SH.SEPARATORS:
            if kind == "o":
                fed = fed or word.startswith("<")
            elif not target:
                words.append(word)
            target = kind == "o"
            continue
        if word == "\n" and not words and last in ("|", "|&", "&&", "||"):  # the list goes on
            continue
        yield words, word, fed or piped or any(start <= at <= index for at in heredocs)
        piped, last = word in ("|", "|&"), word
        words, start, target, fed = [], index + 1, False, False


def past_blocks(words: list[str]) -> tuple[int, list[str]]:
    """How many compound commands the leading keywords of `words` open (negative: close), and the
    words of the command behind them."""
    depth, at = 0, 0
    # `function` and `coproc` stay: the word after them may be a name, and a coproc reads a pipe
    while at < len(words) and words[at] not in ("function", "coproc") and (
            words[at] in SH.KEYWORDS | BLOCK_OPENS or SH.ASSIGN.match(words[at])):
        head = words[at]
        at += 1
        depth += (head in BLOCK_OPENS) - (head in BLOCK_CLOSES)
        if head in ("for", "select", "[["):  # what follows is no command
            return depth - ("]]" in words[at:]), []
    words = words[at:]
    if words[:1] in (["function"], ["coproc"]):
        return depth + ("{" in words), words[:2]
    return depth - ("]]" in words), words


def waiting_cat(command: str) -> bool:
    """A `cat` at the top level of `command` with no file and nothing feeding its stdin, so the call
    hangs until it times out. Only the top level is judged: a group, substitution or `sh -c` body may
    get its input from around it. False wherever that cannot be told."""
    if UNSURE_LEX.search(command):
        return False
    heredocs: list[tuple[int, str]] = []
    # the added newline records a heredoc whose operator ends the command
    tokens, subs = SH._lex(command + "\n", heredocs)
    if any("<<" in text for text in subs):  # a `)` in such a body ends the substitution early
        return False
    depth, waiting = 0, False
    for words, separator, fed in piped_parts(tokens, {at for at, _ in heredocs}):
        change, words = past_blocks(words)
        depth += change
        head = words[0] if words else ""
        # `case` patterns unbalance the parentheses; `exec <` feeds what follows; `cat` may be a function
        if (head == "case" or head == "exec" and fed or head == "function" and words[1:] == ["cat"]
                or head == "cat" and separator == "("):
            return False
        if head in ("cat", "/bin/cat") and not depth and not fed:
            waiting = waiting or all(map(CAT_READS.fullmatch, words[1:]))
        depth += (separator == "(") - (separator == ")")
        if separator == "&":  # a background list reads /dev/null
            waiting = False
        elif waiting and separator in (";", "\n"):
            return True
    return waiting


def assigned_secret(texts: list[str], base: Path | None = None) -> str | None:
    """A secret file read through a variable set earlier in the same command: assigned (`f=.env; cat
    $f`, `export f=.env`, `g=$f`) or by a `for` loop over literal words (`for f in .env; do cat $f`).
    Only what is set before the use counts; a variable set elsewhere cannot be seen. An expanded word
    is judged as a glob, quoted or not."""
    for text in texts:
        values: dict[str, list[str]] = {}
        for simple in SH.parse(text, keywords=True):
            if not simple.argv and not simple.reads:
                for key, value in simple.env.items():
                    values[key] = [one for [one] in readings([value], values)]
            elif simple.prog in DECLARE:
                for key, value in (word.split("=", 1) for word in simple.argv[1:] if SH.ASSIGN.match(word)):
                    values[key] = [one for [one] in readings([value], values)]
            elif loop := loop_words(simple.argv, values, base):
                values[loop[0]] = loop[1] or [f"${loop[0]}"]
            else:
                count = len(simple.argv)
                for words in readings(simple.argv + simple.reads, values):
                    argv, reads = words[:count], words[count:]
                    if (argv, reads) != (simple.argv, simple.reads) and (
                            hit := expanded_secret(SH.Simple(argv, reads=reads), base)):
                        return hit
    return None


def expanded_secret(simple, base: Path | None) -> str | None:
    """A secret file read by a command whose variables have been filled in."""
    hit = reader_secret(simple, base=base) or revision_secret(SH.git_call(simple))
    if not hit and INTERPRETER.fullmatch(simple.prog):
        return interpreter_secret(simple.argv[1:], base)
    return hit


def loop_words(argv: list[str], values: dict[str, list[str]], base: Path | None) -> tuple[str, list[str]] | None:
    """The variable of a `for` loop and the literal words it takes; a glob, a substitution or a public
    file among them adds none."""
    if argv[:1] != ["for"] or argv[2:3] != ["in"]:
        return None
    words = [one for word in argv[3:] for [one] in readings([word], values)]
    literal = [one for word in words if word and "$" not in word for one in braces(word)
               if not GLOB_CHARS.search(one)]
    paths = {one: os.path.join(base or "", expand_home(one)) for one in literal}
    literal = [one for one in literal if not (os.path.isabs(paths[one]) and is_public(paths[one]))]
    return argv[1], literal[:MAX_BRACES]


def readings(words: list[str], values: dict[str, list[str]]) -> Iterator[list[str]]:
    """`words` with each variable replaced by one of its values, for every combination, at most
    MAX_BRACES."""
    names = [n for n in dict.fromkeys(m[1] or m[2] for w in words for m in VARIABLE.finditer(w)) if n in values]
    for chosen in itertools.islice(itertools.product(*(values[n] for n in names)), MAX_BRACES):
        yield [expanded(word, dict(zip(names, chosen, strict=True))) for word in words]


def expanded(word: str, values: dict[str, str]) -> str:
    return VARIABLE.sub(lambda m: values.get(m[1] or m[2], m[0]), word)


def quoted_globs(texts: list[str]) -> frozenset:
    """Words whose glob characters are all inside quotes, so the shell takes them as written
    (`cat ".e*"`). A word also written unquoted somewhere is not one; text that will not split
    gives none."""
    quoted, bare = set(), set()
    for text in texts:
        lexer = shlex.shlex(text, posix=False, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            tokens = list(lexer)
        except ValueError:
            return frozenset()
        for token in tokens:
            if GLOB_CHARS.search(token):
                (bare if unquoted_glob(token) else quoted).add(dequoted(token))
    return frozenset(quoted - bare)


def unquoted_glob(token: str) -> bool:
    quote, i = "", 0
    while i < len(token):
        char = token[i]
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "\\":
            i += 1
        elif GLOB_CHARS.match(char):
            return True
        i += 1
    return False


def revision_secret(call) -> str | None:
    """A secret file `git show` or `git cat-file` prints from a revision (`HEAD:.env`). A `.pem` or
    `.key` name there is not judged: what the revision holds is not looked at."""
    if call is None or call.sub not in ("show", "cat-file"):
        return None
    if call.sub == "cat-file" and {"-e", "-t", "-s"} & set(call.args):  # existence, type or size only
        return None
    return next((a for a in call.args if ":" in a and not a.startswith(("-", ":/"))
                 and not a.lower().endswith(PEM_ENDS) and is_secret(a.rsplit(":", 1)[1])), None)


def interpreter_secret(args: list[str], base: Path | None = None, quoted: bool = False) -> str | None:
    """A secret file named anywhere in an interpreter's arguments: a script argument, or a name
    inside inline code. A script that opens the file without naming it here cannot be seen. With the
    directory `base` known, a `.pem` or `.key` word that is no file there, has no `/` and stands in no
    quotes is code, not a file, and an output option's value that is no file there is not read."""
    previous = ""
    for arg in args:
        names = [(arg, quoted)] + [(next(g for g in m.groups() if g), quoted or m[3] is None)
                                   for m in CODE_NAME.finditer(arg)]
        output, previous = previous in OUTPUT_OPTIONS, arg
        for name, in_quotes in names:
            if not (PATH_LIKE.fullmatch(name) and is_secret(name, base)):
                continue
            if base is None or os.path.exists(os.path.join(base, expand_home(name))):
                return name
            if output and name == arg:
                continue
            if "/" in name or in_quotes or not name.lower().endswith(PEM_ENDS):
                return name
    return None


def body_secret(body: str, base: Path | None = None) -> str | None:
    """A secret file named in a heredoc body: also when an apostrophe in a comment pairs with one
    on another line, as in `# it's`."""
    return (interpreter_secret([body, *body.split("\n"), *re.split(r"['\"`]", body)], base)
            or interpreter_secret(string_literals(body), base, quoted=True))


def string_literals(code: str) -> list[str]:
    """The strings in source code; only a backtick or triple-quoted one runs over lines. An unterminated
    one opens none, and a later quote it holds may still open one. In linear time: a quote of the same
    kind before the end of an unterminated string is an escaped one, so it opens none either."""
    found, dead, at = [], dict.fromkeys(STRING_INSIDE, 0), 0
    while opening := STRING_OPEN.search(code, at):
        quote, at = opening[0], opening.end()
        if inside := STRING_INSIDE.get(quote):
            if at < dead[quote]:
                continue
            end = inside.match(code, at).end()
            if code[end:end + 1] != quote:
                dead[quote] = end
                continue
        elif (end := code.find(quote, at)) < 0:
            at = opening.start() + (2 if len(quote) == 3 else 1)  # `""` is an empty string
            continue
        found.append(code[at:end])
        at = end + len(quote)
    return found


def inside(path: Path, parent: Path | None) -> bool:
    return parent is not None and (path == parent or parent in path.parents)


def slice_subcommand(simple) -> str | None:
    """The word after `nonslop slice` (also `python3 cli/nonslop slice`), "" when there is none;
    None when this is not a `nonslop slice` call."""
    argv = simple.argv
    # an empty program is a substitution, as in `"$(command -v nonslop)" slice ...`
    return next((argv[i + 2] if i + 2 < len(argv) else "" for i, arg in enumerate(argv)
                 if (arg.rsplit("/", 1)[-1] == "nonslop" or i == 0 and not arg) and argv[i + 1:i + 2] == ["slice"]),
                None)


def dequoted(text: str) -> str:
    """`text` without quotes, backslashes and line continuations: `non""slop` and `n\\onslop` are nonslop."""
    return re.sub(r"\\\n|[\"'\\]", "", text)


def from_xargs(simple) -> bool:
    """Whether xargs runs this command, with words this hook cannot see."""
    return bool(simple.argv) and any(word.rsplit("/", 1)[-1] == "xargs" for word in simple.prefix)


def messages(argv: list[str], command: str) -> list[str]:
    """The quoted literal messages of `git commit -m` and `gh pr|issue create|edit --title|--body`, as
    quoted in `command`: text, not calls. None under `git -c`, which can define an alias that runs one."""
    if argv[:2] == ["git", "commit"] and not any(a == "-c" or a.startswith("--config") for a in argv):
        flag = re.compile(r"-[a-zA-Z]*m|--message")
    elif argv[:1] == ["gh"] and argv[1:2] in (["pr"], ["issue"]) and argv[2:3] in (["create"], ["edit"]):
        flag = re.compile(r"--title|-t|--body|-b")
    else:
        return []
    values = []
    for i, arg in enumerate(argv):
        name, eq, value = arg.partition("=")
        if eq and flag.fullmatch(name):
            values.append(value)
        elif flag.fullmatch(arg) and i + 1 < len(argv):
            values.append(argv[i + 1])
    return [v for v in values if not re.search(r"[$`\\]", v) and (f'"{v}"' in command or f"'{v}'" in command)]


def recorded_text(simple) -> tuple[list[str], list[str]] | None:
    """The words a commit, tag or pull request command would record (every argument, a `--name=` or `-x`
    prefix taken off, and the heredocs fed to its stdin) and the files it reads a message from;
    None for any other command."""
    call = SH.git_call(simple)
    if call and call.sub in ("commit", "commit-tree", "tag"):
        args, files = call.args, ("-F", "--file")
    elif simple.prog == "gh" and simple.argv[1:2] == ["pr"] and simple.argv[2:3] in (["create"], ["edit"]):
        args, files = simple.argv[3:], ("-F", "--body-file")
    else:
        return None
    texts, paths = list(simple.heredocs), []
    for i, arg in enumerate(args):
        name, value = (arg.partition("=")[::2]) if arg.startswith("--") else (arg[:2], arg[2:])
        texts.append(value if arg.startswith("-") else arg)
        if name in files and (path := value or (args[i + 1] if i + 1 < len(args) else "")) not in ("", "-"):
            paths.append(path)
    return texts, paths


def file_call(argv: list[str]) -> bool:
    """A call that only reads, stages or restores the files it names (`git add|diff|log|show|...`,
    `python3 -m py_compile`); not under `git -c`, which can define an alias that runs one, nor with
    `--output`, which writes what it reads where a later command could run it."""
    if argv[:1] == ["git"] and argv[1:2] and argv[1] in FILE_GIT:
        return (not any(a == "-c" or a.startswith(("--config", "--output")) for a in argv)
                and (argv[1] != "checkout" or "--" in argv))
    return argv[:1] in (["python"], ["python3"]) and argv[1:3] == ["-m", "py_compile"]


def idle_mentions(command: str, simples: list, text_only: bool, deadline: float) -> int:
    """How many `nonslop` words in the heredoc bodies of `command` nothing runs: all when its programs only
    pass text on, or when `cat` writes the body to a text file that nothing else in it uses; else
    those that are a path (NONSLOP_PATH). None beside a shell or xargs, in a body the shell itself expands,
    or with a line continuation, which could move where a body starts."""
    if "\\\n" in command or not text_only and runs_text(simples):
        return 0
    count = 0
    for body, quoted in SH.heredocs(command, deadline):
        if not quoted and re.search(r"\$\(|`", body):
            continue
        idle = text_only or stored_text(body, simples, deadline)
        count += len((NONSLOP if idle else NONSLOP_PATH).findall(dequoted(body)))
    return count


def runs_text(simples: list) -> bool:
    """Whether a shell, a sourced file or xargs is among the programs: it may run any text."""
    return any(s.prog in SH.SHELLS | {"source", ".", "eval"} or from_xargs(s) for s in simples)


def stored_text(body: str, simples: list, deadline: float) -> bool:
    """Whether `cat` writes the heredoc `body` to a text file that no other part of the command uses."""
    written = [(s, target) for s in simples if s.prog == "cat" and body in s.heredocs
               for target in slop.write_targets(s, SH)]
    return bool(written) and all(target.endswith((".md", ".txt")) and not SH.used_again(target, writer, simples, deadline)
                                 for writer, target in written)


def text_program(code: str) -> ast.Module | None:
    """The Python program `code` when it can only read, change and write text: every module, builtin and
    attribute it names is a known one, and it imports before it does anything, so it cannot start a
    program nor load one it wrote. None for any other, also one that will not parse."""
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None
    imports, called = [], False
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)) and not called:
            imports.append(node)
        called = called or any(isinstance(one, ast.Call) for one in ast.walk(node))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            known = node in imports and all(alias.name in TEXT_MODULES for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            known = (node in imports and node.module in TEXT_MODULES and not node.level
                     and all(alias.name in TEXT_ATTRIBUTES for alias in node.names))
        elif isinstance(node, ast.Attribute):
            known = node.attr in TEXT_ATTRIBUTES
        elif isinstance(node, ast.Name):
            known = node.id in TEXT_BUILTINS or not (node.id.startswith("__") or hasattr(builtins, node.id))
        else:
            known = not isinstance(node, ast.MatchClass)  # which reads attributes by name
        if not known:
            return None
    return tree


def literal_paths(tree: ast.Module) -> list[tuple[str, bool]] | None:
    """The files a text_program opens, removes or makes, each with whether it may change it. None when one
    of them is not made of strings written out in the program, or a function that takes a file is used
    as a value."""
    if any(isinstance(node, ast.ImportFrom) and node.module in ("os", "os.path") or isinstance(node, ast.Import) and any(
            alias.asname for alias in node.names) for node in ast.walk(tree)):
        return None
    values, stored = bindings(tree)
    if stored & {"os", "Path", "pathlib", "open"}:
        return None
    called = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    bases = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    found = []
    for node in ast.walk(tree):
        call, whole = called.get(id(node)), []
        if isinstance(node, ast.Name) and node.id in ("os", "pathlib", "Path", "open"):
            if call is None and (node.id not in ("os", "pathlib") or id(node) not in bases):
                return None
            if node.id != "open":
                continue
            options = {k.arg: k.value for k in call.keywords}
            mode = call.args[1] if len(call.args) > 1 else options.get("mode", ast.Constant("r"))
            if not call.args or set(options) - {"mode", "encoding", "newline", "errors"}:
                return None
            reads = isinstance(mode, ast.Constant) and mode.value in ("r", "rb", "rt")
            whole = [(call.args[0], not reads)]
        elif isinstance(node, ast.Attribute) and node.attr in FILE_ATTRIBUTES:
            if call is None or isinstance(node.value, ast.Attribute) and node.value.attr == "Path":
                return None
            if isinstance(node.value, ast.Name) and node.value.id == "os":
                whole = [(arg, True) for arg in call.args[:2 if node.attr == "replace" else 1]]
            elif node.attr == "replace" and len(call.args) == 1:
                whole = [(node.value, True), (call.args[0], True)]
            elif node.attr not in ("replace", "remove", "copy") or node.attr == "copy" and call.args:
                whole = [(node.value, not node.attr.startswith("read"))]
        for one, writes in whole:
            if (texts := text_values(one, values)) is None:
                return None
            found += [(text, writes) for text in texts]
    return found


def bindings(tree: ast.Module) -> tuple[dict[str, list[ast.expr | None]], set[str]]:
    """What each name in a program may hold: every expression any part of it assigns to the name, whatever
    the scope, with None for one that cannot be told. And the names it assigns."""
    values: dict[str, list[ast.expr | None]] = {}
    told = set()

    def bind(target: ast.expr, value: ast.expr | None) -> None:
        if isinstance(target, ast.Name):
            told.add(id(target))
            values.setdefault(target.id, []).append(value)
        elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)) and (
                len(target.elts) == len(value.elts)
                and not any(isinstance(one, ast.Starred) for one in target.elts + value.elts)):
            for one, part in zip(target.elts, value.elts, strict=True):
                bind(one, part)

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    direct = {id(call.func) for call in calls}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(target, node.value)
        elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.iter, (ast.Tuple, ast.List)):
            for one in node.iter.elts:
                bind(node.target, one)
        elif isinstance(node, ast.FunctionDef):
            spec, names = node.args, [arg.arg for arg in node.args.args]
            used = [call for call in calls if isinstance(call.func, ast.Name) and call.func.id == node.name]
            loose = any(isinstance(one, ast.Name) and one.id == node.name and id(one) not in direct for one in ast.walk(tree))
            plain = not (loose or spec.posonlyargs or spec.kwonlyargs or node.decorator_list or any(
                isinstance(arg, ast.Starred) for call in used for arg in call.args) or any(
                word.arg is None for call in used for word in call.keywords))
            for default, name in zip(reversed(spec.defaults), reversed(names), strict=False):
                values.setdefault(name, []).append(default)
            for call in used if plain else []:
                for name, given in [*zip(names, call.args, strict=False), *((w.arg, w.value) for w in call.keywords)]:
                    values.setdefault(name, []).append(given)
            for arg in ast.walk(spec):
                if isinstance(arg, ast.arg) and not (plain and arg.arg in names):
                    values.setdefault(arg.arg, []).append(None)
        elif isinstance(node, ast.Lambda):
            for arg in ast.walk(node.args):
                if isinstance(arg, ast.arg):
                    values.setdefault(arg.arg, []).append(None)
        for name in (getattr(node, "name", None), getattr(node, "asname", None), getattr(node, "rest", None)):
            if isinstance(name, str):  # a function, a class, an exception, an import, a pattern
                values.setdefault(name, []).append(None)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and id(node) not in told:
            values.setdefault(node.id, []).append(None)
    return values, set(values)


def text_values(node: ast.expr, values: dict[str, list[ast.expr | None]], depth: int = 0) -> set[str] | None:
    """Every string or path the expression may be, when it is put together from strings written out in the
    program; else None."""
    def product(parts: list[ast.expr], join: Callable[..., str]) -> set[str] | None:
        told = [text_values(part, values, depth + 1) for part in parts]
        if None in told or math.prod(map(len, told)) > MAX_BRACES:
            return None
        return {join(*chosen) for chosen in itertools.product(*told)}

    if depth > 12:
        return None
    if isinstance(node, ast.Constant):
        return {node.value} if isinstance(node.value, str) else None
    if isinstance(node, ast.Name) and values.get(node.id):
        found = [text_values(one, values, depth + 1) if one else None for one in values[node.id]]
        return None if None in found else set().union(*found)
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
        return product([node.left, node.right], os.path.join if isinstance(node.op, ast.Div) else str.__add__)
    if isinstance(node, ast.JoinedStr):
        return product([part.value if isinstance(part, ast.FormattedValue) else part for part in node.values],
                       lambda *parts: "".join(parts)) if not any(
            isinstance(part, ast.FormattedValue) and (part.format_spec or part.conversion != -1) for part in node.values) else None
    if isinstance(node, ast.Call) and node.args and not node.keywords and ast.unparse(node.func) in (
            "Path", "pathlib.Path", "os.path.join"):
        return product(node.args, os.path.join)
    return None


def settled_variables(command: str, simples: list) -> dict[str, str]:
    """The variables `command` sets once, to a word written out, in a statement of their own that always
    runs before the first use: `S=/tmp/x; rm -f $S/a.log`. Any other sight of the name, or a program that
    can set a variable it does not spell, leaves it out."""
    if any(s.prog in ("eval", "source", ".", "alias", "command", "builtin") or s.prog in SETS_NAMED and any(
            word.startswith("$") for word in s.argv[1:]) for s in simples):
        return {}
    tokens, _ = SH._lex(command)
    found: dict[str, str] = {}
    depth, before = 0, ""
    for segment, after in segments(tokens):
        first = segment[0][1] if segment else ""
        if first.rsplit("/", 1)[-1] in SETTERS or first in SH.KEYWORDS | SH.HEADS or after == ")" and not depth:
            break  # what follows may run twice, or not at all
        for kind, word in segment if not depth and before in ("", ";", "\n") and after in (";", "\n", "&&") else []:
            name, _, value = word.partition("=")
            if kind != "w" or not SH.ASSIGN.match(word):
                break
            spelled = re.compile(rf"(?<!\$)(?<!\$\{{)\b{name}\b|\$\{{{name}\b(?!\}})")
            uses = [use.start() for use in re.finditer(rf"\$\{{?{name}\b", command)]
            if (len(segment) == 1 and OWN_VARIABLE.fullmatch(name) and SETTLED_VALUE.fullmatch(value)
                    and len(spelled.findall(command)) == 1 and uses and command.index(word.partition("=")[0] + "=") < uses[0]
                    and re.search(rf"(?<![^\s;]){name}=([\"']?){re.escape(value)}\1(?=[ \t]*(?:[;\n]|&&))", command)):
                found[name] = value
        depth += (after == "(") - (after == ")")
        before = after
    return found


def quoted_code(simple, command: str) -> str | None:
    """The code of a `python3 -c '<code>'` that the shell passes on as written."""
    code = simple.argv[2] if simple.argv[1:2] == ["-c"] and len(simple.argv) > 2 else None
    return code if code and (f"'{code}'" in command or f'"{code}"' in command and not re.search(r"[$`\\]", code)) else None


def inert_call(simple, command: str) -> bool:
    """Whether a simple command, not Python, starts no other program and runs nothing it is given."""
    words, prog = simple.argv, simple.prog
    if not prog:
        return not any(words)  # an assignment, or a keyword alone
    if words[0] != prog:
        return is_cli_call(words, command)
    if prog == "for":
        return bool(OWN_VARIABLE.fullmatch("".join(words[1:2])))
    if prog in INERT or prog in SEARCHERS or reads_only(words) or is_cli_call(words, command):
        return True
    if prog == "sort":
        return not any(w.startswith("--c") for w in words)
    if prog == "sed":
        script = 2 if words[1:2] and words[1] in ("-n", "-i", "-E") else 1
        return (script < len(words) and not any(w.startswith("-") for w in words[script:])
                and all(map(SED_EDIT.fullmatch, re.split(r"(?<=[pd]);|\n", words[script]))))
    if prog == "awk":
        args = words[3:] if words[1:2] == ["-F"] else words[2:] if words[1:2] and words[1].startswith("-F") else words[1:]
        return bool(args) and not args[0].startswith("-") and not AWK_RUNS.search(args[0])
    if prog == "export":
        return all(OWN_VARIABLE.fullmatch(w.partition("=")[0]) for w in words[1:])
    if prog == "gh":
        return tuple(words[1:3]) in INERT_GH
    args = words[3:] if words[1:2] == ["-C"] else words[1:]
    if prog != "git" or args[:1] == [] or args[0] not in INERT_GIT:
        return False
    options = [w for w in args[1:] if w.startswith("-") and not (args[0] == "push" and w == "-u")]
    texts = messages(words, command)
    return all(map(INERT_GIT_OPTION.fullmatch, options)) and not any(
        re.search(r"[$`{*?\[]|::", w) for w in args if w not in texts)


def is_cli_call(words: list[str], command: str) -> bool:
    """`nonslop <subcommand> ...`, also as `python3 <path>/cli/nonslop ...`, with the subcommand written out
    and nonslop in no other word. What follows may be an expansion."""
    call = words[1:] if words[:1] in (["python"], ["python3"]) else words
    calls = len(re.findall(NONSLOP.pattern + r"[\"']?(?=[ \t<>])", command))
    return (len(call) > 1 and bool(NONSLOP_PROG.fullmatch(call[0])) and re.fullmatch(r"[a-z][a-z-]*", call[1]) is not None
            and call[1] != "heavy" and not any(NONSLOP.search(dequoted(w)) for w in call[1:])
            and calls == len(LITERAL_CALL.findall(command)))


def without_bodies(command: str) -> str:
    """`command` without the text of its quoted heredocs."""
    for body, quoted in SH.heredocs(command, float("inf")):
        command = command.replace(body, "") if quoted else command
    return command


def runs_only_known(command: str, simples: list) -> bool:
    """Whether every program in `command` is one that starts no other: a reader, a file command, a plain
    nonslop call, or a Python program written out in it that only edits text (text_program). Then nothing
    in it runs what it names, puts together or writes."""
    docs = {body for body, quoted in SH.heredocs(command, float("inf")) if quoted}
    shell = without_bodies(command)
    if re.search(r"\\\n|\$'|\$\([^()]*\$\([^()]*(\$\(|`)", shell):  # the parser may read these otherwise than the shell
        return False
    written: dict[str, str] = {}  # files `cat` wrote from a heredoc and nothing has touched since
    laid: list[str] = []  # where the parts before this one wrote, or the program that did
    wrote = False  # a Python program may have written a module that a later one would load
    for simple in simples:
        words = simple.argv
        if any(map(RUN_LATER.search, laid)):
            return False
        if not (all(map(OWN_VARIABLE.fullmatch, simple.env))
                and all(w in SH.KEYWORDS or INERT_PREFIX.fullmatch(w) for w in simple.prefix)):
            return False
        targets = slop.write_targets(simple, SH)
        if any(Path(target).name.split(".")[0] in sys.stdlib_module_names for target in targets if target.endswith(".py")):
            return False
        laid += targets
        if words[:1] not in (["python"], ["python3"]) or is_cli_call(words, command):
            if not inert_call(simple, command):
                return False
            moved = simple.prog in ("cd", "pushd", "popd")
            written = {path: body for path, body in written.items() if path not in targets and not (
                moved and not path.startswith(("/", "$"))
                or "$" in path and (simple.env or simple.prog in ("for", "export")))}
            if words == ["cat"] and len(simple.heredocs) == 1 and simple.heredocs[0] in docs and ">>" not in shell:
                written.update(dict.fromkeys(targets, simple.heredocs[0]))
            continue
        if wrote:
            return False
        if words[1:3] in (["-m", "py_compile"], ["-m", "compileall"], ["-m", "json.tool"]):
            continue
        fed = simple.heredocs[0] if len(simple.heredocs) == 1 and simple.heredocs[0] in docs else None
        code = (fed if words[1:2] in ([], ["-"]) else quoted_code(simple, command) if words[1] == "-c"
                else written.get(words[1]))
        if code is None or not text_program(code):
            return False
        wrote, written = True, {}
        laid.append(code)
    return True


def names_only(words: list[str]) -> bool:
    """A call that takes `nonslop` as the name of a directory or a file it reads: every word that holds it is
    a path, and the call prints nothing of its own making and writes no file under another name but a copy
    of that directory."""
    named = [word for word in words[1:] if NONSLOP.search(word)]
    if file_call(words):
        return all("/" in word for word in named)
    if words[:2] == ["git", "clone"]:
        options = [word for word in words[2:] if word.startswith("-")]
        return set(options) <= {"-q", "--quiet", "--shared", "--no-local", "--local"} and all(
            map(NONSLOP_DIRECTORY.fullmatch, named))
    return words[0] in ("cp", "mkdir") and all(map(NONSLOP_DIRECTORY.fullmatch, named)) or reads_only(words)


def plain_mentions(argv: list[str], command: str, lone: bool, shown: bool = False) -> int:
    """The `nonslop` words in one top-level command that may stand: all of them in a plain call
    (`nonslop ...`, `cli/nonslop ...`, `python3 <path>/cli/nonslop ...` with literal words) or a search;
    and, when the command is this one call alone and sets nothing (`lone`), those in a message (see
    messages) or in path arguments of a file_call. When what it prints only goes to the terminal (`shown`)
    and the command holds no `slice`, also those in names_only and in a call with an expansion after the
    subcommand (is_cli_call)."""
    words = [dequoted(word) for word in argv]
    prog = words[1:2] if words[:1] in (["python"], ["python3"]) else words[:1]
    plain = bool(prog) and bool(NONSLOP_PROG.fullmatch(prog[0])) and not any(NOT_LITERAL.search(w) for w in words)
    named = sum(len(NONSLOP.findall(word)) for word in words)
    if plain or (words and (words[0].rsplit("/", 1)[-1] in SEARCHERS or slop.prints_lines(SH.Simple(words)))):
        return named
    if shown and is_cli_call(words, command):
        return named
    if any(re.search(r"[$`]", word) for word in argv):
        return 0
    if shown and words and names_only(words):
        return named
    if (lone and not SH.HEREDOC.search(command)
            and sum(len(NONSLOP.findall(dequoted(value))) for value in messages(argv, command)) == named):
        return named
    if lone and file_call(words) and sum(len(NONSLOP.findall(w)) for w in words[1:] if "/" in w) == named:
        return named
    if lone and (repo_names(words) == named
                 or words[0] in ("echo", "printf") and not any(w.startswith("-v") for w in words)):
        return named
    return 0


def repo_names(words: list[str]) -> int:
    """The `nonslop` words in a gh or git call (REPO_CALLS) that name a repository (GH_REPO, GIT_URL).
    For gh, also as an option's value (`-R o/nonslop`, `--repo=o/nonslop`). For git, only as an
    argument after the subcommand, `--` or another argument: git takes clustered (`-vu <prog>`) and
    abbreviated (`--upl <prog>`) options whose value it runs, so no word after an option counts."""
    if len(words) < 3 or words[1] not in REPO_CALLS.get(words[0], ()):
        return 0
    gh, count = words[0] == "gh", 0
    for prev, word in itertools.pairwise(words[1:]):
        name, eq, value = word.partition("=")
        if gh and word.startswith("-") and not (eq and name.startswith("--")):
            continue
        if not gh and (word.startswith("-") or prev.startswith("-") and prev != "--"):
            continue
        if (GH_REPO if gh else GIT_URL).fullmatch(value if word.startswith("-") else word):
            count += len(NONSLOP.findall(word))
    return count


def takes_path(before: list[str]) -> bool:
    """Whether a word after `before` in a simple command is data: an argument of a program that only reads,
    or of a script given to an interpreter."""
    prog = before[0] if before else ""
    return (prog in READ_PROGRAMS - {"echo"} or prog in ("test", "[")
            or bool(INTERPRETER.fullmatch(prog)) and prog not in SH.SHELLS and len(before) > 1
            and not before[1].startswith("-"))


def without_directories(command: str) -> str:
    """`command` with its literal words that are a directory path ending in `nonslop` replaced one by
    one at their own place, only as the argument of `cd`, `pushd`, `git -C` or a program that takes it as
    data (takes_path) and not when it is an existing non-directory. Any other word stays: a directory can
    be swapped for a script before it runs. `nonslop`, `cli/nonslop` and `bin/nonslop` always count."""
    tokens, _ = SH._lex(command)
    spans, pos, prev, own = [], 0, [], []
    for kind, raw in tokens:
        if kind == "o":
            own = [] if raw in SH.SEPARATORS else [""]  # past a redirection the program is not told
        at = command.find(raw, pos)
        if at < 0:
            continue
        pos = at + len(raw)
        word = dequoted(raw)
        if kind == "w":
            before = [w for k, w in prev[-2:] if k == "w"]
            named = (os.path.isabs(word) and NONSLOP.search(word) and not NONSLOP_PROG.fullmatch(word)
                     and not NOT_LITERAL.search(word) and not re.search(r"[$`]", raw))
            cd_arg = before[-1:] in (["cd"], ["pushd"]) and prev[-1][0] == "w" or before == ["git", "-C"]
            # a relative path is read from this process's directory, not the call's, so only absolute ones are neutralised
            if named and (cd_arg or takes_path(own)) and (os.path.isdir(word) or not os.path.exists(word)):
                spans.append((at, pos))
            own.append(word)
        prev.append((kind, raw))
    for at, end in reversed(spans):
        command = command[:at] + "DIR" + command[end:]
    return command


def named_word(texts: list[str]) -> str | None:
    """The first word in `texts` that names nonslop, for the deny text."""
    return next((hit.group() for text in texts if (hit := NONSLOP_WORD.search(dequoted(text)))), None)


def hidden_nonslop(command: str, idle: int) -> str | None:
    """The word where `command` names nonslop anywhere but in plain_mentions: in a substitution, a
    script, a wrapper's or another program's words, a redirection, a comment; None if it does not.
    `idle` of its mentions are in heredoc bodies as text that nothing runs (see idle_mentions)."""
    command = without_directories(command)
    named = len(NONSLOP.findall(dequoted(command))) - idle
    if named <= 0:
        return None
    tokens, subs = SH._lex(command)
    unsliced = "slice" not in dequoted(command)
    if subs and not unsliced or named_word(subs):
        return named_word(subs) or "nonslop"
    groups, argv, target = [], [], False
    for kind, word in [*tokens, ("o", "\n")]:
        if kind == "o":
            if word in SH.SEPARATORS:
                groups.append(argv)
                argv = []
            target = word not in SH.SEPARATORS  # a redirection: the next word is its target
        elif target:
            target = False
        else:
            argv.append(word)
    groups = [argv for argv in groups if argv]
    ops = {word for kind, word in tokens if kind == "o"}
    # text named in a message or a file argument must not reach a program that may run it, so those hold
    # only for one call alone: no other call, pipe, redirection or background job that could read it again
    # or that sets what git runs (git config, push --receive-pack, a variable), and no setter in its own
    # words outside the message
    lone = False
    if len(groups) == 1 and ops <= {"\n"}:
        values = messages(groups[0], command)
        own = [dequoted(w) for w in groups[0] if w not in values]
        lone = not (any(w in SETTERS or "GIT_" in w or GIT_RUNS.fullmatch(w) for w in own)
                    or SH.ASSIGN.match(groups[0][0]))
    shown = [unsliced and not writes and not piped for words, writes, piped in command_groups(tokens) if words]
    plain = [plain_mentions(argv, command, lone, one) for argv, one in zip(groups, shown, strict=True)]
    if named <= sum(plain):
        return None
    # the first group with a mention not counted; else it is in a redirection target or a comment
    word = next((named_word(argv) for argv, count in zip(groups, plain, strict=True)
                 if count < sum(len(NONSLOP.findall(dequoted(w))) for w in argv)), None)
    return word or named_word([command]) or "nonslop"


def command_groups(tokens: list[tuple[str, str]]) -> list[tuple[list[str], bool, bool]]:
    """(words, whether it writes a file by redirection, whether it pipes on) of each simple command."""
    groups, words, writes, redirect = [], [], False, ""
    for kind, text in [*tokens, ("o", "\n")]:
        if kind == "o" and text in SH.SEPARATORS:
            if words or writes:
                groups.append((words, writes, text == "|"))
            words, writes, redirect = [], False, ""
        elif kind == "o":
            redirect = text
        elif redirect:
            fd = redirect == ">&" and (text.isdigit() or text == "-")
            writes = writes or ">" in redirect and not fd and text != "/dev/null"
            redirect = ""
        else:
            words.append(text)
    return groups


def segments(tokens: list[tuple[str, str]]) -> Iterator[tuple[list[tuple[str, str]], str]]:
    """(tokens of a part, the separator that ends it) for each part of a command, without blank lines."""
    segment = []
    for kind, text in [*tokens, ("o", "\n")]:
        if kind == "w" or text not in SH.SEPARATORS:
            segment.append((kind, text))
        elif segment or text != "\n":
            yield segment, text
            segment = []


def without_keywords(segment: list[tuple[str, str]]) -> tuple[list[tuple[str, str]], bool]:
    """A part without its leading shell keywords, and whether one of them starts or continues a compound
    command, whose parts may not run."""
    compound = False
    while segment and segment[0][1] in SH.KEYWORDS | SH.HEADS:
        compound = compound or segment[0][1] not in ("!", "time")
        segment = [] if segment[0][1] in SH.HEADS else segment[1:]
    return segment, compound


def plain_clone(args: list[str]) -> bool:
    """The arguments of a `git clone <url> [<dir>]` with no option but -q, --depth and --branch."""
    positional, i = [], 0
    while i < len(args):
        if args[i] in ("--depth", "--branch", "-b"):
            i += 1
        elif not args[i].startswith("-"):
            positional.append(args[i])
        elif not CLONE_OPTION.fullmatch(args[i]):
            return False
        i += 1
    return len(positional) in (1, 2) and bool(CLONE_URL.fullmatch(positional[0]))


def reads_only(words: list[str]) -> bool:
    """A simple command that runs none of its words and writes no file."""
    prog, args = words[0], words[1:]
    if prog in READ_PROGRAMS:
        return True
    if any(re.search(r"[$`{]", a) for a in args):
        return False
    if prog in READ_UNLESS:
        return not any(READ_UNLESS[prog].fullmatch(a) for a in args)
    if prog != "git":
        return False
    while args[:1] in (["-C"], ["--no-pager"]):
        args = args[2 if args[0] == "-C" else 1:]
    if args[:1] == ["clone"]:
        return plain_clone(args[1:])
    return args in GIT_LISTS or bool(args) and args[0] in READ_GIT and not any(map(GIT_HANDS_OVER.fullmatch, args[1:]))


def data_part(words: list[str], writes: bool, piped: bool) -> bool:
    """One part of a data_only command. A `for` runs over literal words, and its variable is no name the
    shell itself uses."""
    if writes:
        return False
    if words[:1] == ["for"]:
        return bool(re.fullmatch(r"(?!path$)[a-z_]+", "".join(words[1:2]))) and not any(map(NOT_LITERAL.search, words[2:]))
    while words[:1] in (["do"], ["done"]):
        words = words[1:]
    return not words or reads_only(words) and not (piped and words[0] in ("echo", "printf"))


def data_only(command: str) -> bool:
    """True when `command` is a plain list or pipeline whose every part only reads, clones a URL or prints
    to the terminal, so no `nonslop` in it can run, now or from a file it wrote. A redirection to a file,
    a substitution, a heredoc, any other construct, or a mention outside a command's words is False."""
    tokens, subs = SH._lex(command)
    if subs or ODD_WORDS.search(command) or any(kind == "o" and word not in PLAIN_OPERATORS for kind, word in tokens):
        return False
    groups = command_groups(tokens)
    named = sum(len(NONSLOP.findall(dequoted(w))) for words, _, _ in groups for w in words)
    return named >= len(NONSLOP.findall(dequoted(command))) and all(data_part(*group) for group in groups)


def pull_base(args: list[str]) -> str:
    """What `git pull --rebase` rebases onto: the tracking ref of the remote branch it names, else the
    branch's upstream; a name that resolves to nothing when it names several."""
    _, _, positional = SH.options(args, "sXoj", PULL_VALUED)
    if len(positional) < 2:
        return "@{upstream}"
    remote, *refs = positional
    name = " ".join(refs).removeprefix("refs/heads/")
    return name if remote == "." else f"refs/remotes/{remote}/{name}"


def filter_range(args: list[str]) -> tuple[str, str, str | None] | None:
    """history_range of a filter-branch: all of the branch, or what is above `<commit>..HEAD`."""
    revs = [a for a in SH.options(args, "d", FILTER_VALUED)[2] if a not in ("HEAD", "--all")]
    if not revs:
        return "all", "", None
    above = re.fullmatch(r"(.+)\.\.(HEAD)?", revs[0]) if len(revs) == 1 else None
    return ("range", above[1], None) if above else None


def history_range(call, shorts: set[str], longs: list[str]) -> tuple[str, str, str | None] | None:
    """(how it rewrites, the commit it keeps, the branch it names) of a git call that rewrites history,
    else None. "reset" moves the branch to the commit, "range" rewrites what is above it, "all"
    rewrites everything."""
    sub, args = call.sub, call.args
    if "h" in shorts or {"--help", "--dry-run", "--abort", "--continue", "--skip", "--quit"} & set(longs):
        return None
    if sub == "filter-branch":
        return filter_range(args)
    if sub == "reset":
        letters, names, positional = SH.options(args)
        paths = "--" in args[:-1] or "p" in letters or {"--patch", "--pathspec-from-file"} & set(names)
        return None if paths or len(positional) != 1 or positional[0] in ("HEAD", "@") else ("reset", positional[0], None)
    if sub == "pull" and ("r" in shorts or "--rebase" in longs) and not any(map(PULL_MERGES.fullmatch, args)):
        return "range", pull_base(args), None
    if sub != "rebase":
        return None
    _, names, positional = SH.options(args, "sXxC", REBASE_VALUED)
    if SH.has_long(names, "--root", 4):
        return "all", "", positional[0] if positional else None
    return "range", positional[0] if positional else "@{upstream}", positional[1] if len(positional) > 1 else None


def short_values(argv: list[str], letter: str, takes: str, old_style: bool = False) -> list[str]:
    """The values given to short option `letter`, also at the end of a group (`cp -rt <dir>`, where
    the rest of the word or the next word is its value) and in tar's old style (`tar xC <dir>`, where
    each value-taking letter takes the next word in turn). `takes`: the letters that take a value."""
    out = []
    if old_style and len(argv) > 1 and not argv[1].startswith("-"):
        values = iter(argv[2:])
        out += [value for ch in argv[1] if ch in takes and (value := next(values, None)) and ch == letter]
    for i, arg in enumerate(argv[1:], start=1):
        if not re.fullmatch(r"-[^-].*", arg):
            continue
        for j, ch in enumerate(arg[1:], start=2):
            if ch in takes:
                value = arg[j:] or (argv[i + 1] if i + 1 < len(argv) else "")
                if ch == letter and value:
                    out.append(value)
                break
    return out


def target_dirs(simple) -> list[str]:
    """Directories written into that the write targets do not show: `cp -t <dir>`, `tar -x -C <dir>`."""
    argv = simple.argv
    if simple.prog in ("cp", "mv", "ln", "install"):
        long, out = "--target-directory", short_values(argv, "t", "gmoSt")
    elif simple.prog == "tar" and any(re.fullmatch(r"-?[A-Za-z]*x[A-Za-z]*|--extract|--get", a) for a in argv[1:]):
        long, out = "--directory", short_values(argv, "C", "bCfFgHIKLNTVX", old_style=True)
    else:
        return []
    for i, arg in enumerate(argv[1:], start=1):
        if arg == long and i + 1 < len(argv):
            out.append(argv[i + 1])
        elif arg.startswith(long + "="):
            out.append(arg.partition("=")[2])
    return out


HOME_VARIABLE = re.compile(r"\$(?:HOME\b|\{HOME\})")


def expand_home(raw: str) -> str:
    """`raw` with a leading `~` and every $HOME expanded, as the shell does before the write happens."""
    home = os.path.expanduser("~")  # the same lookup the shell does: the user's home directory
    return os.path.expanduser(HOME_VARIABLE.sub(lambda _: home, raw))


REMOVERS = ("rm", "rmdir", "unlink", "mv")
# programs a find -exec may run without removing what it is given; any other (sh -c, env, git) may
FIND_READERS = {"grep", "egrep", "fgrep", "rg", "ls", "cat", "head", "tail", "wc", "file", "stat", "du",
                "md5sum", "sha1sum", "sha256sum", "basename", "dirname", "realpath", "readlink", "echo", "printf"}


def rsync_deleted(simple) -> list[str] | str:
    """The destination an `rsync --delete*` deletes in (as a directory), none without one or without
    `--delete`; or why the call follows symlinks whatever its destination (`-L`, `-K`)."""
    shorts, longs, positional = SH.options(simple.argv[1:], "efBTM@")
    if not any(n == "--del" or n.startswith("--delete") for n in longs):
        return []
    if "L" in shorts or any(n in ("--copy-links", "--copy-unsafe-links") for n in longs):
        return "`rsync` with `-L`/`--copy-links` and `--delete` copies through symlinks and deletes"
    if "K" in shorts or "--keep-dirlinks" in longs:
        return "`rsync` with `-K`/`--keep-dirlinks` and `--delete` deletes inside symlinked directories"
    return [SH.marked(positional[-1].rstrip("/") + "/", positional[-1])] if len(positional) > 1 else []


def removed_paths(simple) -> list[str]:
    """Paths `rm`, `rmdir`, `unlink`, `mv` (its sources) or `find` with a deleting action (`-delete`, or
    an `-exec`/`-execdir`/`-ok`/`-okdir` of anything but a reader in FIND_READERS) takes away, in whatever
    flag spelling. A flag's value (`mv -t dir`, `mv -tdir`) is left out."""
    argv = simple.argv
    if simple.prog in REMOVERS:
        words, target, i = [], None, 1
        while i < len(argv):
            arg = argv[i]
            if arg == "--":
                words += argv[i + 1:]
                break
            if simple.prog == "mv" and (arg == "--target-directory" or re.fullmatch(r"-[A-Za-z]*t", arg)):
                target, i = argv[i + 1] if i + 1 < len(argv) else "", i + 2
                continue
            if simple.prog == "mv" and (arg.startswith("--target-directory=") or re.fullmatch(r"-[A-Za-z]*t.+", arg)):
                target = arg.partition("=")[2] if arg.startswith("--") else arg
            elif not arg.startswith("-") or arg == "-":
                words.append(arg)
            i += 1
        return words[:-1] if simple.prog == "mv" and target is None else words
    deletes = any(arg == "-delete" or (arg in ("-exec", "-execdir", "-ok", "-okdir")
                                        and i + 1 < len(argv) and argv[i + 1].rsplit("/", 1)[-1] not in FIND_READERS)
                  for i, arg in enumerate(argv))
    if simple.prog == "find" and deletes:
        starts, i = [], 1
        while i < len(argv) and (argv[i] in ("-H", "-L", "-P", "-D") or re.fullmatch(r"-O\d*", argv[i])):
            i += 2 if argv[i] == "-D" else 1
        for arg in argv[i:]:
            if arg.startswith(("-", "(", "!")):
                break
            starts.append(arg)
        return starts or ["."]
    return []


def worktrees_under(raw: str, cwd: Path) -> list[Path]:
    """The worktree tops at or below the path `raw` (a glob is expanded): git's list of this repository's
    worktrees, and `raw` itself when it is the top of any repository's linked worktree."""
    path = cwd / expand_home(raw)
    targets = [Path(p) for p in glob.glob(str(path))] if glob.has_magic(str(path)) else [path]
    targets = [Path(os.path.realpath(t)) for t in targets if t.is_dir()]
    if not targets:
        return []
    found = [t for t in targets if (t / ".git").is_file()]
    code, listing = git_out(["worktree", "list", "--porcelain"], cwd)
    if code == 0:
        for line in listing.splitlines():
            if line.startswith("worktree "):
                tree = Path(os.path.realpath(line.removeprefix("worktree ")))
                if any(tree == t or t in tree.parents for t in targets) and tree not in found:
                    found.append(tree)
    return found


def unchecked_reason(hook_input: dict, start: Path, error: ConfigError | None, edit_tools: set[str]) -> str | None:
    """Why a call is refused when the guard has no config to check it with: .nonslop.toml does not parse,
    or a subagent's linked worktree lost the file that its main checkout or origin still has. A guard that
    cannot read its config must not answer "allowed"."""
    if error is None:
        if not hook_input.get("agent_id") or not (where := wired_elsewhere(start)):
            return None
        return (f".nonslop.toml is missing from this worktree, but {where} has one, so this project is wired "
                "and the guard cannot check this call. Do not delete or move .nonslop.toml; report BLOCKED to "
                "the coordinator.")
    tool_input = hook_input.get("tool_input") or {}
    target = next((tool_input[key] for key in ("file_path", "path") if isinstance(tool_input, dict)
                   and isinstance(tool_input.get(key), str)), "")
    config = find_config(start)
    if (not hook_input.get("agent_id") and config is not None and target
            and hook_input.get("tool_name") in edit_tools | {"Read", "Grep"}
            and Path(os.path.realpath(start / target)) == config.resolve()
            and main_root(start) == config.parent.resolve()):
        return None  # the coordinator repairing the file in the main checkout
    if hook_input.get("agent_id"):
        return f"{error}. The guard cannot check calls until it parses; report BLOCKED to the coordinator."
    return (f"{error}. The guard cannot check calls until it parses. Fix .nonslop.toml in the main checkout "
            "(Read and Edit of that file are let through), or ask the owner to.")


def records_slice(simple) -> bool:
    """`nonslop slice ...`: records a verify or review."""
    return slice_subcommand(simple) is not None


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


def forced_branch(args: list[str], letter: str) -> str | None:
    """The branch `git checkout -B <name>` or `git switch -C <name>` resets, in any spelling."""
    for i, arg in enumerate(args):
        if arg == "--":
            break
        name, _, value = arg.partition("=")
        long = letter == "C" and name.startswith("--force-c") and "--force-create".startswith(name)
        short = re.fullmatch(rf"-[^-bBcC]*{letter}(.*)", arg)
        if short or long:
            attached = short[1] if short else value
            return attached or (args[i + 1] if i + 1 < len(args) else None)
    return None


def overwritten_branches(sub: str, args: list[str]) -> list[str]:
    """The local branches a git call deletes, moves or overwrites by force."""
    if sub in ("checkout", "switch"):
        name = forced_branch(args, "B" if sub == "checkout" else "C")
        return [name] if name else []
    if sub == "update-ref":
        ref = SH.options(args, "m")[2][:1]
        return [ref[0].removeprefix("refs/heads/")] if ref and ref[0].startswith("refs/heads/") else []
    if sub != "branch":
        return []
    shorts, longs, positional = SH.options(args, "u", ("--set-upstream-to", "--sort", "--format", "--points-at"))
    if "r" in shorts or "--remotes" in longs:
        return []
    force = "f" in shorts or "--force" in longs
    if "D" in shorts or force and ("d" in shorts or SH.has_long(longs, "--delete", 5)):
        return positional
    if {"M", "C"} & shorts or force and ({"m", "c"} & shorts or {"--move", "--copy"} & set(longs)):
        return positional[-1:]  # the name renamed or copied onto
    return positional[:1] if force else []


def remote_urls(repo: Path) -> list[str]:
    """Every fetch and push URL of the repository's remotes."""
    code, out = git_out(["remote", "-v"], repo)
    return [line.split()[1] for line in out.splitlines() if len(line.split()) >= 2] if code == 0 else []


def remote_key(url: str, base: Path) -> str:
    """A remote URL in one spelling: `host/path` for a network URL, the resolved path for a local one."""
    url = url.strip()
    if url.startswith("file://"):
        url = url.removeprefix("file://")
    elif URL_SCHEME.match(url):
        authority, _, path = URL_SCHEME.sub("", url, count=1).partition("/")
        url = f"{authority.rpartition('@')[2].partition(':')[0]}/{path}"  # without user and port
        return url.lower().rstrip("/").removesuffix(".git")
    elif (scp := SCP_URL.fullmatch(url)) and not url.startswith((".", "/")):
        return f"{scp[1]}/{scp[2]}".lower().rstrip("/").removesuffix(".git")
    return str(Path(os.path.normpath(base / os.path.expanduser(url))).resolve())


PLUGIN_WALK_MAX = 5000  # files; the plugin holds a few hundred
# the installed plugin's directories whose files run as hooks or instruct agents (not tests/, docs/)
PLUGIN_GATE_DIRS = {".claude-plugin", "agents", "cli", "hooks", "rules", "scripts", "skills", "templates", "tools"}


@functools.lru_cache(maxsize=1)
def plugin_suffixes(root: str) -> frozenset[tuple[str, ...]] | None:
    """Every trailing part, of at least a directory and a file, of every file path under the installed
    plugin's gate directories (`scripts/guard.py`, `slopstop/slop.py`); a bare name (`README.md`) is too
    common to count. None when the plugin holds more than PLUGIN_WALK_MAX files, so the caller refuses
    rather than guess."""
    out, count = set(), 0
    for top, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            count += 1
            if count > PLUGIN_WALK_MAX:
                return None
            parts = Path(os.path.relpath(os.path.join(top, name), root)).parts
            if parts[0] in PLUGIN_GATE_DIRS:
                out.update(parts[i:] for i in range(len(parts) - 1))
    return frozenset(out)


def expansion_end(word: str) -> int:
    """Where the last `$NAME`, `${...}` or `$(...)` in `word` ends: a `/` inside the braces or parens
    (`${D:-/x/y}`) is part of the expansion, not a literal path after it. An unclosed one runs to the end."""
    end = i = 0
    while i < len(word):
        if word[i] != "$":
            i += 1
            continue
        if word[i + 1:i + 2] in ("{", "("):
            closing, depth, j = "}" if word[i + 1] == "{" else ")", 0, i + 1
            while j < len(word):
                depth += word[j] == word[i + 1]
                depth -= word[j] == closing
                j += 1
                if depth == 0:
                    break
        else:
            j = i + 1 + len(re.match(r"\w+|.?", word[i + 1:])[0])
        end = i = j
    return end


def change_dir(own, place: Place) -> Place | None:
    """Where a cd/pushd to one directory leads from `place`; None when its target cannot be told. A target
    with a variable other than $HOME leads to `place` marked unknown: it may be anywhere."""
    operands = [a for a in own.argv[1:] if a == "-" or not a.startswith("-")]
    if operands == [""]:
        return Place(place.cwd, place.switched, True)  # a command substitution (`cd "$(...)"`) is parsed empty
    if len(operands) != 1 or operands[0] == "-" or re.search(r"^\+|[*?\[]", operands[0]):
        return None
    target = expand_home(operands[0])
    if "$" in target:
        tail = target[expansion_end(target):].partition("/")[2]  # `${D}x/scripts`: `x` is part of the unknown
        return Place(place.cwd, place.switched, True, os.path.normpath(tail or "."))
    if target.startswith("~"):
        return None  # `~-`, `~+`, `~user`: the shell's directory stack or a home we cannot name
    unknown = place.unknown and not os.path.isabs(target)
    return Place(Path(os.path.normpath(place.cwd / target)), place.switched, unknown,
                 os.path.normpath(os.path.join(place.tail, target)) if unknown else "")


def redirected(simple) -> bool:
    """A command that may act on another repository or config than the one where it runs: run with
    variables set on it (`GIT_DIR=`, `env HOME=`), or a git call with global options other than `-C`
    (`--git-dir`, `--work-tree`, `--config-env`, `-c`)."""
    call = SH.git_call(simple)
    own = simple.argv[1:len(simple.argv) - len(call.args) - 1] if call else []
    return bool(simple.env) or any(a.startswith("-") and a != "-C" for a in own)


def config_keys(simple, call) -> list[str]:
    """The config keys (lowercased) a git call sets for itself: `-c key=value`, `--config-env=key=VAR`,
    and GIT_CONFIG_* variables, which may set any key (named "GIT_CONFIG_*")."""
    keys = [c.partition("=")[0] for c in call.config]
    own = simple.argv[1:len(simple.argv) - len(call.args) - 1]
    for i, arg in enumerate(own):
        if arg.startswith("--config-env"):
            value = arg.partition("=")[2] if "=" in arg else (own[i + 1] if i + 1 < len(own) else "")
            keys.append(value.partition("=")[0].lower())
    return keys + ["GIT_CONFIG_*" for name in simple.env if name.startswith("GIT_CONFIG")]


def config_write(simple) -> bool:
    """Whether a part of a command may change git config: `git config` with a value or an edit option,
    `git branch`/`switch`/`checkout` setting an upstream, `git remote` other than listing, or a
    redirect into a file named like a git config."""
    if any("config" in target for target in simple.writes):
        return True
    call = SH.git_call(simple)
    if call is None:
        return False
    shorts, longs, positional = SH.options(call.args)
    if call.sub == "config":
        return len(positional) > 1 or any(n.startswith(("--add", "--unset", "--replace", "--edit", "--rename", "--remove"))
                                          for n in longs) or "e" in shorts
    if call.sub in ("branch", "switch", "checkout"):
        return "u" in shorts or "t" in shorts or any(n.startswith(("--set-upstream", "--track")) for n in longs)
    return call.sub == "remote" and positional[:1] not in ([], ["show"], ["get-url"], ["-v"])


@functools.cache
def git_builtins() -> frozenset:
    """git's builtin subcommands: an alias of the same name never runs."""
    code, out = git_out(["--list-cmds=builtins"], Path.cwd())
    return frozenset(out.split()) if code == 0 else frozenset()


def gh_api_parts(argv: list[str]) -> tuple[str, str, list[str], str | None]:
    """(endpoint, method, field values, --input value) of a `gh api` call. gh sends a POST when fields
    or --input are given without a method."""
    endpoint, method, fields, given = "", "", [], None
    i = 2
    while i < len(argv):
        arg = argv[i]
        name, value = arg, None
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
        elif arg[:2] in GH_API_VALUED and len(arg) > 2 and not arg.startswith("--"):
            name, value = arg[:2], arg[2:]
        if name in GH_API_VALUED:
            if value is None:
                value = argv[i + 1] if i + 1 < len(argv) else ""
                i += 1
            if name in ("-X", "--method"):
                method = value.upper()
            elif name in GH_API_FIELDS:
                fields.append(value)
            elif name == "--input":
                given = value
        elif not arg.startswith("-") and not endpoint:
            endpoint = arg
        i += 1
    return endpoint, method or ("POST" if fields or given is not None else "GET"), fields, given


class Guard:
    def __init__(self, hook_input: dict, config: dict, root: Path):
        self.input = hook_input
        self.config = config
        self.root = root                       # where .nonslop.toml is: this worktree's root
        # where the shell really runs: the session's cwd, even when the config came from a repository below it
        self.start = Path(hook_input.get("cwd") or os.getcwd())
        # where the part of a command being judged runs (see places)
        self.cwd = self.start
        self.switched: dict[str, str] = {}
        self.simples: list = []               # every part of the command being judged (see scratch_repo)
        self.index = 0                         # which of them is being judged
        self.sure = False                      # it runs in `self.cwd`, not only may (see walk)
        self.placed = False                    # the walk is sure of some place where it runs
        self.config_writes: list = []         # the parts of it that change git config (see push_reason)
        # past this, refuse rather than check on: a long chain of git calls must not reach the hook's
        # 120 s timeout, where Claude Code would let the call through unchecked
        self.deadline = time.monotonic() + CHECK_BUDGET
        self.links: dict[str, str] = {}  # find_link's answer for each directory it walked ("": the project)
        self.apart: list[str] = []       # the directories the walk of the project left out
        self.scanned = 0                 # entries listed for them so far
        self.literal: frozenset = frozenset()  # quoted glob words in a Bash command (quoted_globs)
        self.texts: list[str] = []             # its text and the scripts it runs
        self.unknown = False                   # a `cd` in it went where this hook cannot tell (change_dir)
        self.lost = False                      # some move in it has no target that can be told
        self.one_script = False                # it runs one interpreter and nothing that changes a file
        self.plain_tee = False                 # it is one plain write by `tee` (PLAIN_TEE)
        self.tail = ""                         # the literal path walked below that cd (Place.tail)
        self.piped: Counter | None = None      # the words of each command in it that reads a pipe (piped_argvs)
        self.searches: Counter = Counter()     # how often each command's words occur among self.simples
        self.unknown_from: dict = {}           # each such place -> index of the part whose cd led there
        self.final = self.start                # where its last cd leads (places)
        self.subagent = bool(hook_input.get("agent_id"))
        self.alias_depth = 0                   # git aliases being expanded (alias_reason)
        self.merges: dict[tuple[str, str], dict] = {}  # merges let through, for the merge log; repo "" is the session's
        self.top = worktree_root(self.cwd) or root
        self.main = main_root(self.cwd)
        self.linked = self.main is not None and self.top.resolve() != self.main.resolve()
        self.scratch = config.get("env", {}).get("scratch", ".claude/tmp").strip("/")

    # ------------------------------------------------------------ paths

    def path_reason(self, raw: str) -> str | None:
        """Why an edit or shell write to `raw` is refused."""
        # the shell expands `~` and $HOME, and a write follows symlinks: judge the file really written
        expanded = expand_home(raw)
        path = Path(os.path.realpath(self.cwd / expanded))
        top, main = (r.resolve() if r is not None else None for r in (self.top, self.main))
        roots = [r for r in (top, main) if r is not None and inside(path, r)]
        if any((path.relative_to(r).as_posix() + "/").startswith(f"{self.scratch}/nonslop/") for r in roots):
            return (f"`{raw}` is nonslop's own state (logs, slice records, retry counters). "
                    "It is written by the hooks and by `nonslop slice ...`, never by hand.")
        settings = Path(os.path.realpath(machine.config_path()))
        if path in (settings, settings.parent):  # the directory: `cp x ~/.config/nonslop/` writes the file in it
            return (f"`{raw}` holds the machine owner's nonslop settings (machine.toml): the memory budget for "
                    "builds on this machine. Only the owner edits it; report what you needed instead.")
        installed = PLUGIN_ROOT.resolve()
        develops_plugin = inside(installed, top) or inside(installed, main) or inside(top, installed)
        # every installed version lives under the cache, not only the one running: a new file there counts too
        cache = Path(os.path.realpath(Path.home() / ".claude" / "plugins" / "cache" / "nonslop"))
        if (inside(path, installed) and not develops_plugin) or (inside(path, cache) and not inside(top, cache)):
            return f"`{raw}` is inside the installed nonslop plugin; the gates are not yours to edit."
        # after a cd to a variable the directory may be anywhere in the plugin: a relative path that, joined
        # to the literal part of that cd and without leading `..`, ends one of its gate files is refused
        if self.unknown and not os.path.isabs(expanded) and not develops_plugin:
            suffixes = plugin_suffixes(str(installed))
            parts = Path(os.path.normpath(os.path.join(self.tail, expanded))).parts
            while parts[:1] == ("..",):
                parts = parts[1:]
            if suffixes is None or parts in suffixes:
                return (f"`{raw}` is written after a `cd` to a variable this hook cannot resolve, and a file in the "
                        "installed nonslop plugin ends with that path; the gates are not yours to edit. "
                        "cd to a literal path.")
        if main is not None and self.linked and inside(path, main) and not inside(path, top):
            within = path.relative_to(main).as_posix() + "/"
            if within.startswith((".claude/worktrees/", f"{self.scratch}/")):
                return None  # another worktree is not the main checkout; scratch is shared on purpose
            return self.main_checkout_message(raw)
        return None

    def main_checkout_message(self, raw: str) -> str:
        return (f"`{raw}` is in the main checkout, but you work in the worktree `{self.top}`. "
                "Use paths inside your worktree (relative paths are safest).")

    # ------------------------------------------------------------ scratch and symlinks

    def in_scratch(self, raw: str, base: Path) -> bool:
        """Whether `raw`, read from `base`, is in the scratch directory of this worktree or of the main
        checkout, as written or once its symlinks are resolved."""
        written = Path(os.path.normpath(base / expand_home(raw)))
        for path in (written, Path(os.path.realpath(written))):
            for top in {r for t in (self.top, self.main) if t is not None for r in (t, t.resolve())}:
                if inside(path, top) and (path.relative_to(top).as_posix() + "/").startswith(f"{self.scratch}/"):
                    return True
        return False

    def scratch_git_reason(self, call, shorts: set[str], longs: list[str], positional: list[str]) -> str | None:
        """Why a `git add` or `git commit` is refused: it takes a file under the scratch directory into git."""
        where = self.cwd / call.directory if call.directory else self.cwd
        if self.throwaway(where):  # git adds to that repository, never to the project's
            return None
        top = worktree_root(where) or where
        named = [(p.removeprefix(":/"), top if p.startswith(":/") else where) for p in positional]
        if call.sub == "commit":  # what is staged goes in too, and with -a every tracked change
            for args in (["diff", "--cached", "--name-only", "-z"],
                         *([["diff", "--name-only", "-z"]] if "a" in shorts or SH.has_long(longs, "--all", 4) else [])):
                code, out = git_out(args, where)
                named += [(name, top) for name in out.split("\0") if name] if code == 0 else []
        hit = next((raw for raw, base in named if self.in_scratch(raw, base)), None)
        if hit is None:
            return None
        return (f"`{hit}` is in the scratch directory `{self.scratch}/`, which never goes into git. Scratch holds only "
                "what can be deleted at any time: keep what must survive in the repo or the state file, unstage "
                "the file (`git restore --staged <path>`), and delete scratch with `nonslop scratch rm <path>`.")

    def records_dir(self) -> Path | None:
        """The folder of the project's slice records, None when there is none."""
        if self.main is None:
            return None
        # not `scratch_dir`, which makes the folder: judging a `mv` or `rm` must not change the project
        path = self.main / self.config.get("env", {}).get("scratch", ".claude/tmp") / "nonslop" / "slices"
        return path if path.is_dir() else None

    def open_slice(self, where: Path, branch: str) -> bool:
        """Whether `branch` of the repository at `where` is the branch of an open slice of this project."""
        if not self.records_dir() or not where.is_dir():
            return False
        mine = main_root(where)
        if mine is None or mine.resolve() != self.main.resolve():
            return False  # another repository: the records say nothing about its branches
        record = slices.load(self.config, where, branch)
        return record.get("branch") == branch and record.get("status") in slices.OPEN

    def branch_loss_reason(self, call) -> str | None:
        """Why a git call is refused that deletes or moves a slice branch whose commits are only here."""
        where = self.cwd / call.directory if call.directory else self.cwd
        for branch in overwritten_branches(call.sub, call.args):
            if not self.open_slice(where, branch) or branch == self.branch(call.directory):
                continue
            code, count = git_out(["rev-list", "--count", f"refs/heads/{branch}", "--not", "--remotes"], where)
            if code == 0 and count != "0":
                return (f"`{branch}` is the branch of an open slice and {count} of its commits are on no remote; "
                        f"`git {call.sub}` here would lose them. Save them first, as its own call: "
                        f"`git push origin {branch}`. If its pull request is merged (a squash merge), do not push: "
                        f"close the slice instead, `nonslop slice close {branch} merged`.")
        return None

    def records_removal_reason(self, simple) -> str | None:
        """Why `rm -r` or `mv` is refused that takes the slice records away while a slice is open."""
        shorts, longs, _ = SH.options(simple.argv[1:])
        recursive = {"r", "R"} & shorts or SH.has_long(longs, "--recursive", 3)
        if not (simple.prog == "mv" or simple.prog == "rm" and recursive) or not (records := self.records_dir()):
            return None
        for raw in removed_paths(simple):
            full = str(self.cwd / expand_home(raw))
            for name in glob.glob(full) or [full]:
                path = Path(name)
                if path.is_symlink() and not raw.endswith("/"):
                    continue  # the link goes, not what it points at
                if inside(records.resolve(), path.resolve()) and any(
                        r.get("status") in slices.OPEN for r in slices.all_records(self.config, self.main)):
                    return (f"`{raw}` holds nonslop's slice records, and a slice is still open. Delete what you "
                            "made in scratch with `nonslop scratch rm <path>`, and finished slices' leftovers "
                            "with `nonslop clean`.")
        return None

    def symlink_reason(self, simple) -> str | None:
        """Why a call is refused that makes a symlink in the scratch directory, or deletes through a symlink."""
        if simple.prog in ("ln", "cp") and (dest := self.link_into_scratch(simple)):
            return (f"`{simple.prog}` here makes a symlink in the scratch directory (`{dest}`). Scratch holds no "
                    "symlinks, so nothing that deletes there can reach a link's target: copy the file instead, or "
                    "use it where it is.")
        if not (hit := self.follows_link(simple)):
            return None
        what, raw, unsure = hit
        hint = (" Under scratch, `nonslop scratch rm <path>` deletes without following symlinks."
                if raw and self.in_scratch(raw, self.cwd) else "")
        follow = (", so the guard cannot rule out that the deletion follows a symlink and deletes in its target" if unsure
                  else ": the deletion would follow a symlink and delete in its target")
        return (f"{what}{follow}. Deleting through a symlink "
                f"is the owner's call: the owner must run it themselves. Deleting the link itself (`rm <link>`, no "
                f"trailing slash) is allowed.{hint}")

    def link_into_scratch(self, simple) -> str | None:
        """The destination under scratch of `ln -s` or `cp -s`, if that is where it makes its links."""
        long = "--symbolic" if simple.prog == "ln" else "--symbolic-link"
        shorts, longs, positional = SH.options(simple.argv[1:], "St", ("--suffix", "--target-directory"))
        if "s" not in shorts and not SH.has_long(longs, long, 4):
            return None
        # with one operand, ln makes the link in the directory it runs in
        dests = target_dirs(simple) or (positional[-1:] if len(positional) > 1 else ["."])
        return next((d for d in dests if self.in_scratch(d, self.cwd)), None)

    def follows_link(self, simple) -> tuple[str, str, bool] | None:
        """(what, path, unsure) for a deletion that follows, or may follow, a symlink to its target:
        rsync --delete with -L or -K or into a symlinked destination, `find -L`/`-H`/`-follow` with a
        deleting action, a remover given a symlink with a trailing `/` or `/.` or a path through a
        symlinked directory, or one the shell expands, or run after a cd the shell expands, while the
        project holds a symlink (`unsure`)."""
        if simple.prog == "rsync":
            removed, what = rsync_deleted(simple), "`rsync --delete` into"
            if isinstance(removed, str):
                return removed, "", False
        else:
            removed, what = self.removed(simple), "removing"
            if simple.prog == "find" and removed and any(a in ("-L", "-H", "-follow") for a in simple.argv[1:]):
                return "`find -L`/`-H`/`-follow` with a deleting action follows symlinks", "", False
        if not removed:
            return None
        expanded = [raw for raw in removed if self.non_literal(raw)]
        cd = self.unknown_cd(simple)
        named = [f"after `cd {cd}`"] * bool(cd) + [f"`{raw}`" for raw in expanded]
        if named and (link := self.project_link([None] if cd else [self.reach(raw) for raw in expanded])):
            if link == TOO_MANY:
                return (f"{what} {named[0]}, which the shell expands, in a project with more than {SCAN_CAP} "
                        "entries, too many to check for a symlink"), "".join(expanded[:1]), True
            return (f"{what} {named[0]}, which the shell expands, while the project holds a symlink at "
                    f"`{link}`"), "".join(expanded[:1]), True
        if link := self.cwd_link():
            return f"it runs in `{self.cwd}`, which a `cd` reached through the symlink `{link}`", "", False
        for raw in removed:
            if link := (self.prefix_link(raw) if self.non_literal(raw) else self.literal_link(raw)):
                return f"{what} `{raw}` goes through the symlink `{link}`", raw, False
        return None

    def unknown_cd(self, simple) -> str | None:
        """The target of a cd/pushd before `simple` in the command that the shell expands: a glob, a
        variable, a substitution or a `~user`."""
        before = next((i for i, other in enumerate(self.simples) if other is simple), len(self.simples))
        for other in self.simples[:before]:
            if other.prog in ("cd", "pushd"):
                operands = [a for a in other.argv[1:] if not a.startswith("-")]
                if any(a == "" or self.non_literal(a) for a in operands):
                    return " ".join(operands) or '"$(...)"'
        return "$..." if self.unknown else None

    def non_literal(self, raw: str) -> bool:
        """Whether the shell may expand `raw` into a path the guard cannot read off it: a glob or brace
        character or any `$` or backtick, quoted or not (quoting is not trusted here: a quote hidden
        where the guard's split misreads it would make a pattern look literal), a `~user`, or a word
        that held a substitution. A leading `~/` and $HOME are expanded here."""
        path = expand_home(raw)
        return bool(NOT_LITERAL.search(path) or path.startswith("~") or isinstance(raw, SH.Expanded))

    def reach(self, raw: str) -> Path | None:
        """The directory the shell's expansion of `raw` stays below: its literal leading ones. None when what
        follows them may climb or go anywhere (a variable, a substitution, a leading `.`, a `..`, a brace
        or bracket holding a `.` or a `/`)."""
        path = expand_home(raw)
        parts = Path(path).parts
        literal = list(itertools.takewhile(lambda part: not NOT_LITERAL.search(part), parts))
        rest = parts[len(literal):]
        if (not rest or isinstance(raw, SH.Expanded) or path.startswith("~") or ".." in rest
                or any(re.search(r"[$`]|^\.", part) or "." in part and re.search(r"[{\[]", part) for part in rest)
                or not literal and path.startswith("{") and "/" in path):
            return None
        return Path(os.path.normpath(Path(self.cwd).joinpath(*literal)))

    def cwd_link(self) -> str | None:
        """The symlink a `cd` earlier in the command went through to reach this part's directory: walked
        from the start when the cd stayed below it, else from `/`."""
        if self.cwd == self.start:
            return None
        cwd = Path(self.cwd)
        if inside(cwd, Path(self.start)):
            link = slices.symlink_on_way(self.start, cwd.relative_to(self.start).parts)
        else:
            link = slices.symlink_on_way(Path("/"), cwd.parts[1:])
        return str(link) if link else None

    def project_link(self, reaches: list[Path | None]) -> str | None:
        """The first symlink in the main checkout or the session's directory; TOO_MANY past SCAN_CAP entries
        or the deadline. Links under the scratch directory, `.claude/worktrees/` and DEPENDENCIES count only
        when one of `reaches` (see reach) may lead there. Each directory is walked once per command."""
        roots = [str(r) for r in (self.main, self.top, self.start) if r is not None]
        if link := self.find_link("", roots):
            return link
        return next((link for apart in self.apart
                     if any(r is None or inside(r, Path(apart)) or inside(Path(apart), r) for r in reaches)
                     and (link := self.find_link(apart, [apart]))), None)

    def find_link(self, key: str, roots: list[str]) -> str:
        """The first symlink below `roots`, leaving out `.git`; for the project (key ""), it also leaves out
        the directories it collects in `self.apart`."""
        if key in self.links:
            return self.links[key]
        apart = {os.path.join(r, part) for r in roots for part in (self.scratch, ".claude/worktrees")} if not key else set()
        todo, seen = list(roots), set()
        while todo:
            directory = todo.pop()
            if directory in seen:
                continue
            seen.add(directory)
            if not key and (directory in apart or os.path.basename(directory) in DEPENDENCIES and directory not in roots):
                self.apart.append(directory)
                continue
            try:
                with os.scandir(directory) as listing:
                    entries = list(listing)
            except OSError:
                continue
            for entry in entries:
                self.scanned += 1
                if self.scanned > SCAN_CAP or time.monotonic() > self.deadline:
                    return self.links.setdefault(key, TOO_MANY)
                if entry.is_symlink():
                    return self.links.setdefault(key, entry.path)
                if entry.name != ".git" and entry.is_dir(follow_symlinks=False):
                    todo.append(entry.path)
        return self.links.setdefault(key, "")

    def literal_link(self, raw: str) -> str | None:
        """The symlink a removal of the literal path `raw` goes through: a parent directory of it, or
        `raw` itself when it ends in `/` or `/.`. An absolute path outside this worktree and the main
        checkout is not walked."""
        start, parts, follows_last = self.removal_walk(raw)
        if start is None:
            return None
        link = slices.symlink_on_way(start, parts if follows_last else parts[:-1])
        return str(link) if link else None

    def prefix_link(self, raw: str) -> str | None:
        """The symlink on the literal directories that lead a path the shell expands (`../out/*`): the
        project walk does not see a link outside the project."""
        start, parts, _ = self.removal_walk(raw)
        literal = list(itertools.takewhile(lambda part: not NOT_LITERAL.search(part), parts))
        if start is None or not literal or len(literal) == len(parts):
            return None
        link = slices.symlink_on_way(start, literal)
        return str(link) if link else None

    def removal_walk(self, raw: str) -> tuple[Path | None, tuple[str, ...], bool]:
        """Where a removal of `raw` is walked from and its components from there: this part's directory,
        or for an absolute path the worktree or main checkout it is in (None outside both, which the
        caller walks from `/` or not at all); and whether it ends in `/` or `/.`, following its last."""
        path = expand_home(raw)
        stripped = path.rstrip("/")
        follows_last = stripped != path or stripped.endswith("/.")
        if not os.path.isabs(path):
            return self.cwd, Path(stripped).parts, follows_last
        whole = Path(stripped or "/")
        top = next((t for t in (self.top, self.main) if t is not None and inside(whole, t)), None)
        return top, whole.relative_to(top or "/").parts, follows_last

    # ------------------------------------------------------------ git

    def git(self, args: list[str], directory: str | None = None) -> tuple[int, str]:
        return git_out(args, self.cwd / directory if directory else self.cwd)

    def git_reason(self, call, simple) -> str | None:
        sub, args = call.sub, call.args
        valued = {"checkout": "bB", "switch": "cC"}.get(sub) or slop.HOOKED.get(sub, "")
        shorts, longs, positional = SH.options(args, valued, slop.COMMIT_LONG_VALUE)
        isolated = self.subagent or self.linked
        if sub in ("send-pack", "http-push"):
            return f"`git {sub}` pushes past the push checks. Push your slice branch with `git push -u origin <branch>`."
        if sub == "subtree" and positional[:1] == ["push"] and (
                self.subagent or positional[-1:] and positional[-1].removeprefix("refs/heads/") == default_branch(
                    self.cwd / call.directory if call.directory else self.cwd)):
            return "`git subtree push` writes to a branch past the push checks. Push your slice branch with `git push -u origin <branch>`."
        if key := next((k for k in config_keys(simple, call) if k == "GIT_CONFIG_*" or k.startswith(ALIAS_CONFIG)), None):
            return (f"`{key}` set on the command line can make a git subcommand run something else (an alias), such as a push to the default branch. "
                    "Run the git command you mean directly, without `-c alias.*`, `--config-env` or GIT_CONFIG_* variables.")
        if sub not in git_builtins() and (reason := self.alias_reason(call, simple)):
            return reason
        if self.subagent and ((sub == "remote" and positional[:1] == ["set-head"])
                              or (sub == "symbolic-ref" and len(positional) > 1 and positional[0].startswith("refs/remotes/"))):
            return ("the remote's HEAD tells the hooks which branch is the default; it is not yours to move. "
                    "Report BLOCKED if it is wrong.")
        if sub == "push" and (reason := self.push_reason(call, simple, shorts, longs, positional)):
            return reason
        if reason := self.branch_loss_reason(call):
            return reason
        if sub in ("add", "commit") and (reason := self.scratch_git_reason(call, shorts, longs, positional)):
            return reason
        if sub == "add" and ("f" in shorts or "--force" in longs):
            return "`git add -f` commits files the project ignores on purpose. Add the files you changed by name."
        try:
            if reason := self.history_reason(call, shorts, longs) or self.checkout_reason(call, shorts, longs, positional):
                return reason
        except Unjudged:
            return (f"git failed or took too long, so whether `git {sub}` rewrites pushed commits cannot be told. "
                    "Check `git status` and run it again as its own call.")
        if sub == "worktree" and positional[:1] == ["remove"]:
            return self.worktree_removal_reason(positional[1:], self.cwd / call.directory if call.directory else self.cwd)
        if not isolated:
            return None
        return self.isolated_reason(sub, shorts, longs, positional) or self.wide_reason(call, shorts, longs, positional)

    def alias_reason(self, call, simple) -> str | None:
        """Why a git subcommand that is not a builtin is refused: it is an alias whose expansion is
        refused, or its alias cannot be read (no such directory, a config another part of this command
        may change, aliases within aliases past ALIAS_DEPTH)."""
        where = self.cwd / call.directory if call.directory else self.cwd
        unsure = (self.alias_depth >= ALIAS_DEPTH or not where.is_dir()
                  or any(o is not simple and (c := SH.git_call(o)) is not None and c.sub == "config" for o in self.simples))
        code, value = (128, "") if unsure else git_out(["config", "--get", f"alias.{call.sub}"], where)
        if code == 1:
            return None  # no such alias: git runs `git-<sub>` or fails
        unreadable = (f"could not read what `git {call.sub}` runs (it may be an alias, and git's config here cannot be "
                      "read or is changed in this command). Run the git command it stands for directly, as its own call.")
        if code != 0 or not value:
            return unreadable
        try:
            if value.startswith("!"):
                # a shell alias runs at the top of the worktree with the call's arguments after it
                expansion = SH.parse(" ".join([value[1:], *map(shlex.quote, call.args)]), keywords=True)
                here = worktree_root(where) or where
            else:
                own = simple.argv[1:len(simple.argv) - len(call.args) - 1]
                expansion = [SH.Simple(argv=["git", *own, *shlex.split(value), *call.args], env=dict(simple.env))]
                here = self.cwd
        except (ValueError, SH.OutOfTime):
            return unreadable
        saved = self.cwd
        self.alias_depth += 1
        try:
            self.cwd = here
            hit = next((h for s in expansion if (h := self.judge(s))), None)
        finally:
            self.cwd, self.alias_depth = saved, self.alias_depth - 1
        return f"`git {call.sub}` is an alias for `{value}`: {hit[1]}" if hit else None

    @staticmethod
    def isolated_reason(sub: str, shorts: set[str], longs: list[str], positional: list[str]) -> str | None:
        """Why a call that discards work is refused where other agents share the stash and files."""
        if sub == "reset" and "--hard" in longs:
            return "`git reset --hard` discards work. Revert the specific change, or report BLOCKED."
        if sub == "clean" and ("f" in shorts or "--force" in longs) and "n" not in shorts:
            return "`git clean` deletes untracked files, yours or another agent's. Delete the files you made by name."
        if sub == "stash" and positional[:1] not in (["list"], ["show"]):
            return "the stash is shared between worktrees: another agent can pop yours. Commit to your branch instead."
        if sub in ("checkout", "restore") and any(p in (".", ":/", "*") for p in positional):
            return f"`git {sub} .` discards every change in the tree. Restore the specific files by name."
        if sub in ("checkout", "switch") and ("f" in shorts or SH.has_long(longs, "--force", 4)
                                              or sub == "switch" and SH.has_long(longs, "--discard-changes", 4)):
            return f"a forced `git {sub}` discards uncommitted changes. Commit them first, or report BLOCKED."
        if sub == "reset" and SH.has_long(longs, "--merge", 4):
            return "`git reset --merge` discards work. Revert the specific change, or report BLOCKED."
        return None

    def wide_reason(self, call, shorts: set[str], longs: list[str], positional: list[str]) -> str | None:
        """Why a git call that takes more than files by name is refused: one that discards the changes in a
        directory, or one that adds everything. Not in a throwaway repository under scratch."""
        sub, args = call.sub, call.args
        if sub not in ("restore", "checkout", "add", "stage") or self.placed and not self.sure:
            return None
        # after `mkdir x && cd x`, x is not there yet, so nothing is sure (see walk): take the call to run in x
        made = not self.placed and not self.final.exists() and {"mkdir", "cd"} <= {
            other.prog for other in self.simples[:self.index]}
        where = Path(os.path.normpath((self.final if made else self.cwd) / expand_home(call.directory or "")))
        paths = args[args.index("--") + 1:] if "--" in args else positional
        told = [p for p in paths if not isinstance(p, SH.Expanded)]  # a substitution may name anything
        if sub in ("add", "stage"):
            if "n" in shorts or "--dry-run" in longs:
                return None
            everything = "A" in shorts or SH.has_long(longs, "--all", 3) or SH.has_long(longs, "--no-ignore-removal", 6)
            wide = "-A" if everything and not paths else next(
                (p for p in told if p == "*" or (path := self.pathspec(p, where)) is None or inside(where, path)), None)
            why = f"`git {sub} {wide}` adds everything, also what is not yours. Add the files you changed by name."
        else:
            if sub == "restore" and ("S" in shorts or SH.has_long(longs, "--staged", 4)) and not (
                    "W" in shorts or SH.has_long(longs, "--worktree", 3)):
                return None
            if sub == "checkout" and "--" not in args:
                if shorts & {"b", "B"} or SH.has_long(longs, "--orphan", 4):
                    return None
                if told[:1] == paths[:1] and paths and git_out(["rev-parse", "--verify", "-q", paths[0] + "^{commit}"], where)[0] == 0:
                    told = [p for p in paths[1:] if p in told]
            wide = next((p for p in told if (path := self.pathspec(p, where)) is None
                         or path.is_dir() and not path.is_symlink()
                         or re.search(r"[*?\[]", p) and not path.exists()), None)
            why = f"`git {sub}` of `{wide}` discards every change in it. Restore the specific files by name."
        return None if wide is None or self.throwaway(where) else why

    @staticmethod
    def pathspec(raw: str, where: Path) -> Path | None:
        """The path a git pathspec names from `where`; None for one with magic other than "from the top"."""
        top = re.match(r":(?:/|\(top\))", raw)
        path = raw[top.end():] if top else raw
        if path.startswith(":"):
            return None
        return Path(os.path.normpath((top and worktree_root(where) or where) / expand_home(path)))

    def throwaway(self, where: Path) -> bool:
        """Whether `where` is in a repository made under the scratch directory: not the project's, nor one
        of its worktrees; or one that an earlier part of the command makes there."""
        if not self.in_scratch(str(where), self.cwd):
            return False
        top = worktree_root(where) if where.is_dir() else None
        mine, project = main_root(top) if top else None, main_root(self.root)
        if top and self.in_scratch(str(top), self.cwd):
            return mine is not None and project is not None and mine.resolve() != project.resolve()
        return self.made_here(where)

    def made_here(self, where: Path) -> bool:
        """Whether `where` is in a repository that an earlier `git init` or `git clone` of this command
        makes under the scratch directory."""
        for other in self.simples[:self.index]:
            call = SH.git_call(other)
            if not call or call.sub not in ("init", "clone"):
                continue
            positional = SH.options(call.args, "bcjou", ("--template", "--separate-git-dir", "--initial-branch",
                                                         "--object-format", "--branch", "--depth", "--origin",
                                                         "--config", "--reference"))[2]
            if call.sub == "init":
                target = positional[0] if positional else "."
            elif len(positional) > 1:
                target = positional[1]
            else:
                target = re.split(r"[/:]", "".join(positional).rstrip("/"))[-1].removesuffix(".git")
            # this part's directory, or the session's: a `cd` may stand on either side of the `init`
            made_dir = [] if self.final.exists() else [self.final]  # `mkdir x && cd x`: x is not there yet
            for base in (self.cwd, self.start, *made_dir):
                made = base / (call.directory or "") / expand_home(target)
                if self.in_scratch(str(made), base) and inside(where.resolve(), made.resolve()):
                    return True
        return False

    def earlier(self) -> set[str]:
        """The git subcommands in the parts before this one, without a reset that moves no branch."""
        calls = [call for other in self.simples[:self.index] if (call := SH.git_call(other))]
        return {call.sub for call in calls if call.sub != "reset" or history_range(call, *SH.options(call.args)[:2])}

    def existing(self, directory: str) -> Path | None:
        """`directory` as this part finds it, None when it cannot be opened or an earlier part of the
        command may make the repository there."""
        where = self.cwd / directory
        opens = where.is_dir() and os.access(where, os.R_OK | os.X_OK)
        return where if opens and not self.earlier() & {"init", "clone"} else None

    def checkout_reason(self, call, shorts: set[str], longs: list[str], positional: list[str]) -> str | None:
        """Why a git call from a linked worktree that writes into the main checkout (`git -C`, or after a
        `cd`) is refused, as a file write there is."""
        sub = call.sub
        reads = ({"--dry-run", "--help", "--show-current-patch"} & set(longs) or "h" in shorts
                 or "n" in shorts and sub in ("add", "clean", "mv", "rm") or set(positional[:1]) & READ_FORMS.get(sub, set())
                 or sub == "apply" and APPLY_READS & set(longs) and "--apply" not in longs)
        if not (self.sure and self.linked and sub in CHECKOUT_WRITES) or reads:
            return None
        where = self.existing(expand_home(call.directory or ""))
        top = worktree_root(where) if where else None
        if top is None or top.resolve() != self.main.resolve():
            return None
        return self.main_checkout_message(call.directory or str(self.cwd))

    def history_reason(self, call, shorts: set[str], longs: list[str]) -> str | None:
        """Why an amend, rebase, reset, rebasing pull or filter-branch is refused: the next push would be."""
        sub, directory = call.sub, call.directory
        amends = sub == "commit" and "--amend" in longs
        rebases = (sub == "rebase" or sub == "pull" and ("r" in shorts or "--rebase" in longs)) and not any(
            name in ("--abort", "--continue", "--skip", "--quit") for name in longs)
        span = history_range(call, shorts, longs)
        if not (amends or rebases or span):
            return None
        # where the repository or the place cannot be told, only the check of HEAD applies
        told = (self.sure and self.existing(directory or "") is not None
                and self.judged(["rev-parse", "--show-toplevel"], directory, ok=(0, 128))[0] == 0)
        if (amends or rebases) and self.pushed(directory, told):
            return ("`--amend` rewrites a commit that is already pushed. Make a new commit." if amends else
                    "rebasing rewrites pushed commits. Update with `git merge origin/<default>` instead.")
        if not (told and span and self.drops_counterpart(directory, *span)):
            return None
        default = default_branch(self.cwd / (directory or ""))
        return (f"`git {sub}` would rewrite commits that are already pushed, and the next push would be refused. "
                f"Update with `git merge origin/{default}` instead; undo a pushed commit with `git revert`.")

    def judged(self, args: list[str], directory: str | None, ok: tuple[int, ...] = (0,)) -> tuple[int, str]:
        """git for judging a rewrite, where a failure or a slow call must not read as "nothing pushed"."""
        left = max(min(REWRITE_GIT_LIMIT, self.deadline - time.monotonic()), 0.1)
        try:
            done = subprocess.run(["git", *args], cwd=self.cwd / (directory or ""), capture_output=True, text=True,
                                  timeout=left, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise Unjudged from None
        if done.returncode not in ok:
            raise Unjudged
        return done.returncode, done.stdout.strip()

    def counterparts(self, branch: str, directory: str | None, default: str) -> list[str]:
        """The remote refs that are `branch`'s own: `<remote>/<branch>`, and its push target when that
        has another name and is not only its upstream (the base it was cut from)."""
        refs = self.judged(["for-each-ref", "--format=%(refname)", f"refs/remotes/*/{branch}"], directory)[1].split()
        (code, target), upstream = (self.judged(["rev-parse", "--symbolic-full-name", f"{branch}@{{{name}}}"],
                                                directory, ok=(0, 128)) for name in ("push", "upstream"))
        if code == 0 and target.startswith("refs/remotes/") and target != upstream[1] and not target.endswith(f"/{default}"):
            refs.append(target)
        return list(dict.fromkeys(refs))

    def drops_counterpart(self, directory: str | None, how: str, kept: str, branch: str | None) -> bool:
        """Whether the rewrite (history_range) surely rewrites or drops a commit that a counterpart of the
        branch holds. After a `git push` in the same command every commit counts as pushed."""
        name = self.judged(["symbolic-ref", "-q", "--short", "HEAD"], directory, ok=(0, 1))[1] if branch is None else branch
        default = default_branch(self.cwd / (directory or ""))
        if name in ("", "HEAD", default):
            return False  # detached, or the default branch, which no slice pushes
        earlier = self.earlier()
        if "push" in earlier:
            return True
        if self.switched_to(directory) or (how != "all" and (not kept or self.moves(kept, name, earlier))):
            return False  # an empty `kept` is a substitution
        for ref in [f"refs/heads/{name}"] + ([kept] if kept else []):
            if self.judged(["rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], directory, ok=(0, 1, 128))[0]:
                return False
        refs = self.counterparts(name, directory, default)
        return bool(refs) and (how == "all" or any(self.loses(ref, how, name, kept, directory) for ref in refs))

    @staticmethod
    def moves(kept: str, name: str, earlier: set[str]) -> bool:
        """Whether the parts before may change which commit `kept` names, or what is above it."""
        if kept.startswith("@{u"):
            return bool(earlier & (DROPS_COMMITS | {"branch", "config"}))
        relative = re.match(rf"@|(ORIG_)?HEAD\b|{re.escape(name)}(?![\w/.-])", kept)
        return kept.startswith("FETCH_HEAD") or bool(earlier & (DROPS_COMMITS | (ADDS_COMMITS if relative else set())))

    def loses(self, ref: str, how: str, name: str, kept: str, directory: str | None) -> bool:
        if how == "range":  # a commit above `kept` that `ref` holds is copied
            count = ["rev-list", "--count", name, "--not", kept]
            return self.judged(count, directory) != self.judged([*count, ref], directory)
        holds = lambda tip: self.judged(["merge-base", "--is-ancestor", ref, tip], directory, ok=(0, 1))[0] == 0
        return holds(name) and not holds(kept)

    def push_reason(self, call, simple, shorts: set[str], longs: list[str], positional: list[str]) -> str | None:
        if "f" in shorts or any(name.startswith("--force") for name in longs) or any(p.startswith("+") for p in positional):
            return "force push rewrites a pushed branch. Add a new commit instead; never force-push."
        directory = call.directory
        default = default_branch(self.cwd / directory if directory else self.cwd)
        keys = [k for k in config_keys(simple, call) if k.startswith(PUSH_CONFIG)]
        if any(other is not simple for other in self.config_writes):
            reason = ("this command changes git config (a remote, an upstream, push settings) and pushes; the push "
                      f"would be judged on the config before the change and could reach the default branch `{default}`. "
                      "Run the config change as its own call.")
        elif any(SH.has_long(longs, full, 4) for full in ("--all", "--mirror", "--branches")):
            reason = (f"`--all`/`--mirror` push every branch, the default branch `{default}` too. "
                      "Push your slice branch by name: `git push -u origin <branch>`.")
        elif keys:
            reason = (f"`{keys[0]}` set on the command line changes where a push goes, possibly to the default branch `{default}`. "
                      "Push your slice branch by name: `git push -u origin <branch>`.")
        else:
            reason = self.refspec_reason(directory, default, positional, longs)
        return reason if reason and not self.scratch_repo(call, simple, positional, longs) else None

    def refspec_reason(self, directory: str | None, default: str, positional: list[str], longs: list[str]) -> str | None:
        """Why a push's refspecs, named or implied by the repo's config, reach the default branch.
        Destinations are read as git reads them: HEAD and @ are the current branch, a short source
        is its full ref name, `heads/x` and `refs/heads/x` are branch x."""
        current = self.branch(directory)
        refspecs = positional[1:]
        if not refspecs:
            if "--tags" in longs:
                return None
            code, out = self.git(["config", "--get-regexp", r"^remote\..*\.push$"], directory)
            refspecs = [line.split(" ", 1)[1] for line in out.splitlines() if " " in line] if code == 0 else []
        if not refspecs:
            return self.implied_reason(directory, default, current)
        for refspec in refspecs:
            if "*" in refspec:
                return f"`{refspec}` is a pattern that can push the default branch `{default}`. Push your slice branch by name."
            src, _, dst = refspec.lstrip("+").partition(":")
            name = self.destination(src, dst, current, directory)
            if name in (None, "HEAD", "@"):
                return (f"`{refspec}` does not name a branch to push to (HEAD is detached, or the remote's HEAD is named). "
                        "Name the destination: `git push origin HEAD:<your branch>`.")
            if name == default:
                return f"`{refspec}` writes to the default branch `{default}`. Push your slice branch and open a pull request."
            if reason := self.push_over_reason(refspec, src, name, current, directory):
                return reason
        return None

    def push_over_reason(self, refspec: str, src: str, name: str, current: str, directory: str | None) -> str | None:
        """Why a push of `src` over the open slice branch `name` is refused. A successor builder pushes it
        from another branch or a detached HEAD, so the name of the source alone does not tell."""
        where = self.cwd / directory if directory else self.cwd
        if not src or not self.open_slice(where, name):
            return None
        rev = current if src in ("HEAD", "@") and current != "HEAD" else src
        source = re.sub(r"[~^].*", "", rev)
        for prefix in ("refs/", "heads/", "remotes/", "origin/"):
            source = source.removeprefix(prefix)
        if source == name:
            return None
        if self.open_slice(where, source):
            why = f"`{source}`, the branch of another open slice, over `{name}`"
        elif current == name:
            return None  # this branch by one of its commits
        elif self.git(["merge-base", "--is-ancestor", f"refs/remotes/origin/{name}", rev], directory)[0] == 1:
            why = f"over `{name}`, the branch of an open slice, without the commits `origin/{name}` holds"
        else:
            return None  # it only adds to what is there, or nothing is there yet
        return (f"`{refspec}` pushes {why}. Push your branch under its own name, or, to continue that slice, "
                f"start from `origin/{name}`.")

    def implied_reason(self, directory: str | None, default: str, current: str) -> str | None:
        """Why a push with no refspec anywhere reaches the default branch, by push.default."""
        mode = self.git(["config", "push.default"], directory)[1] or "simple"
        if mode == "matching":
            return ("push.default is `matching`: a bare `git push` pushes every branch with a match, the default "
                    "branch too. Push your slice branch by name: `git push -u origin <branch>`.")
        if mode == "nothing":
            return None
        merge = self.git(["config", f"branch.{current}.merge"], directory)[1] if mode in ("upstream", "tracking") else ""
        if self.destination("HEAD", merge, current, directory) == default:
            return f"you are on the default branch `{default}`; nothing is pushed to it directly. Branch first."
        return None

    def destination(self, src: str, dst: str, current: str, directory: str | None) -> str | None:
        """The branch name a push of `src` to `dst` writes on the remote (dst empty: src's own name);
        None for a detached HEAD pushed to no named destination."""
        if not dst:
            if src in ("HEAD", "@"):
                return None if current == "HEAD" else current
            code, full = self.git(["rev-parse", "--symbolic-full-name", src], directory)
            dst = full if code == 0 and full.startswith("refs/heads/") else src
        if dst.startswith("refs/heads/"):
            return dst.removeprefix("refs/heads/")
        return dst.removeprefix("heads/")

    def scratch_repo(self, call, simple, positional: list[str], longs: list[str]) -> bool:
        """True when a push runs in a throwaway repo under the scratch dir (a test fixture made with
        `git init`): not the project's repository or one of its worktrees, and pushing to none of the
        project's remotes. Its default branch is nothing the push rules protect."""
        top = worktree_root(self.cwd / call.directory if call.directory else self.cwd)
        roots = {r for r in (self.root, self.top, self.main) if r is not None}
        if top is None or not any(inside(top.resolve(), (r / self.scratch).resolve()) for r in roots):
            return False
        if "--repo" in longs or self.scratch_unsure(simple):
            return False  # a destination or repository set by the command itself: not read here
        project, mine = main_root(self.root), main_root(top)
        if project is None or mine is None or mine.resolve() == project.resolve():
            return False  # the project itself, e.g. a `slice verify` worktree placed under scratch
        ours = {remote_key(url, self.root) for url in remote_urls(self.root)}
        theirs = remote_urls(top)
        if positional:
            code, url = git_out(["ls-remote", "--get-url", positional[0]], top)
            theirs.append(url if code == 0 and url else positional[0])
        for url in theirs:
            key = remote_key(url, top)
            path = Path(key)
            if key in ours or (path.is_absolute() and path.exists()
                               and (main_root(path) or path).resolve() == project.resolve()):
                return False
        return True

    def scratch_unsure(self, simple) -> bool:
        """Whether the command may change where a scratch push goes or which repository it pushes,
        so the repo's config read now does not tell: options or variables on the push, a word the
        shell expands, or another part that sets a remote or config (`git remote`, `git config`, a
        write to a git or config file) or that the guard cannot read (any program not known to only
        print or move)."""
        if not any(s is simple for s in self.simples) or redirected(simple):
            return True
        if any(re.search(r"[$`*?\[{~]", arg) for arg in simple.argv):
            return True
        for other in self.simples:
            if other is simple:
                continue
            call = SH.git_call(other)
            if (call.sub in ("remote", "config") or redirected(other)) if call else other.prog not in TEXT_ONLY - {"gh"}:
                return True
            if any("git" in target or "config" in target for target in slop.write_targets(other, SH)):
                return True
        return False

    def switched_to(self, directory: str | None) -> str | None:
        """The branch an earlier part of this command switched the worktree of `directory` to."""
        if not self.switched:
            return None
        return self.switched.get(str(worktree_root(self.cwd / directory if directory else self.cwd)))

    def branch(self, directory: str | None) -> str:
        return self.switched_to(directory) or self.git(["rev-parse", "--abbrev-ref", "HEAD"], directory)[1]

    def pushed(self, directory: str | None, told: bool = False) -> bool:
        """True when HEAD (or the branch an earlier part switched to) is already on a remote branch. A git
        that fails reads as not pushed, except in a repository known to be there (`told`)."""
        switched = self.switched_to(directory)
        for ref in ([switched] if switched else []) + ["HEAD"]:  # a branch still to be created is not a ref yet
            args = ["branch", "-r", "--contains", ref]
            code, out = self.judged(args, directory, ok=(0, 129)) if told else self.git(args, directory)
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

    def worktree_removal_reason(self, paths: list[str], base: Path) -> str | None:
        for raw in paths:
            path = base / raw
            if not path.is_dir():
                continue
            if time.monotonic() > self.deadline:
                return f"checking worktree `{raw}` took too long, so it was not checked. Remove one worktree per call."
            code, dirty = git_out(["status", "--porcelain"], path)
            if code == 0 and dirty:
                return (f"worktree `{raw}` has uncommitted changes; removing it deletes them. "
                        "Commit and push them from that worktree.")
            code, ahead = git_out(["log", "--oneline", "HEAD", "--not", "--remotes", "-n", "1"], path)
            if code == 0 and ahead and not self.tree_on_default(path):
                return (f"worktree `{raw}` has commits that are on no remote; removing it can strand them. "
                        "Push its branch first.")
        return None

    def removed(self, simple) -> list[str]:
        """removed_paths with each settled variable filled in (settled_variables)."""
        return [raw if isinstance(raw, SH.Expanded) else expanded(raw, self.settled) for raw in removed_paths(simple)]

    def hidden_removal_reason(self, simple) -> str | None:
        """A removal whose operands this hook cannot see (fed by xargs, or a variable), in a command that
        names .claude/worktrees: refused while any worktree there holds unsaved work."""
        if simple.prog not in REMOVERS or not any(".claude/worktrees" in text for text in self.texts):
            return None
        if not from_xargs(simple) and not any("$" in raw for raw in self.removed(simple)):
            return None
        trees = worktrees_under(str((self.main or self.top) / ".claude" / "worktrees"), self.cwd)
        # `cd .../.claude/worktrees/wt && find . | xargs rm`: the only mention is the cd into the worktree
        # the command ends up in, so that worktree's own files are what it removes. In a path that nests
        # worktrees, the last mention names the worktree.
        mention = r"\.claude/worktrees(?:/([^/\s'\";&|)]+))?(?![^\s'\";&|)]*\.claude/worktrees)"
        named = {m for text in self.texts for m in re.findall(mention, text)}
        final = Path(os.path.realpath(self.final))
        trees = [t for t in trees if not (named == {t.name} and (t == final or t in final.parents))]
        if reason := self.worktree_removal_reason([str(t) for t in trees], self.cwd):
            return (f"`{simple.prog}` here takes its paths from xargs or a variable, in a command that names "
                    f".claude/worktrees, and {reason[0].lower()}{reason[1:]} Name the paths literally.")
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

    # gh pr merge flags that take a value, long and short; the value is not the pull request
    MERGE_VALUED = ("--repo", "--body", "--body-file", "--subject", "--author-email", "--match-head-commit")
    MERGE_VALUED_SHORT = ("-R", "-b", "-F", "-t", "-A")

    @classmethod
    def merge_args(cls, argv) -> tuple[list[str], str | None, str | None]:
        """(positional arguments, the -R/--repo value, the --match-head-commit value) of a `gh pr merge`.
        A value is None when absent; the pin is also None after a flag cluster or `--` this walk does not emulate."""
        positional, repo, pin, unknown = [], None, None, False
        i = 3 if argv[1:3] == ["pr", "merge"] else argv.index("merge", 2) + 1
        while i < len(argv):
            arg = argv[i]
            long = arg.split("=", 1)[0] if arg.startswith("--") else ""
            value = None
            if long in cls.MERGE_VALUED:
                value = arg.split("=", 1)[1] if "=" in arg else (argv[i + 1] if i + 1 < len(argv) else "")
                i += 1 if "=" in arg else 2
            elif arg[:2] in cls.MERGE_VALUED_SHORT and not arg.startswith("--"):
                value = arg[2:] if len(arg) > 2 else (argv[i + 1] if i + 1 < len(argv) else "")
                i += 1 if len(arg) > 2 else 2
            elif arg == "--" or (len(arg) > 2 and arg[0] == "-" and arg[1] != "-"
                                 and any(c in arg[1:] for c in "RbFtA")):
                # a bundled short-flag cluster or `--` that may carry a value: not emulated, so repo and pin are unknown
                repo, unknown = "?", True
                i += 1
                continue
            else:
                if not arg.startswith("-"):
                    positional.append(arg)
                i += 1
                continue
            if long == "--repo" or arg[:2] == "-R" and not arg.startswith("--"):
                repo = value if repo is None else "?"  # a repeated -R is not guessed at
            elif long == "--match-head-commit":
                pin = value
        return positional, repo, None if unknown else pin

    @staticmethod
    def flagged_merge(argv) -> bool:
        """`gh -R x/y pr merge`: gh flags before the subcommand."""
        return len(argv) > 1 and argv[1].startswith("-") and "pr" in argv[2:] and argv[argv.index("pr", 2) + 1:][:1] == ["merge"]

    @classmethod
    def merged_pr(cls, command) -> str | None:
        """The pull request a `gh pr merge` or merge API call merges ("" for the current branch's)."""
        argv = command.argv
        if command.prog == "gh" and (argv[1:3] == ["pr", "merge"] or cls.flagged_merge(argv)):
            return next(iter(cls.merge_args(argv)[0]), "")
        if command.prog == "gh" and argv[1:2] == ["api"]:
            hit = next((MERGE_API.search(a) for a in argv[2:] if MERGE_API.search(a)), None)
            return hit[1] if hit else None
        return None

    @classmethod
    def merged_repo(cls, command) -> str | None:
        """The OWNER/REPO gh will merge in: "" for the session's own, None when it cannot be told (refused).
        A pull request URL wins over -R in gh; the two naming different repositories is not guessed at."""
        argv = command.argv
        # GH_REPO and GH_HOST redirect gh; they may sit in the environment, in assignments, or after `env`
        if (any(k in os.environ or k in command.env for k in ("GH_REPO", "GH_HOST"))
                or any(re.match(r"GH_(REPO|HOST)=", a) for a in argv)):
            return None
        if argv[1:2] == ["api"]:
            for a in argv[2:]:
                if MERGE_API.search(a):
                    hit = re.search(r"(?:^|/)repos/([^/]+)/([^/]+)/pulls/\d+/merge\b", a)
                    if not hit:
                        return None
                    if (hit[1], hit[2]) == ("{owner}", "{repo}"):
                        return ""
                    return None if re.search(r"[{}$`]", hit[1] + hit[2]) else f"{hit[1]}/{hit[2]}"
            return ""
        if cls.flagged_merge(argv):
            return None
        positional, flag, _ = cls.merge_args(argv)
        if flag is not None and not re.fullmatch(r"[^/\s]+/[^/\s]+", flag):
            return None
        url = next((re.search(r"^https?://[^/]+/([^/]+/[^/]+)/pull/\d+", p) for p in positional[:1]), None)
        if url and flag is not None and url[1].lower() != flag.lower():
            return None
        return url[1] if url else (flag or "")

    @classmethod
    def merge_pin(cls, command) -> tuple[str | None, str]:
        """(the head sha a merge is pinned to or None, the flag that pins it): `--match-head-commit` for
        `gh pr merge`, read by the same walk as its other flags so a word taken as another flag's value pins
        nothing; the `sha` field for the REST merge. A body from --input or a field read from a file
        (`-F sha=@f`) is not read, so it pins nothing the guard can see."""
        argv = command.argv
        if argv[1:2] != ["api"]:
            return cls.merge_args(argv)[2], "--match-head-commit "
        _, _, fields, given = gh_api_parts(argv)
        shas = [f.split("=", 1)[1] for f in fields if f.startswith("sha=")]
        if given is not None or not shas or shas[-1].startswith("@"):
            return None, "-f sha="
        return shas[-1], "-f sha="

    def session_repo(self) -> str:
        code, url = git_out(["remote", "get-url", "origin"], self.cwd)
        hit = re.search(r"[:/]([^/:]+/[^/]+?)(?:\.git)?/?$", url) if code == 0 else None
        return hit[1].lower() if hit else ""

    def other_merge_config(self, repo: str) -> tuple[dict, str]:
        """(config, note) from the other repository's .nonslop.toml on its default branch.
        Unreadable means the strictest defaults, and the note says which file."""
        import tomllib  # here, not at the top: on Python < 3.11 main() must still run to say so
        code, out = self.run(["gh", "api", f"repos/{repo}/contents/.nonslop.toml"])
        try:
            if code != 0:
                raise ValueError("not found")
            config = tomllib.loads(base64.b64decode(json.loads(out)["content"]).decode("utf-8"))
        except (ValueError, KeyError, TypeError):
            return {}, (f"could not read {repo}'s .nonslop.toml, so its [merge] settings are unknown and the strictest "
                            "defaults apply (allow_no_ci false, guard on)")
        return config, ""

    def merge_reason(self, command) -> str | None:
        pr = self.merged_pr(command)
        if pr is None:
            return None
        if self.subagent:
            return "subagents never merge. Report DONE; the coordinator merges."
        repo = self.merged_repo(command)
        if repo is None:
            return ("could not tell which repository this merge acts on (a -R/--repo value or an API path that is not "
                    "OWNER/REPO, or a pull request URL that disagrees with -R), so its readiness is unknown. "
                    "Name the repository one way (-R OWNER/REPO) and retry.")
        alone = all(other is command or not other.argv or (other.prog in READ_FILTERS | {"cd"} and not other.writes)
                    for other in self.simples)
        if repo and repo.lower() != self.session_repo():
            config, note = self.other_merge_config(repo)
            if (bad := next((key for key in ("merge", "done") if not isinstance(config.get(key, {}), dict)), None)):
                return (f"{repo}'s .nonslop.toml sets `{bad}` to something other than a [{bad}] table, so its merge "
                        f"settings cannot be read. Fix that file in {repo} and retry.")
            merge, done = config.get("merge", {}), config.get("done", {})
            return self.unready_reason(pr, merge, repo, done, note, config, self.merge_pin(command), alone)
        merge = self.config.get("merge", {})
        if merge.get("guard", True) is False:
            self.merges[(pr, "")] = {"repo": "", "pr": pr, "head": "", "passed": [], "note": "[merge] guard = false"}
            return None
        return self.unready_reason(pr, merge, pin=self.merge_pin(command), alone=alone)

    def unready_reason(self, pr: str, merge: dict, repo: str = "", done: dict | None = None, note: str = "",
                       config: dict | None = None, pin: tuple[str | None, str] = (None, ""),
                       alone: bool = False) -> str | None:
        if repo and merge.get("guard", True) is False:
            self.merges[(pr, "")] = {"repo": repo, "pr": pr, "head": "", "passed": [], "note": f"[merge] guard = false in {repo}"}
            return None
        base = f"repos/{repo}" if repo else "repos/{owner}/{repo}"
        info = self.pull_request(pr, repo, base)
        if not info:
            return ("could not look this pull request up over the GitHub REST API (`gh api`), so its readiness is "
                    "unknown. Check `gh auth status`, fix it and retry.")
        if problem := attribution_problem(info, base, self.config if config is None else config, repo):
            return problem
        branch, head = info["headRefName"], info["headRefOid"]
        # the checks below read this head; unpinned, a push between them and the merge would land unchecked
        sha, flag = pin
        if sha is None:
            return (f"this merge of pull request #{info['number']} is not pinned to the head the guard checks, so a "
                    f"push after the check could merge unchecked. Add `{flag}{head}` and retry.")
        if sha.lower() != head:
            return (f"this merge is pinned to {sha or '(nothing)'}, but pull request #{info['number']}'s head is now "
                    f"{head}. Check that head, then pin the merge to it (`{flag}{head}`).")
        prefix = (self.config.get("done", {}) if done is None else done).get("branch_prefix", "claude/")
        allowed = {"repo": repo, "pr": str(info["number"]), "branch": branch, "head": head}
        if not branch.startswith(prefix):
            # not a slice: no verify or review to prove, but its CI must still pass
            if problem := self.ci_problem(head, merge, base):
                return (f"pull request #{info['number']} ({branch} at {head[:9]}) is not proven ready to merge:\n- "
                        f"{problem}\nWait for CI to pass and retry the merge.")
            self.merges[(allowed["pr"], head)] = {**allowed, "passed": ["ci"], "note": "not a slice branch"}
            return None
        if info.get("state") != "OPEN":
            return f"pull request #{info['number']} is {info.get('state')}, not open."
        need = merge.get("require", ["verify", "review", "ci"])
        record = None if repo else slices.load(self.config, self.cwd, branch)
        problems = slices.merge_blockers(record or {"branch": branch}, head, need)
        if repo and (note or problems):
            problems.insert(0, note or f"{repo} is another repository: its slice records were looked for there, not loaded here "
                                       f"(judged by {repo}'s .nonslop.toml)")
        verified = (record or {}).get("verify") or {}
        problems += self.base_problems(info, base, verified if "verify" in need else {}, alone)
        if "ci" in need and (problem := self.ci_problem(head, merge, base)):
            problems.append(problem)
        if not problems:
            self.merges[(allowed["pr"], head)] = {**allowed, "passed": list(need)}
            return None
        return (f"pull request #{info['number']} ({branch} at {head[:9]}) is not proven ready to merge:\n- "
                + "\n- ".join(problems)
                + "\nFix these (re-run `slice verify`, record the review at the new head, wait for CI) and retry the merge.")

    def gh_api_reason(self, simple) -> str | None:
        """Why a `gh api` call is refused: for everyone, a merge or a write to the default branch that
        the merge guard does not see; for a subagent, any write but those its slice flow makes."""
        endpoint, method, fields, given = gh_api_parts(simple.argv)
        path = urllib.parse.unquote(endpoint.split("?", 1)[0])
        if URL_SCHEME.match(path):
            path = URL_SCHEME.sub("", path, count=1).partition("/")[2]  # drop the host of a full URL
        path = path.strip("/")
        if path == "graphql":
            query = self.graphql_query(simple, fields, given)
            if query is None:
                return ("could not read this GraphQL query: it comes from stdin, from a file that is not readable "
                        "JSON (--input), or from a file in a command that does something else. Pass it inline "
                        "(`-f query='...'`), or read the file in a call of its own.")
            if hit := GRAPHQL_MERGES.search(query):
                return f"`{hit[1]}` merges past the merge guard. Merge with `gh pr merge`, which the guard checks."
            if self.subagent and re.search(r"\bmutation\b", query):
                return "subagents do not change GitHub through GraphQL. Report what you need to the coordinator."
            return None
        if re.fullmatch(r"repos/[^/]+/[^/]+/merges", path):
            return "the merges API merges a branch past the merge guard. Open a pull request; the coordinator merges it."
        ref = re.fullmatch(r"repos/[^/]+/[^/]+/git/refs/heads/(.+)", path)
        prefix = self.config.get("done", {}).get("branch_prefix", "claude/")
        if ref and (method == "PATCH" or (method == "DELETE" and not ref[1].startswith(prefix))):
            return (f"this moves or deletes branch `{ref[1]}` past the merge guard (only slice branches, `{prefix}...`, "
                    "may be deleted over the API). Open a pull request instead.")
        if not self.subagent or method in ("GET", "HEAD"):
            return None
        if any(method == verb and pattern.fullmatch(path) for verb, pattern in SUBAGENT_WRITES):
            return None
        return (f"subagents write to GitHub only to open, edit or comment on their pull request; this is a {method} "
                f"of `{endpoint}`. Read with GET, and report anything else you need to the coordinator.")

    def graphql_query(self, simple, fields: list[str], given: str | None) -> str | None:
        """Every GraphQL text a `gh api graphql` call sends: its fields, and the `query` of an --input JSON
        body, decoded. None when a part comes from stdin, from a file that cannot be read or is not JSON
        (--input), or from a file while the command does anything else (it may write that file first)."""
        parts = []
        alone = all(other is simple or not other.argv or (other.prog in READ_FILTERS and not other.writes)
                    for other in self.simples)
        for raw in [*fields, *([f"=@{given}"] if given is not None else [])]:
            value = raw.partition("=")[2]
            if not value.startswith("@"):
                parts.append(value)
                continue
            if value == "@-" or not alone:
                return None
            try:
                text = (self.cwd / value[1:]).read_text(encoding="utf-8")
                if raw.startswith("=@"):  # the --input body: JSON, whose \u escapes can spell any name
                    body = json.loads(text)
                    text = body.get("query") if isinstance(body, dict) else None
                    if not isinstance(text, str):
                        return None
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                return None
            parts.append(text)
        return "\n".join(parts)

    def api(self, path: str) -> dict | list | None:
        """A GET over the GitHub REST API (`gh api`): GraphQL, which `gh pr` uses, is refused in cloud sessions."""
        code, out = self.run(["gh", "api", path])
        try:
            data = json.loads(out) if code == 0 else None
        except json.JSONDecodeError:
            return None
        return data if isinstance(data, (dict, list)) else None

    def pull_request(self, pr: str, repo: str, base: str) -> dict | None:
        """number, headRefName, headRefOid and state (OPEN, CLOSED or MERGED) of the pull request a merge names:
        a number, a URL, a branch, or "" for the current branch's. None when it cannot be looked up."""
        # as gh reads its argument: an http(s) pull request URL, a number (`#7` too), else a branch name
        if (url := re.match(r"https?://[^/]+/[^/]+/[^/]+/pull/(\d+)(?:[/?#]|$)", pr)):
            pr = url[1]
        if re.fullmatch(r"#?\d+", pr):
            return pull_from_rest(self.api(f"{base}/pulls/{pr.lstrip('#')}"))
        branch = pr or self.merge_branch()
        owner = repo.split("/")[0] if repo else "{owner}"
        return pull_from_rest(self.api(branch_pulls_path(base, owner, branch))) if branch else None

    def merge_branch(self) -> str:
        """The head branch whose pull request a bare `gh pr merge` merges, in gh's order: the branch `@{push}`
        names, else the merge target when push.default is upstream or tracking, else the branch's own name."""
        branch = git_out(["branch", "--show-current"], self.cwd)[1].strip()
        if not branch:
            return ""
        code, push = git_out(["rev-parse", "--symbolic-full-name", "@{push}"], self.cwd)
        if code == 0 and (hit := re.fullmatch(r"refs/remotes/[^/]+/(.+)", push.strip())):
            return hit[1]
        mode = git_out(["config", "push.default"], self.cwd)[1].strip()
        target = git_out(["config", f"branch.{branch}.merge"], self.cwd)[1].strip()
        if mode in ("upstream", "tracking") and target.startswith("refs/heads/"):
            return target.removeprefix("refs/heads/")
        return branch

    def pages(self, path: str, key: str) -> list | None:
        """Every item under `key` of a paged REST answer; None when a page cannot be read or there are
        more than 1000 (not all seen, so not proven)."""
        items: list = []
        for page in range(1, 11):
            data = self.api(f"{path}?per_page=100&page={page}")
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                return None
            items += data[key]
            if len(data[key]) < 100:
                return items
        return None

    def base_problems(self, info: dict, base: str, verified: dict, alone: bool) -> list[str]:
        """Why this head is not proven against the branch the pull request merges into, as GitHub gives it:
        it lacks that branch's current head, or `verified` (the slice's verify, {} when none is required)
        compared it with another branch."""
        into, head = info.get("baseRefName"), info["headRefOid"]
        if not into:
            return ["GitHub's answer names no base branch for this pull request, so what it merges into is unknown"]
        repo = self.api(base)
        default = repo.get("default_branch") if isinstance(repo, dict) else None
        default = default if isinstance(default, str) else ""
        named = "the default branch" if into == default else f"`{into}`, the pull request's base,"
        target = urllib.parse.quote(into)
        if default and into != default:
            # compare by the branch's commit: a bare name could be read as a tag of the same name
            ref = self.api(f"{base}/git/ref/heads/{target}")
            found = ref.get("object") if isinstance(ref, dict) else None
            target = str(found.get("sha") or "") if isinstance(found, dict) else ""
        compare = self.api(f"{base}/compare/{target}...{head}") if default and target else None
        behind = compare.get("behind_by") if isinstance(compare, dict) else None
        if not isinstance(behind, int):
            return [f"could not compare this head with {named} over the GitHub REST API, so it is not "
                    "proven to contain that branch's head"]
        problems = []
        if behind > 0:
            problems.append(f"this head is {behind} commit(s) behind {into}: have the builder merge origin/{into} "
                            "into the branch and push, then re-run `slice verify` at the new head")
        # a verify recorded before records named a base compared with the default branch
        if verified and (against := verified.get("base") or default) != into:
            problems.append(f"verified against `{against}`, but this pull request targets `{into}`: run `slice verify` "
                            f"again, after naming the intended base in the brief (`from origin/{into}`) and re-running "
                            "`slice new <brief> --force`")
        # The base is not pinned as the head is: another part of the command could retarget the pull request
        # into the default branch between this check and the merge.
        if into != default and not alone:
            problems.append(f"a merge into `{into}` must be a command of its own, so nothing in it can change the "
                            "pull request's base after this check")
        return problems

    def ci_problem(self, head: str, merge: dict, base: str) -> str | None:
        """Every check run and commit status on the head: none failing or pending, and at least one that
        succeeded (skipped and neutral do not fail, but a head with only those is not proven passing)."""
        unreadable = "could not read this head's CI over the GitHub REST API, so CI is not proven passing"
        runs = self.pages(f"{base}/commits/{head}/check-runs", "check_runs")
        statuses = self.pages(f"{base}/commits/{head}/status", "statuses")
        if runs is None or statuses is None:
            return unreadable
        checks = [(r.get("name"), "pending" if r.get("status") != "completed" else
                   "pass" if r.get("conclusion") == "success" else
                   "skip" if r.get("conclusion") in ("neutral", "skipped") else "fail")
                  for r in runs if isinstance(r, dict)]
        checks += [(s.get("context"), {"success": "pass", "pending": "pending"}.get(str(s.get("state")), "fail"))
                   for s in statuses if isinstance(s, dict)]
        if not checks:
            if merge.get("allow_no_ci", False):
                return None
            return "no CI checks ran on this head; absent CI is not passing CI (owner: set [merge].allow_no_ci to accept)"
        if failed := [str(name) for name, state in checks if state == "fail"]:
            return "CI is failing: " + " | ".join(failed)[:200]
        if any(state == "pending" for _, state in checks):
            return "CI is still running: wait for every check"
        if not any(state == "pass" for _, state in checks):
            return "every CI check on this head was skipped or neutral; none passed, so CI is not proven passing"
        return None

    def run(self, args: list[str]) -> tuple[int, str]:
        try:
            result = subprocess.run(args, cwd=self.cwd, capture_output=True, text=True, timeout=40, check=False)
        except (OSError, subprocess.TimeoutExpired) as error:
            return 1, str(error)
        return result.returncode, result.stdout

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
            # Grep's glob and path are expanded as globs; a Read path is taken as written
            named = names_secret if tool == "Grep" else is_secret
            # Grep's glob is matched below its path, so where its file is cannot be told
            hit = next((n for n, base in zip(names, (self.start, self.start, None), strict=True)
                        if isinstance(n, str) and named(n, base)), None)
            # a link to a secret file reads the secret
            hit = hit or next((real for n in names[:2] if isinstance(n, str) and n and not GLOB_CHARS.search(n)
                               and is_secret(real := os.path.realpath(self.start / os.path.expanduser(n)))), None)
            if secrets and hit:
                return "secret-read", self.secret_message(hit)
            return None
        if tool != "Bash":
            return None
        command = tool_input.get("command", "")
        if not isinstance(command, str):
            raise TypeError("command is not a string")
        background = bool(tool_input.get("run_in_background"))
        try:
            return (self.bash_verdict(command) or self.attribution_verdict(command) or self.heavy_verdict(command)
                    or self.polling_verdict(command, background) or self.stdin_verdict(command, background))
        except SH.OutOfTime:
            return self.timeout_verdict()

    def heavy_verdict(self, command: str) -> tuple[str, str] | None:
        """A heavy build run without `nonslop heavy`, on Linux, unless machine.toml says `enforce = false`.
        The setting is the machine owner's, so nothing in the project turns it off, and the deny does not
        name it: an agent told how to turn a gate off tends to."""
        if not sys.platform.startswith("linux") or not machine.enforced():
            return None
        # the parser reads `command -v gradle` as `gradle`; `type gradle` is the same lookup, and runs nothing
        lookups = machine.LOOKUP_COMMAND.sub("type", command)
        simples = SH.commands(lookups, self.deadline)[0]
        # what `find -exec` runs, a `sh -c` script included
        simples += [s for simple in list(simples) for run in machine.find_runs(simple.argv)
                    for s in SH.commands(shlex.join(run), self.deadline)[0]]
        # only names: the parsed argv has lost the shell's expansions, so it is no command to copy
        names = dict.fromkeys(machine.build_name(simple.argv) for simple in simples if machine.heavy_kind(simple.argv))
        if not names:
            return None
        listed = ", ".join(f"`{name}`" for name in names)
        # a subagent may run nonslop only as the first word of a command, so it wraps the whole command
        how = ("Put `nonslop heavy -- ` at the very start of the command, before any timeout/sudo/env/nice wrapper, "
               "and keep the rest exactly as written (e.g. `nonslop heavy -- timeout 600 ./gradlew test`); write a "
               "leading `FOO=1` as `env FOO=1` and drop a leading `exec`; values the guard refuses in a nonslop call "
               "($VAR, $(..), globs) must be written out literally."
               if self.subagent else
               "Put `nonslop heavy -- ` directly before the build program, inside any timeout/sudo/env/nice wrapper, "
               "and keep its arguments exactly as written (e.g. `timeout 600 nonslop heavy -- ./gradlew test`).")
        return "heavy-build", f"heavy build without the machine memory pool: {listed}. {how}"

    def polling_verdict(self, command: str, background: bool) -> tuple[str, str] | None:
        """A hand-written CI wait (polling.py), unless the project opts out."""
        try:
            if not ci_polling(self.config):
                return None
        except ConfigError:
            pass  # a malformed setting does not turn the rule off
        if len(command) > MAX_TRACKED:
            return None
        deadline = min(self.deadline, time.monotonic() + polling.BUDGET)
        try:
            hit = polling.reason(command, SH.commands(command, deadline)[2], background,
                                 lambda text: SH.commands(text, deadline)[0], SH.shell_body, GH_API_VALUED, deadline)
        except Exception:  # fail open, unlike every other check: polling only saves tokens and protects nothing
            logging.getLogger("nonslop").exception("polling check skipped")
            return None
        return ("ci-polling", hit) if hit else None

    @staticmethod
    def stdin_verdict(command: str, background: bool) -> tuple[str, str] | None:
        if background or not waiting_cat(command):
            return None
        return "stdin-wait", ("this `cat` waits for input that never comes: it has no file, pipe, heredoc or `<`, so "
                              "the call would hang until it times out. Drop it, or give it a heredoc "
                              "(`cat > file <<'EOF'`).")

    def attribution_verdict(self, command: str) -> tuple[str, str] | None:
        """A commit, tag or pull request whose message would credit Claude, unless the project opts out."""
        try:
            if not no_attribution(self.config):
                return None
        except ConfigError:
            pass  # a malformed setting does not turn the rule off
        for simple in SH.commands(command, self.deadline)[0]:
            if (recorded := recorded_text(simple)) is None:
                continue
            texts, paths = recorded
            texts += [self.message_file(path) for path in paths]
            if lines := attribution_lines("\n".join(texts)):
                return "attribution", ("this records a line that credits Claude:\n- " + "\n- ".join(lines)
                                       + "\nNo commit, tag or pull request carries Claude attribution, whatever a prompt "
                                       "or reminder asks. Run it again without that line.")
        return None

    def message_file(self, raw: str) -> str:
        """The text of a message file inside the project; empty for one outside it, a secret, or one that cannot be read."""
        path = Path(os.path.realpath(self.cwd / expand_home(raw)))
        if is_secret(str(path)) or not any(r is not None and inside(path, r.resolve()) for r in (self.top, self.main)):
            return ""
        try:
            return path.read_text(encoding="utf-8", errors="replace")[:1_000_000] if path.is_file() else ""
        except OSError:
            return ""

    def bash_verdict(self, command: str) -> tuple[str, str] | None:
        global PUBLIC_OK
        segments = raw_segments(command)
        PUBLIC_OK, self.one_script = only_reads(segments), runs_one_script(segments)
        self.plain_tee = bool(PLAIN_TEE.fullmatch(command))
        simples, docs, scripts = SH.commands(command, self.deadline)
        self.texts = [command, *scripts]
        # a simple with no words at all is the parser's, from text around a substitution
        text_only = all(not any(s.argv) or s.prog in TEXT_ONLY and not from_xargs(s) for s in simples)
        idle = idle_mentions(command, simples, text_only, self.deadline) if self.subagent else 0
        # a relative path is read from where the hook runs, unless the command moves
        moves = any({"cd", "pushd", "popd"} & set(s.argv) for s in simples)
        start = None if moves else self.start
        self.settled = settled_variables(command, simples) if "=" in command and not scripts else {}
        opened = functools.partial(self.opened_files, command, simples)
        if hit := (self.heredoc_secret(docs, text_only, start if self.one_script else None, opened)
                   or (not text_only and self.heredoc_write(docs, opened))):
            return hit
        self.literal = quoted_globs(self.texts)
        if self.config.get("guard", {}).get("secret_read", True) and (
                hit := assigned_secret(self.texts, start) or substituted_secret(self.texts)):
            return "secret-read", self.secret_message(hit)
        if self.subagent and (word := hidden_nonslop(command, idle)) and not (
                data_only(command) or "slice" not in dequoted(command) and runs_only_known(command, simples)):
            return "slice-guard", (f"`{word}` is not a plain nonslop call. Run nonslop as its own plain command (`nonslop status`, "
                                   "`python3 cli/nonslop slice verify claude/x`) with literal words: not through "
                                   "xargs, a shell, `eval`, a substitution, a variable or another program, and not "
                                   "named in its words except to search for it (`grep -rn nonslop scripts/`).")
        if self.git_config_env(self.texts, simples):
            return "destructive-git", ("GIT_CONFIG_* variables can make git push to the default branch or run an alias. Run the git "
                                       "command with no GIT_CONFIG_* set; put lasting settings in the repo's config in a call of their own.")
        if (not self.subagent and self.config.get("merge", {}).get("guard", True) is not False
                and any(self.merged_pr(s) is not None for s in simples)
                and any(records_slice(s) for s in simples)):
            return "merge-guard", ("run `gh pr merge` as its own call, after the review/verify is recorded. "
                                   "In one call the merge is checked before the rest of the call has run.")
        if len(command) > MAX_TRACKED:
            return self.judge_all(simples, [Place(self.start)])
        places = self.places(simples)
        chained = self.chained(command)
        if places is None or chained is None:
            return self.timeout_verdict()
        ran: dict[str, list[Place]] = {}
        if not GIT_ELSEWHERE.search(command):
            self.walk(command, Place(self.start), ran)
        return self.judge_all(simples, places, chained, ran)

    def git_config_env(self, texts: list[str], everything: list) -> bool:
        """A command that may set GIT_CONFIG_* and runs a git call those variables could turn into a push to
        the default branch: a push, or a name that is not a git builtin (an alias). For a subagent, any git
        call beside a word that sets a variable."""
        bare = [re.sub(r"['\"\\]", "", text) for text in texts]
        if not any("GIT_CONFIG" in text for text in bare):
            return False
        calls = [call for s in everything if (call := SH.git_call(s)) is not None]
        builtins = git_builtins()
        if any(call.sub in ("push", "send-pack", "http-push") or call.sub not in builtins
               or (call.sub == "subtree" and "push" in call.args) for call in calls):
            return True
        return self.subagent and bool(calls) and any(SETS_VARIABLE.search(text) for text in bare)

    def opened_files(self, command: str, simples: list, body: str, quoted: bool) -> list[tuple[str, bool]] | None:
        """The files the heredoc `body` opens, each with whether it may change it, when that can be told: none
        for text stored in a file nothing else uses, and those a text_program spells (literal_paths), in a
        command that runs nothing it wrote. Any other name in the body is then only text."""
        if re.search(r"\\\n|\$\(|`", without_bodies(command)) or not quoted and re.search(r"\$\(|`", body):
            return None
        if not runs_text(simples) and stored_text(body, simples, self.deadline):
            return []
        if not quoted or not runs_only_known(command, simples) or (tree := text_program(body)) is None:
            return None
        return literal_paths(tree)

    def heredoc_secret(self, docs: list[tuple[str, bool]], text_only: bool, base: Path | None,
                       opened: Callable) -> tuple[str, str] | None:
        """A heredoc body that names a secret file, in a command where something may read it: an
        interpreter or shell, or any program not known to only pass text on. An unquoted body that
        runs substitutions is read by the shell itself. Where the files a body opens can be told
        (opened_files), only those count."""
        if not self.config.get("guard", {}).get("secret_read", True):
            return None
        for body, quoted in docs:
            hit = body_secret(body, base)
            if hit and (not text_only or (not quoted and ("$(" in body or "`" in body))):
                files = opened(body, quoted)
                if files is not None:
                    hit = next((name for name, _ in files if is_secret(name)), None)
                if hit:
                    return "secret-read", self.secret_message(hit)
        return None

    def heredoc_write(self, docs: list[tuple[str, bool]], opened: Callable) -> tuple[str, str] | None:
        """A heredoc body with code that writes, naming a path no edit may touch (nonslop's state). Where the
        files it opens can be told (opened_files), only those it may change count."""
        for body, quoted in docs:
            if not slop.CODE_WRITES.search(body):
                continue
            names = [name for name in re.findall(r"[\w./@~${}-]+", body) if "/" in name]
            if hit := next(filter(self.path_reason, names), None):
                files = opened(body, quoted)
                if files is not None:
                    hit = next((name for name, writes in files if writes and self.path_reason(name)), None)
                if hit:
                    return "path-guard", self.path_reason(hit)
        return None

    @staticmethod
    def timeout_verdict() -> tuple[str, str]:
        return "guard-timeout", ("this command took too long to check, or nests too deeply, so it was not checked. "
                                 "Split it into smaller calls.")

    def places(self, simples: list) -> list[Place] | None:
        """Where a part of the command may run: the start, and each place a cd, pushd, `git switch` or
        `git checkout` in it leads to, each resolved from the one before. Whether a move ran, and
        before which part, is not trusted, so every part is judged in every place (except the parts of
        a leading `&&` chain, see chained); a target that cannot be resolved adds nothing. None when
        the time budget ran out."""
        here = Place(self.start)
        found = {here: None}
        for i, simple in enumerate(simples):
            if time.monotonic() > self.deadline:
                return None
            call = SH.git_call(simple)
            if simple.prog in ("cd", "pushd"):
                here = change_dir(simple, here) or here
            elif call and call.sub in ("switch", "checkout"):
                here = self.switch(call, here)
            found[here] = None
            if here.unknown:
                self.unknown_from.setdefault(here, i)
        return list(found)

    def chained(self, command: str) -> dict[str, Place | None] | None:
        """Where each part of the command's leading `&&` chain runs, by repr of its simple command
        (None for one that is in the chain twice). `a && b` runs b only after a succeeded, so after a
        `cd`/`pushd` to a directory that exists, or a `git switch`/`git checkout`, the parts that
        follow run there and nowhere else. The chain ends at the first other operator (`;`, `||`, `|`,
        `&`, a newline, a subshell), a shell word, an assignment, a builtin that changes the shell's
        state, or a move whose target cannot be told; what comes after is judged in every place (see
        places). None when the time budget ran out."""
        tokens, _ = SH._lex(command)
        here, out, segment = Place(self.start), {}, []
        for kind, text in tokens + [("o", "")]:
            if kind == "w" or text not in SH.SEPARATORS | {""}:
                segment.append((kind, text))
                continue
            if time.monotonic() > self.deadline:
                return None
            first = segment[0][1] if segment and segment[0][0] == "w" else ""  # `<x cd ...` hides the program
            if not first or first in SH.KEYWORDS | SH.HEADS or SH.ASSIGN.match(first) or re.search(r"[$`]", first):
                break
            parsed = SH.parse(" ".join(shlex.quote(t) if k == "w" else t for k, t in segment))
            if not parsed or parsed[0].prog != first.rsplit("/", 1)[-1] or redirected(parsed[0]):
                break  # a wrapper (`env -C`, `sudo -D`) or a call pointed at another repository
            key = repr(parsed[0])
            out[key] = None if key in out else here
            here = self.chain_step(first, parsed[0], here)
            if here is None or text != "&&":
                break
            segment = []
        return out

    def chain_step(self, first: str, simple, here: Place) -> Place | None:
        """Where a `&&` chain stands after `simple` ran in `here`; None when it cannot be followed."""
        if first in ("cd", "pushd"):
            if any(a.startswith("-") for a in simple.argv[1:]):
                return None  # `-P`, `-n`, `--`, `-`: options the walk does not follow
            moved = change_dir(simple, here)
            if moved is None or moved.unknown or not moved.cwd.is_dir():
                return None
            target = simple.argv[1]
            if os.environ.get("CDPATH") and not os.path.isabs(target) and target.split("/")[0] not in (".", ".."):
                return None  # an inherited CDPATH may send a relative cd elsewhere
            if os.path.realpath(here.cwd / expand_home(target)) != str(moved.cwd):
                return None  # through a symlink: git runs in the physical directory, not this one
            return moved
        if first in SHELL_STATE:
            return None
        call = SH.git_call(simple)
        return self.switch(call, here) if call and call.sub in ("switch", "checkout") else here

    def walk(self, command: str, here: Place | None, ran: dict[str, list[Place]], depth: int = 0) -> None:
        """Adds to `ran` where each part of `command` runs, by repr of its simple command, followed through
        `;`, `&&`, `||`, pipes, subshells and `bash -c`. A part is left out after a move that may not have
        happened or whose target cannot be told. The rules that need the true place use it (`self.sure`);
        the others judge a part in every place (see places)."""
        outer, before, branches = [], "", False
        skipped = False  # a move after `&&` may not have happened, once the `&&` list ends
        for segment, text in segments(SH._lex(command)[0]):
            if time.monotonic() > self.deadline or depth > SH.MAX_DEPTH:
                return
            if segment and (segment[0][1] == "function" or before == ")" and segment[0][1] == "{"):
                ran.clear()  # a function runs where it is called
                return
            segment, compound = without_keywords(segment)
            branches = branches or compound
            parsed = SH.parse(" ".join(shlex.quote(t) if k == "w" else t for k, t in segment))
            if parsed and here:
                start = here
                here = self.walk_step(parsed[0], [t for _, t in segment], here, ran, depth,
                                      branches or before in ("||", "|", "|&") or text in ("|", "|&", "&"))
                skipped = skipped or before == "&&" and here != start
            if text == "(":
                outer.append((here, skipped))
            elif text == ")" and outer:
                here, skipped = outer.pop()
            elif text != "&&" and skipped:
                here, skipped = None, False
            before = text

    def walk_step(self, simple, words: list[str], here: Place, ran: dict, depth: int, doubtful: bool) -> Place | None:
        """Records that `simple` runs in `here`; where the shell stands after it, None when that is unsure."""
        wrapper = itertools.takewhile(lambda w: w.rsplit("/", 1)[-1] != simple.prog, words)
        if any(w.startswith(("-C", "-D", "--chdir")) for w in wrapper):
            return here  # `env -C <dir>`: it runs elsewhere
        ran.setdefault(repr(simple), []).append(here)
        if (body := SH.shell_body(simple)) is not None:
            self.walk(body, here, ran, depth + 1)
        if simple.prog in ("cd", "pushd"):
            moved = None if doubtful else change_dir(simple, here)
            return moved if moved and not moved.unknown and moved.cwd.is_dir() else None
        call = SH.git_call(simple)
        if call and call.sub in ("switch", "checkout"):
            return self.switch(call, here)
        return None if simple.prog in ("eval", "popd") else here

    def judge_all(self, simples: list, places: list[Place], chained: dict[str, Place | None] | None = None,
                  ran: dict[str, list[Place]] | None = None) -> tuple[str, str] | None:
        self.simples = simples
        # after a move to a place that cannot be told, a relative path is not looked at on disk
        self.lost = any(s.prog == "popd" or (s.prog in ("cd", "pushd") and change_dir(s, Place(self.start)) is None)
                        for s in simples)
        self.final = places[-1].cwd if places else self.start
        self.config_writes = [simple for simple in simples if config_write(simple)]
        counts = Counter(repr(simple) for simple in simples)
        for index, simple in enumerate(simples):
            key = repr(simple)
            only = (chained or {}).get(key) if counts[key] == 1 else None
            for place in [only] if only else places:
                if place.unknown and index < self.unknown_from.get(place, 0):
                    continue  # it ran before the cd to a variable, where the hook can tell
                if time.monotonic() > self.deadline:
                    return self.timeout_verdict()
                known = (ran or {}).get(key, [])
                self.index, self.sure, self.placed = index, place in known, bool(known)
                if hit := self.judge_at(simple, place):
                    return hit[0], hit[1] + (self.hint(simple, places)
                                             if not only and not self.sure and place is places[0] else "")
        return None

    def judge_at(self, simple, place: Place) -> tuple[str, str] | None:
        self.cwd, self.switched, self.unknown, self.tail = place.cwd, dict(place.switched), place.unknown, place.tail
        return self.judge(simple)

    def hint(self, simple, places: list[Place]) -> str:
        """For a git call refused in the start place (the caller has just seen that) that a `cd` in the
        command would have allowed: the way to run it there that the guard can see."""
        call = SH.git_call(simple)
        if call is None:
            return ""
        for place in places[1:]:
            if place.cwd != self.start and time.monotonic() < self.deadline and self.judge_at(simple, place) is None:
                target = Path(os.path.normpath(place.cwd / call.directory)) if call.directory else place.cwd
                return (f"\na `cd` earlier in this command is not trusted: run "
                        f"`git -C {shlex.quote(str(target))} {call.sub}` as its own call.")
        return ""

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
        if self.subagent and simple.prog == "gh" and simple.argv[1:2] == ["alias"] and simple.argv[2:3] != ["list"]:
            return "github-write", ("a gh alias can hide a merge or a write behind another name; subagents do not "
                                    "change gh aliases. Run the gh command itself.")
        if simple.prog == "gh" and simple.argv[1:2] == ["api"] and (reason := self.gh_api_reason(simple)):
            return "github-write", reason
        # a builder that wrote its own slice record could list any gate file, or record its own review
        if self.subagent and slice_subcommand(simple) not in (None, "", "verify", "show"):
            return "slice-guard", ("`nonslop slice new`, `review` and `close` are the coordinator's. Subagents "
                                   "may run `slice verify` and `slice show`; report DONE or BLOCKED.")
        call = SH.git_call(simple)
        if call and (reason := self.git_reason(call, simple)):
            return "destructive-git", reason
        for raw in self.removed(simple):
            trees = worktrees_under(raw, self.cwd)
            if simple.prog == "find":  # deleting files in the worktree it runs in does not remove that worktree
                trees = [t for t in trees if not inside(self.cwd.resolve(), t)]
            if reason := self.worktree_removal_reason([str(t) for t in trees], self.cwd):
                return "destructive-git", reason
        if reason := self.hidden_removal_reason(simple):
            return "destructive-git", reason
        if reason := self.records_removal_reason(simple):
            return "path-guard", reason
        if reason := self.symlink_reason(simple):
            return "symlink-guard", reason
        for target in slop.write_targets(simple, SH) + target_dirs(simple):
            if reason := self.path_reason(target):
                return "path-guard", reason
        if secrets and (reason := self.secret_reason(simple, call)):
            return "secret-read", reason
        return None

    def secret_reason(self, simple, call) -> str | None:
        """Why `simple` (its git call `call`, if any) would put a secret into the conversation."""
        base = None if self.unknown or self.lost else self.cwd
        hit = None if self.plain_tee else reader_secret(simple, self.literal, base)
        if hit := hit or revision_secret(call):
            return self.secret_message(hit)
        if call and call.sub == "diff" and "--no-index" in call.args and (
                hit := next((a for a in call.args if not a.startswith("-") and names_secret(a)), None)):
            return self.secret_message(hit)
        # `exec 3>>.env` keeps the file open for the commands after it; the parser drops the `exec`
        if not simple.argv and any("exec" in text for text in self.texts) and (
                hit := next(filter(names_secret, simple.writes), None)):
            return self.secret_message(hit)
        if simple.prog == "gh" and simple.argv[1:2] == ["auth"] and (
                simple.argv[2:3] == ["token"] or {"-t", "--show-token"} & set(simple.argv[3:])):
            return ("`gh auth token` and `gh auth status --show-token` print the GitHub token, a secret; it must not "
                    "enter the conversation. `gh auth status` shows who is logged in without it.")
        if reason := self.recursive_reason(simple):
            return reason
        if (INTERPRETER.fullmatch(simple.prog) or SH.shell_argv(simple)) and (
                hit := interpreter_secret(simple.argv[1:], base if self.one_script else None)):
            return self.secret_message(hit)
        return None

    def recursive_reason(self, simple) -> str | None:
        """A recursive search over a directory that holds a secret file it does not leave out. rg and ag
        skip a file the repository ignores, unless told not to."""
        if simple.prog not in GREPS and simple.prog not in ("rg", "ag"):
            return None
        if self.piped is None:  # lexed once per call, only when it holds a search
            self.piped = piped_argvs(self.texts)
            self.searches = Counter(tuple(s.argv) for s in self.simples)
        # the same words run twice, once fed and once not, may search `.` the second time
        words = tuple(simple.argv)
        search = recursive_search(simple, self.cwd, 0 < self.piped[words] >= self.searches[words])
        if search is None:
            return None
        tops, flag = search
        letters = NO_IGNORE_LETTERS.get(simple.prog, set())
        ignores = simple.prog not in GREPS and not any(NO_IGNORE.fullmatch(word) or letters & short_flags(word, simple.prog)
                                                      for word, _, _ in search_words(simple.argv)[1])
        for top in tops:
            base = self.cwd / os.path.expanduser(top)
            for path in secrets_below(base):
                relative = os.path.relpath(path, base)
                if search_skips(simple, path.name, relative):
                    continue
                if ignores and self.run(["git", "-C", str(path.parent), "check-ignore", "-q", path.name])[0] == 0:
                    continue
                shown = os.path.normpath(os.path.join(top, relative))
                where = f"`{top}`" if top else "a computed path"  # a word made only by a substitution
                return (f"`{simple.prog}` searches {where} recursively and would read `{shown}`, which holds secrets. "
                        f"Add `{flag.format(path.name)}`, or name only the directories you mean to search.")
        return None

    @staticmethod
    def secret_message(name: str) -> str:
        return (f"`{name}` holds secrets; its contents must not enter the conversation. "
                "Read the `.example` file for the variable names, or, if you are a subagent, report BLOCKED to the coordinator; the coordinator notes it under its open items and continues with other work.")


def deny(reason: str) -> None:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": f"nonslop: {reason}",
    }}))


def main() -> int:
    hook_input = read_hook_input()
    loaded = None
    try:
        start = start_dir(hook_input)
        try:
            loaded = load_config(start)
        except ConfigError as error:
            if reason := unchecked_reason(hook_input, start, error, EDIT_TOOLS):
                deny(reason)
            return 0
        if loaded is None:
            if reason := unchecked_reason(hook_input, start, None, EDIT_TOOLS):
                deny(reason)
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
                 "Do not retry it in another form; a subagent reports BLOCKED to the coordinator; the coordinator notes it under its open items and continues with other work.")
        return 0
    if hit is None:
        for merge in guard.merges.values():  # each merge let through: what it was checked for at which head
            append(*loaded, "merge-guard", {"session": hook_input.get("session_id", ""), "agent": hook_input.get("agent_id", ""),
                                            "decision": "allow", "rule": "merge-guard", "tool": hook_input.get("tool_name", ""),
                                            **merge})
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
