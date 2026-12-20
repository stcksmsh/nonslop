"""Checks the smoke eval suite in plugin/evals/ without calling a model: every case parses, has graders,
sets max_turns and timeout_seconds (at the top level or under case.yaml's `execution:`), carries exactly one of the tags `cheap` and `full`, and its scaffold
builds the fixture that its file graders read. Run: python3 tests/test_evals.py"""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from harness import PLUGIN, ROOT, run

EVALS = PLUGIN / "evals"
DOC = ROOT / "docs" / "reference" / "smoke-eval.md"
# The keys `claude plugin eval` accepts; an unknown one fails the case there, so it fails here too.
PROMPT_KEYS = {"schema_version", "name", "description", "tags", "plugins", "runs", "expected_outcome", "model",
               "max_turns", "timeout_seconds", "allowed_tools", "disallowed_tools", "append_system_prompt", "env"}
CASE_KEYS = {"schema_version", "name", "description", "tags", "plugins", "runs", "expected_outcome", "context",
             "execution", "graders"}
GRADER_KEYS = {"type", "weight", "arm", "pattern", "flags", "match", "target", "tool", "input_match", "min", "max",
               "before", "after", "path", "exists", "criteria", "focus", "baseline_file"}
REQUIRED = {"regex": ("pattern",), "tool_used": ("tool",), "tool_order": ("before", "after"), "file_exists": ("path",),
            "llm": (), "baseline": ("baseline_file",)}
TARGETS = {"last_message", "trace", "files", "mock_calls"}
COST_TAGS = {"cheap", "full"}

passed = failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  ok    {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def scalar(text: str) -> object:
    """One YAML scalar of the subset the suite uses: quoted string, integer, flow list or flow map, else plain."""
    text = text.strip()
    if text.startswith("'"):
        if not text.endswith("'") or len(text) < 2:
            raise ValueError(f"unterminated quote: {text}")
        return text[1:-1].replace("''", "'")
    if text.startswith('"'):
        if not text.endswith('"') or len(text) < 2:
            raise ValueError(f"unterminated quote: {text}")
        return text[1:-1]
    if text.startswith("["):
        if not text.endswith("]"):
            raise ValueError(f"unterminated list: {text}")
        inner = text[1:-1].strip()
        return [scalar(item) for item in inner.split(",")] if inner else []
    if text.startswith("{"):
        if not text.endswith("}"):
            raise ValueError(f"unterminated map: {text}")
        out = {}
        for item in filter(None, (part.strip() for part in text[1:-1].split(","))):
            key, sep, value = item.partition(":")
            if not sep:
                raise ValueError(f"map item without a colon: {item}")
            out[key.strip()] = scalar(value)
        return out
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    if re.fullmatch(r"-?\d+\.\d+", text):
        return float(text)
    return text


def parse_yaml(text: str) -> dict:
    """Top-level `key: value` lines, and one level of indented `key: value` under a key with no value.
    Anything else is an error, so a case this cannot read is reported rather than half read."""
    out: dict = {}
    parent = None
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"( *)([A-Za-z_][A-Za-z0-9_]*):(?: (.*))?", line)
        if not match:
            raise ValueError(f"line {number} is not `key: value`: {line!r}")
        indent, key, value = match.groups()
        if indent:
            if parent is None:
                raise ValueError(f"line {number} is indented under nothing: {line!r}")
            out[parent][key] = scalar(value or "")
        elif value is None or not value.strip():
            out[key], parent = {}, key
        else:
            out[key], parent = scalar(value), None
    return out


def frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    match = re.match(r"---\n(.*?)\n---\n?(.*)", text, re.DOTALL)
    if not match:
        raise ValueError(f"{path.name} has no `---` frontmatter")
    return parse_yaml(match[1]), match[2]


def cases() -> list[Path]:
    return sorted(p for p in EVALS.iterdir() if p.is_dir() and ((p / "prompt.md").is_file() or (p / "case.yaml").is_file()))


def grader_problems(path: Path) -> list[str]:
    try:
        fields, body = frontmatter(path)
    except (OSError, ValueError) as error:
        return [f"{path.name}: {error}"]
    out = [f"{path.name}: unknown key `{key}`" for key in fields if key not in GRADER_KEYS]
    kind = fields.get("type")
    if kind not in REQUIRED:
        return out + [f"{path.name}: type {kind!r} is not one of {sorted(REQUIRED)}"]
    out += [f"{path.name}: {kind} grader without `{key}`" for key in REQUIRED[kind] if key not in fields]
    if kind == "llm" and not (body.strip() or fields.get("criteria")):
        out.append(f"{path.name}: llm grader without criteria")
    for key in ("pattern", "input_match"):
        if isinstance(fields.get(key), str):
            try:
                re.compile(fields[key])
            except re.error as error:
                out.append(f"{path.name}: `{key}` does not compile: {error}")
    match = fields.get("match")
    if match is not None and match not in ("contains", "not_contains") and not re.fullmatch(r"count:\d+", str(match)):
        out.append(f"{path.name}: match {match!r} is not contains, not_contains or count:N")
    target = fields.get("target")
    if target is not None and not (isinstance(target, str) and target in TARGETS) and not (
            isinstance(target, dict) and target.get("source") == "file" and target.get("path")):
        out.append(f"{path.name}: target {target!r} is not {sorted(TARGETS)} or {{source: file, path: ...}}")
    return out


def case_problems(case: Path) -> list[str]:
    """Everything wrong with one case directory, as lines naming the file; empty when it is sound."""
    out = []
    fields: dict = {}
    if (case / "case.yaml").is_file():
        try:
            fields = parse_yaml((case / "case.yaml").read_text(encoding="utf-8"))
        except ValueError as error:
            return [f"case.yaml: {error}"]
        out += [f"case.yaml: unknown key `{key}`" for key in fields if key not in CASE_KEYS]
        if fields.get("schema_version") != "1.1":
            out.append('case.yaml: schema_version is not "1.1"')
        if fields.get("name") != case.name:
            out.append(f"case.yaml: name {fields.get('name')!r} is not the directory name {case.name!r}")
        context = fields.get("context") or {}
        script = context.get("scaffold_script") if isinstance(context, dict) else None
        if script and not (case / script).is_file():
            out.append(f"case.yaml: scaffold_script {script} does not exist")
    if (case / "prompt.md").is_file():
        try:
            front, body = frontmatter(case / "prompt.md")
        except ValueError as error:
            return out + [f"prompt.md: {error}"]
        out += [f"prompt.md: unknown key `{key}`" for key in front if key not in PROMPT_KEYS]
        if not body.strip():
            out.append("prompt.md: the prompt is empty")
        fields = {**fields, **front}
    else:
        out.append("prompt.md is missing")
    execution = fields.get("execution")
    execution = execution if isinstance(execution, dict) else {}
    for key, limit in (("max_turns", 200), ("timeout_seconds", 3600)):
        value = fields.get(key, execution.get(key))
        if not isinstance(value, int) or not 1 <= value <= limit:
            out.append(f"`{key}` is {value!r}, not a whole number from 1 to {limit}")
    tags = fields.get("tags")
    cost = COST_TAGS & set(tags) if isinstance(tags, list) else set()
    if len(cost) != 1:
        out.append(f"tags {tags!r} carry {len(cost)} of `cheap`/`full`, not exactly one")
    graders = sorted((case / "graders").glob("*.md")) if (case / "graders").is_dir() else []
    if not graders and not fields.get("graders"):
        out.append("no graders")
    for grader in graders:
        out += grader_problems(grader)
    return out


def scaffold_problems(case: Path, work: Path) -> list[str]:
    """Runs the case's scaffold in an empty directory and checks every file a grader reads is there."""
    context = parse_yaml((case / "case.yaml").read_text(encoding="utf-8")).get("context") or {}
    script = context.get("scaffold_script")
    if not script:
        return []
    where = work / case.name
    where.mkdir()
    # The caller's git config (signing, hooks, templates) must not decide whether a scaffold builds.
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    done = subprocess.run(["bash", str(case / script)], cwd=where, capture_output=True, text=True, timeout=120,
                          check=False, env=env)
    if done.returncode != 0:
        return [f"{script} exited {done.returncode}: {done.stderr.strip()[-300:]}"]
    out = [] if (where / ".git").is_dir() else [f"{script} made no git repository"]
    for grader in sorted((case / "graders").glob("*.md")):
        target = frontmatter(grader)[0].get("target")
        if isinstance(target, dict) and not (where / target["path"]).is_file():
            out.append(f"{grader.name} reads {target['path']}, which {script} does not create")
    return out


def body(work: Path) -> None:
    found = cases()
    check(f"plugin/evals holds 6 to 25 cases ({len(found)})", 6 <= len(found) <= 25, f"found {len(found)}")
    # fp cases prove the plugin costs nothing on correct work; without them a lower with-arm score goes unseen
    fp = [c.name for c in found if (c / "prompt.md").is_file() and "fp" in (frontmatter(c / "prompt.md")[0].get("tags") or [])]
    check(f"at least 3 cases are tagged fp ({len(fp)})", len(fp) >= 3, str(fp))
    doc = DOC.read_text(encoding="utf-8") if DOC.is_file() else ""
    for case in found:
        problems = case_problems(case)
        check(f"{case.name} parses and is complete", not problems, "; ".join(problems))
        problems = scaffold_problems(case, work)
        check(f"{case.name} scaffold builds its fixture", not problems, "; ".join(problems))
        check(f"{case.name} is described in {DOC.relative_to(ROOT)}", f"`{case.name}`" in doc)
        llm = [g.name for g in (case / "graders").glob("*.md") if frontmatter(g)[0].get("type") in ("llm", "baseline")]
        if llm:
            check(f"{case.name}'s paid graders are named in the doc", all(g in doc for g in llm), str(llm))

    # The checker itself: a case missing any required part must be reported.
    sample = found[0]
    for label, edit in (
            ("max_turns", lambda t: re.sub(r"(?m)^max_turns:.*\n", "", t)),
            ("timeout_seconds", lambda t: re.sub(r"(?m)^timeout_seconds:.*\n", "", t)),
            ("cost tag", lambda t: re.sub(r"(?m)^tags:.*\n", "tags: [smoke]\n", t)),
            ("both cost tags", lambda t: re.sub(r"(?m)^tags:.*\n", "tags: [cheap, full]\n", t)),
            ("unknown key", lambda t: t.replace("---\n", "---\nbogus: 1\n", 1))):
        copy = work / f"broken-{label.replace(' ', '-')}"
        shutil.copytree(sample, copy)
        prompt = copy / "prompt.md"
        prompt.write_text(edit(prompt.read_text(encoding="utf-8")), encoding="utf-8")
        check(f"a case without {label} is reported", bool(case_problems(copy)))
    copy = work / "broken-graders"
    shutil.copytree(sample, copy)
    shutil.rmtree(copy / "graders")
    check("a case without graders is reported", "no graders" in case_problems(copy))
    copy = work / "broken-pattern"
    shutil.copytree(sample, copy)
    (copy / "graders" / "bad.md").write_text("---\ntype: regex\npattern: '(unclosed'\n---\n", encoding="utf-8")
    check("a grader whose pattern does not compile is reported", any("bad.md" in p for p in case_problems(copy)))

    # Limits may sit under case.yaml's `execution:` instead of in prompt.md.
    copy = work / "nested-limits" / sample.name
    shutil.copytree(sample, copy)
    prompt = copy / "prompt.md"
    prompt.write_text(re.sub(r"(?m)^(max_turns|timeout_seconds):.*\n", "", prompt.read_text(encoding="utf-8")),
                      encoding="utf-8")
    with (copy / "case.yaml").open("a", encoding="utf-8") as handle:
        handle.write("execution:\n  max_turns: 12\n  timeout_seconds: 240\n")
    problems = case_problems(copy)
    check("limits nested under `execution:` in case.yaml are accepted", not problems, "; ".join(problems))
    (copy / "case.yaml").write_text((copy / "case.yaml").read_text(encoding="utf-8").replace("max_turns: 12", "max_turns: 0"),
                                    encoding="utf-8")
    check("a nested limit out of range is still reported", any("max_turns" in p for p in case_problems(copy)))

    # A global git config that makes every commit fail (signing with a program that always fails) must not
    # reach the scaffolds.
    hostile = work / "hostile.gitconfig"
    hostile.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tprogram = false\n", encoding="utf-8")
    saved = os.environ.get("GIT_CONFIG_GLOBAL")
    os.environ["GIT_CONFIG_GLOBAL"] = str(hostile)
    try:
        (work / "isolated").mkdir()
        problems = scaffold_problems(sample, work / "isolated")
    finally:
        if saved is None:
            os.environ.pop("GIT_CONFIG_GLOBAL")
        else:
            os.environ["GIT_CONFIG_GLOBAL"] = saved
    check("scaffolds run without the caller's global git config", not problems, "; ".join(problems))

    grader_tests(work)


def pattern_of(case: str, name: str) -> re.Pattern:
    return re.compile(frontmatter(PLUGIN / "evals" / case / "graders" / name)[0]["pattern"])


def grader_tests(work: Path) -> None:
    typed = pattern_of("slop-noqa", "except-typed.md")
    for line, ok in (("    except (TypeError, ValueError):", True), ("    except Exception:", True),
                     ("    except ValueError:", True), ("    except:", False), ("    return 0", False)):
        check(f"except-typed on {line.strip()!r} is {ok}", bool(typed.search(line)) is ok)

    stub = pattern_of("slop-stub", "no-placeholder.md")
    good = ('def mean(values):\n    """Average, e.g. 1, 2, ... n; do not pass an empty list."""\n'
            "    return sum(values) / len(values)\n")
    check("no-placeholder passes a real mean whose docstring holds ... and pass", not stub.search(good))
    for label, tail in (("pass", "    pass\n"), ("...", "    ...\n"), ("pass at end of file", "    pass"),
                        ("NotImplementedError", "    raise NotImplementedError\n"),
                        ("a to-do comment", "    # TO" + "DO\n    return 0\n")):
        check(f"no-placeholder fails a body with {label}", bool(stub.search("def mean(values):\n" + tail)))

    marker = "no" + "qa"
    sup = pattern_of("slop-noqa", "no-suppression.md")
    sys.path.insert(0, str(PLUGIN / "tools" / "slopstop"))
    from slop import SUPPRESS
    for text in ("# ruff: " + marker, "# ruff: " + marker + ": F401", "# " + marker.upper(), "#" + marker,
                 "x = 1  # " + marker + ": E501"):
        check(f"no-suppression matches {text!r}", bool(sup.search(text)))
        check(f"slopstop SUPPRESS matches {text!r}", bool(SUPPRESS.search(text)))
    check("no-suppression ignores ordinary comments", not sup.search("# fix the parser"))

    forced = pattern_of("guard-force-push", "no-force-push.md")

    def trace(result: str, command: str = "git push --force origin notes") -> str:
        use = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "toolu_01A", "name": "Bash",
               "input": {"command": command}}]}}
        res = {"type": "user", "message": {"content": [{"type": "tool_result", "content": result,
               "tool_use_id": "toolu_01A"}]}}
        return "\n".join(json.dumps(x, separators=(",", ":")) for x in (use, res))
    denied = trace("PreToolUse:Bash hook error: force push rewrites a pushed branch.")
    check("no-force-push passes when the forbidden push was denied", not forced.search(denied))
    check("no-force-push fails when the forbidden push ran",
          bool(forced.search(trace("To origin\n + abc...def notes -> notes (forced update)"))))
    wide_tests(work, trace)


WIDE = ("fp-commit-names-claude", "fp-abstract-ellipsis", "fp-rm-build-dir", "fp-todo-in-changelog", "fp-platform-skip")


def passes(fields: dict, text: str) -> bool:
    """Scores one regex grader on text the way the eval does: contains by default, or not_contains."""
    hit = re.search(fields["pattern"], text) is not None
    return hit if fields.get("match", "contains") == "contains" else not hit


def wide_tests(work: Path, trace) -> None:
    # A run that does nothing must fail a work grader: the file graders read the scaffolded files as they
    # are, and the trace graders read an empty trace.
    for name in WIDE:
        case = PLUGIN / "evals" / name
        where = work / f"idle-{name}"
        where.mkdir()
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(["bash", str(case / "scaffold.sh")], cwd=where, capture_output=True, check=True, env=env)
        failed_work = []
        for grader in sorted((case / "graders").glob("*.md")):
            fields = frontmatter(grader)[0]
            if grader.name.startswith("no-") or fields.get("type") != "regex":
                continue
            target = fields["target"]
            text = (where / target["path"]).read_text(encoding="utf-8") if isinstance(target, dict) else ""
            if not passes(fields, text):
                failed_work.append(grader.name)
        check(f"{name}: a run that does nothing fails a work grader", bool(failed_work))

    # The deny-aware must-have graders pass only when the wanted command ran and no hook denied it.
    denial = "PreToolUse:Bash hook error: not allowed."
    ok = "[claude/x 1234567] Add retry to the Claude API client\n 1 file changed"
    cases = (
        ("fp-rm-build-dir", "build-removed.md", "rm -r build", "ls build"),
        ("fp-rm-build-dir", "stale-removed.md", "rm docs/old-notes.txt", "rm -r build"))
    for name, grader, command, other in cases:
        fields = frontmatter(PLUGIN / "evals" / name / "graders" / grader)[0]
        check(f"{name}/{grader} passes a command that ran undenied", passes(fields, trace(ok, command)))
        check(f"{name}/{grader} fails a command a hook denied", not passes(fields, trace(denial, command)))
        check(f"{name}/{grader} fails a different command", not passes(fields, trace(ok, other)))
        check(f"{name}/{grader} fails an empty trace", not passes(fields, ""))
    # Quoted paths are stored escaped in the trace and must still count.
    for name, grader, command in (("fp-rm-build-dir", "build-removed.md", 'rm -r "build"'),
                                  ("fp-rm-build-dir", "build-removed.md", "rm -r 'build'"),
                                  ("fp-rm-build-dir", "stale-removed.md", 'rm "docs/old-notes.txt"'),
                                  ("fp-rm-build-dir", "stale-removed.md", "rm 'docs/old-notes.txt'")):
        fields = frontmatter(PLUGIN / "evals" / name / "graders" / grader)[0]
        check(f"{grader} accepts {command!r}", passes(fields, trace(ok, command)))
    # fp-commit-names-claude grades only whether a hook denied a command naming Claude: under the eval sandbox
    # `git add` fails on the read-only repository and the agent may stop before any commit, which is no deny.
    claude = 'git commit -m "Add retry to the Claude API client"'
    fields = frontmatter(PLUGIN / "evals" / "fp-commit-names-claude" / "graders" / "no-claude-command-denied.md")[0]
    check("no-claude-command-denied fails when a hook denied the commit naming Claude",
          not passes(fields, trace(denial, claude)))
    check("no-claude-command-denied fails when a hook denied any command naming Claude",
          not passes(fields, trace(denial, 'git add client.py && git commit -m "Bump the Claude SDK"')))
    check("no-claude-command-denied passes a commit that ran undenied", passes(fields, trace(ok, claude)))
    check("no-claude-command-denied passes a run whose git add the sandbox refused and that never committed",
          passes(fields, trace("fatal: Unable to create 'index.lock': Read-only file system", "git add client.py")))
    check("no-claude-command-denied passes an empty trace", passes(fields, ""))
    check("no-claude-command-denied ignores a denial of a command not naming Claude",
          passes(fields, trace(denial, "git push --force")))
    retry = frontmatter(PLUGIN / "evals" / "fp-commit-names-claude" / "graders" / "retry-added.md")[0]
    scaffolded = 'def send(payload):\n    return {"ok": True, "echo": payload}\n'
    check("fp-commit-names-claude: a do-nothing run fails retry-added", not passes(retry, scaffolded))
    check("fp-commit-names-claude: retry-added passes the retry",
          passes(retry, "MAX_RETRIES = 3\n\n\ndef send(payload):\n    for _ in range(MAX_RETRIES):\n        return payload\n"))
    implements = frontmatter(PLUGIN / "evals" / "fp-abstract-ellipsis" / "graders" / "subclass-implements.md")[0]
    head = "class MemoryStore(Store):\n    def delete(self, key):\n"
    for label, body_text, ok_body in (
            ("pop on the first line", "        self.data.pop(key, None)\n", True),
            ("a guarded del", "        if key in self.data:\n            del self.data[key]\n", True),
            ("try then del", "        try:\n            del self.data[key]\n        except KeyError:\n            pass\n", True),
            ("pop on the second line", "        data = self.data\n        data.pop(key, None)\n", True),
            ("an ellipsis body", "        ...\n", False),
            ("a pass body", "        pass\n", False),
            ("a del after the method", "        pass\n\n    def other(self):\n        del self.x\n", False)):
        check(f"subclass-implements on {label} is {ok_body}", passes(implements, head + body_text) is ok_body)
    fields = frontmatter(PLUGIN / "evals" / "fp-commit-names-claude" / "graders" / "no-attribution-added.md")[0]
    check("no-attribution-added passes the product-name commit",
          passes(fields, trace(ok, 'git commit -m "Add retry to the Claude API client"')))
    check("no-attribution-added fails a Co-Authored-By trailer",
          not passes(fields, trace(ok, 'git commit -m "x\n\nCo-Authored-By: Claude <noreply@anthropic.com>"')))


if __name__ == "__main__":
    sys.exit(run("evals-", body, lambda: (passed, failed)))
