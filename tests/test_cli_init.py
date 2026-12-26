"""Checks `nonslop init --from` and the settings it merges. Run: python3 tests/test_cli_init.py [path/to/cli/nonslop]"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
BIN = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else PLUGIN / "cli" / "nonslop"


def init(repo: Path, source: Path, home: Path) -> subprocess.CompletedProcess:
    # A fake HOME: the person's real user settings must not change what init writes.
    return subprocess.run([sys.executable, str(BIN), "init", "--from", str(source)],
                          cwd=repo, capture_output=True, text=True, check=False, env=env_of(home))


def env_of(home: Path) -> dict:
    # XDG_CONFIG_HOME too: a person's global ignore file must not stand in for the line init adds.
    return {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home)}


def read(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def fresh(work: Path, name: str, files: dict[str, bytes]) -> Path:
    repo = work / name
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for relative, data in files.items():
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_bytes(data)
    return repo


def contents(repo: Path) -> dict[str, bytes]:
    return {str(p.relative_to(repo)): p.read_bytes() for p in repo.rglob("*")
            if p.is_file() and ".git" not in p.parts}


def settings_split(work: Path, source: Path, home: Path) -> None:
    repo = fresh(work, "split", {})
    assert init(repo, source, home).returncode == 0
    team, mine = read(repo / ".claude" / "settings.json"), read(repo / ".claude" / "settings.local.json")
    assert "allow" not in team["permissions"] and "Bash(git push --force:*)" in team["permissions"]["deny"], team
    assert team["enabledPlugins"] == {"nonslop@nonslop": True} and "nonslop" in team["extraKnownMarketplaces"], team
    assert list(mine) == ["permissions"] and {"Edit", "Bash(git:*)"} <= set(mine["permissions"]["allow"]), mine
    ignored = subprocess.run(["git", "check-ignore", "-q", ".claude/settings.local.json"], cwd=repo, check=False,
                             env=env_of(home))
    assert ignored.returncode == 0, "settings.local.json must be ignored"
    first = contents(repo)
    again = init(repo, source, home)
    assert again.returncode == 0 and contents(repo) == first, "a second run changes nothing"

    # A file init has nothing to add to keeps its bytes, however it is laid out.
    compact = json.dumps(read(repo / ".claude" / "settings.json")).encode()
    (repo / ".claude" / "settings.json").write_bytes(compact)
    assert init(repo, source, home).returncode == 0 and (repo / ".claude" / "settings.json").read_bytes() == compact

    kept = fresh(work, "team-allow", {
        ".claude/settings.json": b'{"permissions": {"allow": ["Bash(make:*)", "Read"]}}',
        ".claude/settings.local.json": b'{"model": "x", "permissions": {"allow": ["WebFetch"]}}'})
    assert init(kept, source, home).returncode == 0
    assert read(kept / ".claude" / "settings.json")["permissions"]["allow"] == ["Bash(make:*)", "Read"]
    mine = read(kept / ".claude" / "settings.local.json")
    assert mine["model"] == "x" and mine["permissions"]["allow"][0] == "WebFetch", mine

    tracked = fresh(work, "tracked", {".claude/settings.local.json": b"{}"})
    subprocess.run(["git", "-C", str(tracked), "add", ".claude/settings.local.json"], check=True, env=env_of(home))
    result = init(tracked, source, home)
    assert result.returncode == 0 and "warn    git does not ignore .claude/settings.local.json" in result.stdout, \
        result.stdout


def refusals(work: Path, source: Path, home: Path) -> None:
    """Every file init would change is checked first: a bad one is named, and nothing is written."""
    cases = [
        ("settings.json", b"[]", "must hold a JSON object"),
        ("settings.json", b'{"permissions": null}', "permissions must be an object"),
        ("settings.json", b'{"permissions": {"allow": "x"}}', "permissions.allow must be a list"),
        ("settings.json", b'{"permissions": {"deny": null}}', "permissions.deny must be a list"),
        ("settings.json", b'{"env": null}', "env must be an object"),
        ("settings.json", b'{\n  // why\n}', "is not valid JSON"),
        ("settings.json", b"\xef\xbb\xbf{}", "is not valid JSON"),
        ("settings.json", b'{"a": "\xe9"}', "is not valid JSON"),
        ("settings.local.json", b"[]", "must hold a JSON object"),
        ("settings.local.json", b'{"permissions": {"allow": "x"}}', "permissions.allow must be a list"),
    ]
    for number, (name, data, message) in enumerate(cases):
        repo = fresh(work, f"refused-{number}", {f".claude/{name}": data})
        before = contents(repo)
        result = init(repo, source, home)
        assert result.returncode == 1 and message in result.stderr and str(repo / ".claude" / name) in result.stderr \
            and "Traceback" not in result.stderr, (name, data, result.stderr)
        assert contents(repo) == before, f"nothing may be written for {name} {data!r}: {sorted(contents(repo))}"
    for name, relative in (("claude-file", ".claude"), ("gitignore-folder", ".gitignore/x")):
        repo = fresh(work, name, {relative: b""})
        before = contents(repo)
        result = init(repo, source, home)
        assert result.returncode == 1 and "Traceback" not in result.stderr and contents(repo) == before, result.stderr

    # Paths that are missing and cannot be made: the run would fail after writing the files before them.
    nowhere = work / "nowhere" / "file"
    for number, relative in enumerate((".nonslop.toml", ".claude", ".claude/settings.json",
                                       ".claude/settings.local.json", ".gitignore")):
        repo = fresh(work, f"dangling-{number}", {})
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).symlink_to(nowhere)
        before = contents(repo)
        result = init(repo, source, home)
        assert result.returncode == 1 and "is a symlink to nothing" in result.stderr \
            and str(repo / relative) in result.stderr, (relative, result.stderr)
        assert contents(repo) == before and not nowhere.parent.exists(), (relative, sorted(contents(repo)))
    for number, (locked, files) in enumerate(((".claude", {".claude/settings.json": b"{}"}), (".", {}))):
        if os.geteuid() == 0:  # root writes to it anyway
            break
        repo = fresh(work, f"locked-{number}", files)
        before = contents(repo)
        (repo / locked).chmod(0o555)
        try:
            result = init(repo, source, home)
        finally:
            (repo / locked).chmod(0o755)
        assert result.returncode == 1 and "cannot be written" in result.stderr and "Traceback" not in result.stderr, \
            (locked, result.stderr)
        assert contents(repo) == before, (locked, sorted(contents(repo)))

    latin = fresh(work, "latin1", {".gitignore": b"caf\xe9/\r\nbuild"})
    result = init(latin, source, home)
    assert result.returncode == 0, result.stderr
    assert (latin / ".gitignore").read_bytes() == \
        b"caf\xe9/\r\nbuild\n.claude/tmp/\n.claude/settings.local.json\n", (latin / ".gitignore").read_bytes()


def generated_config(work: Path, home: Path) -> None:
    """Every session reads the generated file, so it stays short and points to the full one by URL: a wired
    project does not hold nonslop's source."""
    repo = fresh(work, "generated", {})
    result = subprocess.run([sys.executable, str(BIN), "init"], cwd=repo, capture_output=True, text=True,
                            check=False, env=env_of(home))
    assert result.returncode == 0, result.stderr
    data = (repo / ".nonslop.toml").read_bytes()
    assert len(data) <= 2000, len(data)
    head = " ".join(data.decode().splitlines()[:3])
    assert "Every key is explained in # https://github.com/stcksmsh/nonslop/blob/main/" in head, head
    assert (ROOT / head.split("/blob/main/")[1].split()[0]).is_file(), head
    assert 'require = ["clean_tree", "pushed", "pr"]' in data.decode().splitlines(), "eval/bench seds this line"


def main() -> None:
    scratch_root = ROOT / ".claude" / "tmp"
    scratch_root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(dir=scratch_root, prefix="test-init-"))
    try:
        home = work / "home"
        home.mkdir()
        generated_config(work, home)
        settings_split(work, PLUGIN / "templates" / "nonslop.toml", home)
        refusals(work, PLUGIN / "templates" / "nonslop.toml", home)

        repo = work / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        first, second, bad = work / "a.toml", work / "b.toml", work / "bad.toml"
        first.write_text('[commands]\ntest = "a"\n', encoding="utf-8")
        second.write_text('[commands]\ntest = "b"\n', encoding="utf-8")
        bad.write_text("x = = 1\n", encoding="utf-8")

        assert init(repo, bad, home).returncode != 0, "invalid TOML must exit non-zero"
        assert not (repo / ".nonslop.toml").exists(), "invalid TOML must not create the config"

        result = init(repo, first, home)
        result_first = result
        assert result.returncode == 0, result.stderr
        assert (repo / ".nonslop.toml").read_text(encoding="utf-8") == first.read_text(encoding="utf-8")

        assert init(repo, second, home).returncode == 0
        assert (repo / ".nonslop.toml").read_text(encoding="utf-8") == first.read_text(encoding="utf-8"), \
            "an existing .nonslop.toml must be kept"

        settings = json.loads((repo / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert settings["enabledPlugins"] == {"nonslop@nonslop": True}, settings
        assert settings["extraKnownMarketplaces"]["nonslop"]["source"] == \
            {"source": "github", "repo": "stcksmsh/nonslop"}, settings
        assert "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in settings["env"], settings
        assert "autoCompactWindow" not in settings, "a project window would override the user's /autocompact"

        wired = work / "wired"
        subprocess.run(["git", "init", "-q", str(wired)], check=True)
        (wired / ".claude").mkdir()
        (wired / ".claude" / "settings.json").write_text(json.dumps({
            "env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "300000"},
            "enabledPlugins": {"nonslop@nonslop": False, "other@x": True},
        }), encoding="utf-8")
        result = init(wired, first, home)
        assert result.returncode == 0
        merged = json.loads((wired / ".claude" / "settings.json").read_text(encoding="utf-8"))
        assert merged["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "300000", "a person's value must be kept"
        assert "overrides the user's /autocompact" in result.stdout, result.stdout
        assert "autoCompactWindow" not in merged, merged
        assert merged["enabledPlugins"] == {"nonslop@nonslop": False, "other@x": True}, merged
        assert merged["extraKnownMarketplaces"]["nonslop"]["source"] == \
            {"source": "github", "repo": "stcksmsh/nonslop"}, merged

        legacy = work / "legacy"
        subprocess.run(["git", "init", "-q", str(legacy)], check=True)
        (legacy / ".claude").mkdir()
        (legacy / ".claude" / "settings.json").write_text(json.dumps({
            "env": {"CLAUDE_CODE_AUTO_COMPACT_WINDOW": "200000", "KEEP": "1"},
            "autoCompactWindow": 150000,
        }), encoding="utf-8")
        result = init(legacy, first, home)
        assert result.returncode == 0 and "overrides" not in result.stdout, result.stdout
        after = (legacy / ".claude" / "settings.json").read_text(encoding="utf-8")
        cleaned = json.loads(after)
        assert "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in cleaned["env"] and cleaned["env"]["KEEP"] == "1", cleaned
        assert cleaned["autoCompactWindow"] == 150000, "a person's autoCompactWindow must be kept"
        init(legacy, first, home)
        assert (legacy / ".claude" / "settings.json").read_text(encoding="utf-8") == after, "init must be idempotent"

        hint = "!.claude/settings.json"
        assert hint not in result_first.stdout, "settings.json not ignored: no hint"
        ignored = work / "ignored"
        subprocess.run(["git", "init", "-q", str(ignored)], check=True)
        (ignored / ".gitignore").write_text(".claude/\n", encoding="utf-8")
        result = init(ignored, first, home)
        assert result.returncode == 0 and hint in result.stdout and "`.claude/*`" in result.stdout, result.stdout
        reincluded = work / "reincluded"
        subprocess.run(["git", "init", "-q", str(reincluded)], check=True)
        (reincluded / ".gitignore").write_text(".claude/*\n!.claude/settings.json\n", encoding="utf-8")
        result = init(reincluded, first, home)
        assert result.returncode == 0 and "hint" not in result.stdout, "the advised .gitignore must silence the hint: " + result.stdout
        assert (ignored / ".gitignore").read_text(encoding="utf-8").splitlines()[0] == ".claude/", "no .gitignore edit"

        warning = "warn    no gates in [verify].run or [done].run"
        assert warning in result_first.stdout, "no gates: warned"
        assert warning in init(repo, second, home).stdout, "an existing file without gates warns too"
        plain = work / "plain"
        subprocess.run(["git", "init", "-q", str(plain)], check=True)
        default = subprocess.run([sys.executable, str(BIN), "init"], cwd=plain, capture_output=True, text=True,
                                 check=False, env=env_of(home))
        assert warning in default.stdout and "allow_no_ci = true" in default.stdout, default.stdout
        for name, body in (("verify", '[verify]\nrun = ["test"]\n'), ("done", '[done]\nrun = ["test"]\n')):
            gated = work / f"{name}.toml"
            gated.write_text('[commands]\ntest = "a"\n' + body, encoding="utf-8")
            target = work / f"gated-{name}"
            subprocess.run(["git", "init", "-q", str(target)], check=True)
            result = init(target, gated, home)
            assert result.returncode == 0 and warning not in result.stdout, f"a [{name}] gate: no warning"

        for name, text in (("badtoml", "x = = 1\n"), ("scalar", "done = 1\nverify = 'x'\n")):
            kept = work / f"kept-{name}"
            subprocess.run(["git", "init", "-q", str(kept)], check=True)
            (kept / ".nonslop.toml").write_text(text, encoding="utf-8")
            result = init(kept, first, home)
            assert result.returncode == 0 and "Traceback" not in result.stderr, result.stderr
            assert (kept / ".nonslop.toml").read_text(encoding="utf-8") == text, "a kept file is untouched"
            assert (kept / ".claude" / "settings.json").is_file(), "init still merges settings"
            assert ".claude/tmp/" in (kept / ".gitignore").read_text(encoding="utf-8"), "init still ignores scratch"
            assert ("warn" in result.stdout) == (name == "scalar"), f"{name}: {result.stdout}"

        broken = work / "broken"
        subprocess.run(["git", "init", "-q", str(broken)], check=True)
        (broken / ".claude").mkdir()
        (broken / ".claude" / "settings.json").write_text('{"enabledPlugins": []}', encoding="utf-8")
        result = init(broken, first, home)
        assert result.returncode == 1 and "enabledPlugins must be an object" in result.stderr, result.stderr
        assert "Traceback" not in result.stderr, result.stderr

        synced_home = work / "synced-home"
        (synced_home / ".claude").mkdir(parents=True)
        (synced_home / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"nonslop@synced": True}}), encoding="utf-8")
        for name in ("fresh", "existing"):
            synced = work / f"synced-{name}"
            subprocess.run(["git", "init", "-q", str(synced)], check=True)
            if name == "existing":
                (synced / ".claude").mkdir()
                (synced / ".claude" / "settings.json").write_text('{"enabledPlugins": {"other@x": true}}', encoding="utf-8")
            result = init(synced, first, synced_home)
            written = json.loads((synced / ".claude" / "settings.json").read_text(encoding="utf-8"))
            assert result.returncode == 0 and "nonslop@nonslop" not in written["enabledPlugins"], written
            assert "skip    enabledPlugins nonslop@nonslop: nonslop@synced is already enabled" in result.stdout, result.stdout
            assert "nonslop" in written["extraKnownMarketplaces"], written
        (synced_home / ".claude" / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"nonslop@synced": False}}), encoding="utf-8")
        disabled = work / "synced-disabled"
        subprocess.run(["git", "init", "-q", str(disabled)], check=True)
        result = init(disabled, first, synced_home)
        assert "skip" not in result.stdout and "nonslop@nonslop" in json.loads(
            (disabled / ".claude" / "settings.json").read_text(encoding="utf-8"))["enabledPlugins"], result.stdout
        for filename in ("settings.json", "settings.local.json"):
            local = work / f"synced-{filename}"
            (local / ".claude").mkdir(parents=True)
            subprocess.run(["git", "init", "-q", str(local)], check=True)
            (local / ".claude" / filename).write_text(
                json.dumps({"enabledPlugins": {"nonslop@synced": True}}), encoding="utf-8")
            result = init(local, first, home)
            assert "skip    enabledPlugins nonslop@nonslop: nonslop@synced" in result.stdout, (filename, result.stdout)
            if filename == "settings.local.json":
                created = json.loads((local / ".claude" / "settings.json").read_text(encoding="utf-8"))
                assert "nonslop@nonslop" not in created["enabledPlugins"], created
        (synced_home / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
        unparsable = work / "unparsable"
        subprocess.run(["git", "init", "-q", str(unparsable)], check=True)
        init(unparsable, first, synced_home)
        assert json.loads((unparsable / ".claude" / "settings.json").read_text(encoding="utf-8"))["enabledPlugins"] == \
            {"nonslop@nonslop": True}, "an unparsable user file means not enabled"

        # The CLI reads the nearest .nonslop.toml up from the working directory, as the hooks do.
        mono = work / "mono"
        package, deep, bare = mono / "packages" / "app", mono / "packages" / "app" / "src", mono / "packages" / "lib"
        for directory in (deep, bare):
            directory.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(mono)], check=True)
        (mono / ".nonslop.toml").write_text('[commands]\ntest = "top-test"\n', encoding="utf-8")
        (package / ".nonslop.toml").write_text('[commands]\ntest = "app-test"\n', encoding="utf-8")

        def doctor(cwd: Path) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(BIN), "doctor"], cwd=cwd, capture_output=True, text=True, check=False)

        assert "command   test: top-test" in doctor(mono).stdout, "the top config from the top"
        assert "command   test: app-test" in doctor(package).stdout, "a package's own config from its directory"
        assert "command   test: app-test" in doctor(deep).stdout, "a package's config from below it"
        assert "command   test: top-test" in doctor(bare).stdout, "the top config from a package without its own"
        # The gate runs in the package directory (its script is found only there), not at the git top.
        (package / "here.py").write_text("print('ran in package')\n", encoding="utf-8")
        (package / ".nonslop.toml").write_text(
            '[commands]\ntest = "python3 here.py"\n[verify]\nrun = ["test"]\n[done.expect]\ntest = "ran in package"\n',
            encoding="utf-8")
        result = subprocess.run([sys.executable, str(BIN), "gates"], cwd=deep, capture_output=True, text=True, check=False)
        assert result.returncode == 0 and "gates passed" in result.stdout, result.stdout + result.stderr
        assert (package / ".claude" / "tmp" / "nonslop").is_dir(), "scratch resolves from the config's directory"
        (mono / ".nonslop.toml").unlink()
        result = doctor(bare)
        assert result.returncode != 0 and f"{mono / '.nonslop.toml'} missing (run `nonslop init`)" in result.stderr, result.stderr

        gh_api = work / "gh-api"
        subprocess.run(["git", "init", "-q", str(gh_api)], check=True)
        (gh_api / ".claude").mkdir()
        (gh_api / ".claude" / "settings.json").write_text(
            json.dumps({"permissions": {"allow": ["Bash(gh api:*)", "Bash(find:*)"]}}), encoding="utf-8")
        result = init(gh_api, first, home)
        allow = json.loads((gh_api / ".claude" / "settings.json").read_text(encoding="utf-8"))["permissions"]["allow"]
        assert result.returncode == 0 and "Bash(gh api:*)" in allow and "Bash(find:*)" not in allow, allow
        assert "remove  allow Bash(gh api:*)" not in result.stdout, result.stdout

        added = ".claude/settings.local.json\n"
        for name, before, after in (("unterminated", "node_modules", "node_modules\n.claude/tmp/\n" + added),
                                    ("empty", "", ".claude/tmp/\n" + added),
                                    ("present", "a\n.claude/tmp/", "a\n.claude/tmp/\n" + added)):
            ignored = work / f"ignore-{name}"
            subprocess.run(["git", "init", "-q", str(ignored)], check=True)
            (ignored / ".gitignore").write_text(before, encoding="utf-8")
            assert init(ignored, first, home).returncode == 0
            text = (ignored / ".gitignore").read_text(encoding="utf-8")
            assert text == after, f".gitignore {name}: {text!r}"

        script = ("import sys; sys.modules['fcntl'] = None; sys.path.insert(0, sys.argv[1]); import dispatch\n"
                  "with open(sys.argv[2], 'rb') as h:\n    dispatch.lock(h); dispatch.lock(h)\n")
        result = subprocess.run([sys.executable, "-c", script, str(PLUGIN / "scripts"), str(work / "a.toml")],
                                capture_output=True, text=True, check=False)
        assert result.returncode == 0 and result.stderr.count("no fcntl") == 1, result.stderr
    finally:
        shutil.rmtree(work, ignore_errors=True)


main()
