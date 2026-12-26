"""Run test_hooks.test_guard as its own file so run_all.py can run it in parallel, plus slopstop's
ask-or-deny choice for gate edits.
"""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import test_hooks as t
from harness import PLUGIN, run
from test_hooks import check, make_repo, test_guard


def test_slop_pre_gate_ask(repo: Path) -> None:
    """A gate edit asks the owner only where a person answers the prompt; elsewhere it is denied with a
    pointer to a ready-to-run script. The other edit guards deny in every context."""
    attended = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CODE_REMOTE", "CLAUDE_CODE_SESSION_ATTENDED")}
    attended["CLAUDE_CODE_ENTRYPOINT"] = "cli"

    def run_pre(payload: dict, **env: str) -> str:
        result = subprocess.run([sys.executable, str(PLUGIN / "tools" / "slopstop" / "slop.py"), "hook", "pre"],
                                input=json.dumps({"cwd": str(repo), "session_id": "t", **payload}),
                                capture_output=True, text=True, check=False, env={**attended, **env})
        return result.stdout

    def pre(path: Path, old: str, new: str, mode: str = "default", agent: str = "", **env: str) -> str:
        payload = {"permission_mode": mode, "tool_name": "Edit",
                   "tool_input": {"file_path": str(path), "old_string": old, "new_string": new}}
        if agent:
            payload["agent_id"] = agent
        return run_pre(payload, **env)

    def decision(out: str) -> str:
        return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out.strip() else ""

    gate = repo / ".nonslop.toml"
    out = pre(gate, "stop_retries = 1", "stop_retries = 9")
    check("slop pre asks the owner about a gate edit in an attended Manual-mode session",
          decision(out) == "ask" and "owner approves" in out, out)
    out = pre(gate, "stop_retries = 1", "stop_retries = 9", agent="a1")
    check("slop pre asks about a subagent's gate edit: its prompt reaches the main session", decision(out) == "ask", out)
    write = {"tool_name": "Bash", "tool_input": {"command": "echo x >> .nonslop.toml"}}
    out = run_pre({"permission_mode": "default", **write})
    check("slop pre asks about a shell write to a gate file the same way", decision(out) == "ask", out)
    script = "ready-to-run script or command"
    out = run_pre({"permission_mode": "default", **write}, CLAUDE_CODE_REMOTE="true")
    check("slop pre denies a shell write to a gate file in the cloud with the script hint",
          decision(out) == "deny" and script in out, out)
    for name, mode, env in [("CLAUDE_CODE_REMOTE=true", "default", {"CLAUDE_CODE_REMOTE": "true"}),
                            ("CLAUDE_CODE_SESSION_ATTENDED=0", "default", {"CLAUDE_CODE_SESSION_ATTENDED": "0"}),
                            ("a -p run", "default", {"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}),
                            ("bypassPermissions", "bypassPermissions", {}), ("dontAsk", "dontAsk", {}),
                            ("auto", "auto", {}), ("acceptEdits", "acceptEdits", {}), ("plan", "plan", {})]:
        out = pre(gate, "stop_retries = 1", "stop_retries = 9", mode, **env)
        check(f"slop pre denies a gate edit under {name} and says to hand the owner a script",
              decision(out) == "deny" and script in out, out)
    out = run_pre({"tool_name": "Edit", "tool_input": {
        "file_path": str(gate), "old_string": "stop_retries = 1", "new_string": "stop_retries = 9"}})
    check("slop pre denies a gate edit when the hook input names no permission mode", decision(out) == "deny", out)

    src, test = repo / "src" / "ask.py", repo / "tests" / "test_ask.py"
    test.parent.mkdir(exist_ok=True)
    src.write_text("A = 1\n", encoding="utf-8")
    test.write_text("from app import f\n\n\ndef test_a():\n    assert f() == 2\n\n\ndef test_b():\n    assert f()\n",
                    encoding="utf-8")
    marker = "#" + " noqa: F401"  # split: the installed PreToolUse hook refuses literal suppression text in edits
    for mode in ("default", "bypassPermissions"):
        for rule, args in [("suppression-added", (src, "A = 1", f"A = 1  {marker}")),
                           ("test-weakened", (test, "    assert f() == 2\n", "    assert f() is not None\n")),
                           ("test-removed", (test, "def test_b():\n    assert f()\n", ""))]:
            out = pre(*args, mode=mode)
            check(f"slop pre still denies {rule} under {mode}", decision(out) == "deny" and script not in out, out)

    # A skip that depends on the environment and says why records a platform fact; it is allowed. Every
    # other skip and every suppression marker is still denied. Markers are split for the installed hook.
    head = "def test_a():\n"
    skipif, skip, ut = "@pytest.mark." + "skipif", "@pytest.mark." + "skip", "@unittest." + "skip"
    # Only a skip that does not fire where the hook (and so the gates) runs is allowed; CI runs on Linux.
    here = sys.platform
    allowed = [f'{ut}If(sys.version_info < (3, 0), "python 2")\n',
               f'{skipif}(importlib.util.find_spec("json") is None, reason="needs json")\n',
               f'{ut}Unless(sys.platform == "{here}", "only here")\n',
               f'{ut}Unless(sys.version_info >= (3, 8), "needs 3.8")\n']
    if here != "win32":
        allowed += [f'{skipif}(sys.platform == "win32", reason="uses fork")\n',
                    f'{ut}If(sys.platform == "win32", "uses fork")\n']
    for line in allowed:
        out = pre(test, head, line + head)
        check(f"slop pre allows the environment skip {line.strip()!r}", decision(out) == "", out)
    importorskip = "from app import f\nimport pytest\n\nmod = pytest." + "importorskip('{}')\n"
    out = pre(test, "from app import f\n", importorskip.format("json"))
    check("slop pre allows pytest.importorskip of a module installed here", decision(out) == "", out)
    out = pre(test, "from app import f\n", importorskip.format("nosuchmodule_nonslop"))
    check("slop pre denies pytest.importorskip of a module missing here", decision(out) == "deny", out)
    out = pre(test, "from app import f\n", importorskip.format("slop"))
    check("slop pre denies pytest.importorskip of a module only the hook's path has", decision(out) == "deny", out)
    denied = [f"{skip}\n", f'{skip}(reason="flaky")\n', f'{skipif}(True, reason="flaky")\n',
              f'{skipif}(sys.platform == "win32")\n', f'{skipif}(sys.platform == "win32", reason="")\n',
              f'{skipif}(os.environ.get("CI"), reason="flaky on CI")\n', f'{ut}("later")\n',
              f'{ut}If(os.environ.get("CI"), "flaky on CI")\n',
              f'{skipif}(\n    sys.platform == "win32", reason="uses fork"\n)\n',
              # Conditions that are true where the tests run: the skip fires here.
              f'{skipif}(sys.version_info >= (3,), reason="x")\n', f'{skipif}(sys.version_info.major >= 3, reason="x")\n',
              f'{skipif}(sys.version_info[0] > 2, reason="x")\n', f'{skipif}(sys.platform != "nonexistent", reason="x")\n',
              f'{skipif}(sys.platform in ("linux", "darwin", "{here}"), reason="x")\n',
              f'{skipif}(sys.platform == "linux" or sys.platform != "linux", reason="x")\n',
              f'{skipif}(sys.platform.startswith(""), reason="x")\n', f'{ut}Unless(sys.platform == "nonexistent", "x")\n',
              f'{skipif}(importlib.util.find_spec("os") is not None, reason="x")\n',
              f'{skipif}(sys.platform == "{here}", reason="flaky")\n',
              f'pytestmark = {skipif[1:]}(sys.platform == "{here}", reason="flaky")\n',
              f'{skipif}(os.name == "{os.name}", reason="x")\n',
              f'{skipif}(not sys.platform == "nonexistent", reason="x")\n',
              # The hook's sys.path is not the project's: only a standard-library module is looked up.
              f'{skipif}(importlib.util.find_spec("slop") is None, reason="x")\n',
              f'{skipif}(importlib.util.find_spec("selftest") is None, reason="x")\n',
              f'{skipif}(importlib.util.find_spec("__main__") is None, reason="x")\n']
    # ast drops comments: a marker after an allowed skip on the same line is still new.
    allowed_skip = f'{skipif}(sys.platform == "nonexistent", reason="x")'
    denied += [f"{allowed_skip}  # {m}\n" for m in ("no" + "qa: E501", "type: " + "ignore", "slop" + "-ok")]
    if here != "win32":
        denied.append(f'{skipif}(not sys.platform == "win32", reason="x")\n')
    for line in denied:
        out = pre(test, head, line + head)
        check(f"slop pre denies the skip {line.strip()!r}", decision(out) == "deny" and "suppression" in out, out)
    for marker in ("#" + " noqa: E501", "#" + " type: ignore", "#" + " pyright: ignore", "#" + " pragma: no cover"):
        out = pre(src, "A = 1", f"A = 1  {marker}")
        check(f"slop pre denies the suppression {marker!r}", decision(out) == "deny", out)
    src.unlink()
    test.unlink()


def test_secret_gaps(repo: Path) -> None:
    """Secret reads that got past the guard (audit G10), and `.env` taken as a file where it is a pattern
    (G11). The repo holds a gitignored `.env` at its root and none under src/."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command})

    def judge(denied: list[str], allowed: list[str]) -> None:
        for command in denied:
            out = bash(command)
            check(f"guard denies secret read `{command}`", '"deny"' in out and "secret" in out, out)
        for command in allowed:
            out = bash(command)
            check(f"guard allows `{command}`", out.strip() == "", out)

    judge(["grep -r API_KEY .", "git diff --no-index /dev/null .env", "cp .env x", "dd if=.env",
           "paste .env", "cat \"$(printf .e)nv\"", "gh auth token", "gh auth status --show-token",
           "cat .envrc", "cat ~/.aws/credentials", "cat .npmrc", "grep -f .env x", "grep -rn TOKEN",
           "rg --no-ignore TOKEN", "grep -e TOKEN -r ."],
          ["grep -rn .env src/", "jq .env package.json", "ln -s .env x", "gh auth status",
           "grep -r --exclude=.env API_KEY .", "rg TOKEN", "cp .env.example x", "grep -rn TOKEN src",
           "sed -e s/.env/x/ src/a.py"])
    out = bash("grep -r API_KEY .")
    check("guard's recursive-search deny names the secret file and the exclude flag",
          "`.env`" in out and "--exclude=.env" in out, out)
    # a search that reads no file, reads a pipe, or keeps to a file type; an option's value is not the pattern
    judge(["rg -T py --no-ignore foo", "git log | grep -r foo", "rg --no-ignore foo | head"],
          ["rg --no-ignore --version", "rg --no-ignore --help", "rg --no-ignore --type-list", "ag -u --version",
           "grep -r --help", "grep -r --version", "rg -u -h",
           "rg --no-ignore --files", "rg -t py --no-ignore foo", "rg -tpy --no-ignore foo",
           "rg --type py --no-ignore foo", "git log | rg --no-ignore foo", "git log | ag -u foo",
           "grep -rn -A 2 .env src/", "rg -t py .env src", "grep -rn --max-count 1 .env src/"])
    # ag's -t is a flag, and its -A/-B/-C take only a number; options are read where options stand;
    # the same search run once fed and once not searches `.` the second time
    judge(["ag -u -t KEY", "ag -t -u KEY", "ag -tu KEY", "ag -U KEY", "rg -nu KEY", "ag -C KEY .env",
           "ag --context KEY .env", "rg -u -e --help .", "grep -d recurse KEY .",
           "echo | rg --no-ignore KEY; rg --no-ignore KEY"],
          ["rg -u foo <<< \"$x\"", "git log | (rg -u foo)", "rg -d 2 .env src", "ag -C 2 .env src",
           "ag -u --ignore .env KEY", "rg -u -g '!.env' KEY"])
    files = t.guard_module.pattern_files(["ag", "-C", "KEY", "x"])
    check("guard reads ag's -C before a word that is no number as a flag", files == ["x"], files)
    out = bash("grep -r foo \"$(pwd)\"")
    check("guard's recursive-search deny names a computed path as such",
          '"deny"' in out and "searches a computed path recursively" in out, out)
    unreadable = repo / "unreadable"
    unreadable.mkdir()
    real_scandir = t.guard_module.os.scandir

    class Entry:
        name, path = "x", str(unreadable / "x")

        def is_dir(self, **_options: bool) -> bool:
            raise PermissionError("denied")

    t.guard_module.os.scandir = lambda _folder: [Entry()]
    try:
        found = t.guard_module.secrets_below(unreadable)
        check("guard's tree scan skips a directory whose entries cannot be read", found == [], found)
    except OSError as error:
        check("guard's tree scan skips a directory whose entries cannot be read", False, error)
    finally:
        t.guard_module.os.scandir = real_scandir
        unreadable.rmdir()
    link = repo / "linked"
    link.symlink_to(".env")
    try:
        out = t.guard(repo, "Read", {"file_path": str(link)})
        check("guard denies Read of a link to .env", '"deny"' in out and "secret" in out, out)
        out = t.guard(repo, "Grep", {"pattern": "TOKEN", "path": str(link)})
        check("guard denies Grep of a link to .env", '"deny"' in out and "secret" in out, out)
        out = t.guard(repo, "Read", {"file_path": str(repo / "src" / "a.py")})
        check("guard allows Read of a plain file", out.strip() == "", out)
    finally:
        link.unlink()


def test_secret_names(repo: Path) -> None:
    """Secret files are judged by what they are: a certificate or public key is not one, code that ends
    like a key file is not a file, a write is not a read, and more names hold secrets."""
    def pem(*labels: str) -> str:
        return "".join(f"-----BEGIN {label}-----\nAAAA\n-----END {label}-----\n" for label in labels)

    files = {"pub/ca.pem": pem("CERTIFICATE", "CERTIFICATE"), "pub/req.pem": pem("CERTIFICATE REQUEST"),
             "pub/public.key": pem("PUBLIC KEY"), "certs/both.pem": pem("CERTIFICATE", "PRIVATE KEY"),
             "certs/priv.pem": pem("RSA PRIVATE KEY"), "certs/empty.pem": "",
             "certs/big.pem": pem("CERTIFICATE") + "A" * (1 << 20), "deploy/credentials.json": "{}\n"}
    for name, text in files.items():
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")

    def judge(tool: str, key: str, denied: list[str], allowed: list[str]) -> None:
        for value in denied:
            out = t.guard(repo, tool, {key: value})
            check(f"guard denies secret {tool} `{value}`", '"deny"' in out and "secret" in out, out)
        for value in allowed:
            out = t.guard(repo, tool, {key: value})
            check(f"guard allows {tool} `{value}`", out.strip() == "", out)

    # words that only end like a key file, writes, and public files
    judge("Bash", "command", [], [
        "jq -r --arg x y '.foo.key' data.json", "jq --argjson x 1 '.a.key' data.json", "jq -n --arg f .env '$f'",
        "node -e 'const k = item.key; console.log(k)'", "python3 -c 'x = row.key'",
        "python3 - <<'EOF'\nk = item.key\nEOF", "python3 x.py server.key",
        "echo NEW=1 | tee -a .env", "echo x | tee server.key", "echo x >> .env",
        "python3 tools/rotate.py --out build/server.key", "python3 tools/rotate.py -o build/server.pem",
        "node gen.js --output build/server.key", "python3 tools/rotate.py --out=build/server.key",
        "cat pub/ca.pem", "head -n 1 < pub/req.pem", "cat pub/public.key", "grep BEGIN pub/ca.pem", "rg TOKEN pub",
        "cat pub/ca.pem 2>/dev/null | head -n 1", "cat pub/ca.pem 2>&1 | wc -l", "echo ==; cat pub/ca.pem",
        "openssl x509 -in pub/ca.pem -noout; cat pub/ca.pem", "for f in pub/ca.pem; do cat $f; done",
        # a quote on an earlier line does not put a later word in quotes
        "python3 - <<'PY'\nprint('a')\nk = item.key\nprint('b')\nPY",
        "python3 - <<'PY'\n# it's\nk = item.key\n# it's\nPY",
        # out of a revision a `.pem` or `.key` name stays as it was
        "git show HEAD:pub/ca.pem", "git show HEAD:locales/en.key"])
    judge("Read", "file_path", [], [str(repo / name) for name in ("pub/ca.pem", "pub/req.pem", "pub/public.key")])

    # a key file that is not there, holds a private key, or cannot be told to be public
    judge("Bash", "command", [
        "python3 -c \"print(open('server.key').read())\"", "python3 -c \"print(open('certs/priv.pem').read())\"",
        "python3 x.py certs/priv.pem", "python3 x.py --out certs/priv.pem", "python3 - <<'EOF'\nopen('server.key')\nEOF",
        "cat certs/both.pem", "cat certs/priv.pem", "cat certs/empty.pem", "cat certs/big.pem", "cat certs/gone.pem",
        "cat pub/*.pem", "cd certs; cat ca.pem", "cd \"$D\" && cat pub/ca.pem", "cd - && cat pub/ca.pem",
        "cat .env | tee copy.txt", "tee copy.txt < .env",
        "jq --arg a b . .env", "jq --slurpfile x .env -n '$x'", "jq --rawfile x .env -n '$x'"], [])
    judge("Read", "file_path", [str(repo / "certs" / name) for name in ("both.pem", "priv.pem", "gone.pem")], [])

    # where the call can change files or the directory, a certificate is judged as before
    (repo / "server.key").write_text(pem("PUBLIC KEY"), encoding="utf-8")
    judge("Bash", "command", [f"{change}; cat pub/ca.pem" for change in (
        "mv certs/priv.pem pub/ca.pem", "cp certs/priv.pem pub/ca.pem", "ln -sf ../certs/priv.pem pub/ca.pem",
        "openssl genrsa -out pub/ca.pem", "openssl genrsa > pub/ca.pem", "echo x | tee pub/ca.pem",
        "openssl x509 -in pub/ca.pem -out pub/ca.pem", "rg --pre ./gen x pub")] + [
        "cat pub/ca.pem $(mv certs/priv.pem pub/ca.pem)","cat <(mv certs/priv.pem pub/ca.pem) pub/ca.pem",
        "env -C certs cat server.key", "env --chdir=certs cat server.key", "cd pub && cat ca.pem",
        "python3 show.py pub/ca.pem",
        "for f in pub/ca.pem; do cp certs/priv.pem $f; cat $f; done",
        "git diff --no-index /dev/null pub/ca.pem", "python3 -c \"print(open('server.key').read())\""], [])
    (repo / "server.key").unlink()
    judge("Bash", "command", ["env -C certs python3 x.py server.key", "env --chdir=certs python3 x.py server.key"], [])
    for command, denied in (("grep -r BEGIN .", False), ('cd "$D" && grep -r BEGIN .', True)):
        out = t.guard(repo / "pub", "Bash", {"command": command})
        check(f"guard {'denies' if denied else 'allows'} in a folder of public keys `{command}`",
              ('"deny"' in out) == denied, out)
    judge("Bash", "command", [
        "sh -c 'cat .env > copy.txt'", "sh -c 'cat .env > .env'", "bash -c 'echo > .env; cat credentials.json'",
        "sh -c 'python3 -c \"import shutil\" .env > .env'"], [])

    # names added to the list, also through a variable a loop sets and out of a git revision
    judge("Bash", "command", [
        "cat credentials.json", "cat client_secret_42.json", "cat config/secrets.yml", "head secrets.yaml",
        "cat terraform.tfvars", "cat ~/.ssh/github_deploy", "cat $HOME/.ssh/github_deploy",
        "cat config/secrets.*", "cat credentials*", "cat *.tfvars", "python3 -c \"open('credentials.json')\"",
        "git diff --no-index /dev/null terraform.tfvars", "grep -rn TOKEN deploy",
        "git show HEAD:.env", "git show HEAD:config/.env", "git show main:.env -- ", "git cat-file -p HEAD:.env",
        "git -C . cat-file blob HEAD:config/secrets.yml",
        "for f in .env; do cat $f; done", "for f in a .env; do cat \"$f\"; done",
        "for f in {a,.env}; do cat $f; done", "for f in .env; do g=$f; cat $g; done",
        "if true; then for f in .env; do head ${f}; done; fi", "for f in .env; do git show HEAD:$f; done",
        "for f in credentials.json; do python3 show.py $f; done"], [])
    judge("Read", "file_path", [str(repo / name) for name in
                                ("credentials.json", "client_secret.json", "config/secrets.yml", "secrets.yaml",
                                 "terraform.tfvars")] + ["/home/u/.ssh/github_deploy"], [])
    judge("Grep", "path", ["credentials.json", "terraform.tfvars"], [])
    judge("Grep", "glob", ["*.tfvars", "secrets.{yml,yaml}"], ["*.json", "*.{yml,yaml}"])

    # neighbours of those names
    judge("Bash", "command", [], [
        "cat credentials.json.md", "cat src/secrets.yml.ts", "cat terraform.tfvars.example",
        "cat credentials.json.example", "cat ~/.ssh/config", "cat ~/.ssh/known_hosts.old",
        "cat ~/.ssh/authorized_keys", "cat ~/.ssh/github_deploy.pub", "cat *.json", "cat config/*.yml",
        "cat *", "git show HEAD:.env.example", "git show HEAD -- src/a.py", "git cat-file -e HEAD:.env",
        "for f in *.py; do cat $f; done", "for f in $(ls); do cat $f; done"])
    judge("Read", "file_path", [], [str(repo / "credentials.json.md"), "/home/u/.ssh/config"])
    for name in files:
        (repo / name).unlink()
    for folder in ("pub", "certs", "deploy"):
        (repo / folder).rmdir()


def test_secret_places(repo: Path) -> None:
    """A written secret file is excused only in a call that is one plain write, and a missing key file only
    beside one interpreter; elsewhere the verdict is the one a secret name gets."""
    def pem(label: str) -> str:
        return f"-----BEGIN {label}-----\nAAAA\n-----END {label}-----\n"

    files = {"pub/ca.pem": pem("CERTIFICATE"), "certs/priv.pem": pem("RSA PRIVATE KEY")}
    for name, text in files.items():
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")

    denied = [
        # one plain write with anything beside it
        "echo x | tee -a .env && npm test", "echo x | tee -a .env; ls", "npm test; echo x | tee -a .env",
        "echo x | tee -a .env &", "echo x | tee -a .env | cat", "echo x | tee -a .env > copy.txt",
        "echo x | tee .env 2>&1", "echo a > b | tee .env", "tee -a .env < in.txt", "tee .env <<< x",
        "tee -a .env <<'EOF'\nA=1\nEOF", "cat <<EOF | tee -a .env\nA=$A\nEOF", "curl localhost | tee .env",
        "echo x | sudo tee .env", "env A=1 tee .env", "A=1 tee .env", "echo x\ntee .env", "echo x # | tee .env\ncat .env",
        "echo x | tee -a .env && chmod 600 .env && echo wrote .env",
        # or a word in it that is not literal
        "echo \"$K\" | tee -a .env", "echo $K | tee .env", "echo \"K=$(openssl rand -hex 32)\" | tee -a .env",
        "echo `date` | tee .env", "echo * | tee .env", "echo x | tee .en{v,}", "echo $'a' | tee .env",
        "echo x | tee .env >(cat)", "cd \"$D\" && echo \"$K\" | tee -a .env > /dev/null",
        # or inside a shell
        "sh -c 'echo x > .env'", "sh -c 'echo x > terraform.tfvars'", "bash -c 'echo x >> config/secrets.yml'",
        "sh -c 'echo x | tee -a .env'", "sh -c 'echo \"K=$K\" >> .env'", "sh -c 'echo x > .env' _ out.txt",
        "bash -c 'mkdir -p a && echo x > .env; cat a.txt'",
        # the file is read back under a name the command does not hold
        "f=.env sh -c 'cat \"$f\"; echo > .env'", "env f=.env sh -c 'cat \"$f\"; echo > .env'",
        "sh -c 'cat \".en${f:-v}\"; echo > .env'", "cat \".en${f:-v}\"; echo x | tee .env",
        "f=x.env sh -c 'cat \"${f#x}\"; echo > .env'", "f=x.env; cat \"${f#x}\"; echo x | tee .env",
        "sh -c 'echo x >> .env; find . -type f -exec cat {} +'", "echo x | tee -a .env; find . -type f -exec cat {} +",
        "exec 3>>.env; cat /proc/self/fd/3", "sh -c 'exec 3>>.env; cat /proc/self/fd/3'", "exec 3<>.env; cat <&3",
        # an interpreter that may read from another directory, or that something in front of it sets up
        "ruby -C certs show.rb server.key", "ruby -Ccerts show.rb server.key",
        "ruby -Ccerts -e 'puts File.read(ARGV[0])' server.key", "ruby -e 'puts File.read(ARGV[0])' -C certs server.key",
        "ruby -e 'puts File.read(ARGV[0])' $C server.key", "bun run --cwd certs show server.key",
        "ruby \"-C\" certs show.rb server.key", "env A=1 python3 x.py server.key", "sh -c 'python3 x.py server.key'",
        "python3 gen.py --out server.key && chmod 600 server.key", "python3 gen.py --out server.key && python3 x.py",
        "python3 x.py server.key > out.txt",
        # the written name is also an argument the script reads
        "sh -c 'cat \"$1\"; echo > .env' _ .env", "sh -c 'cat \"$0\"; echo > .env' .env",
        "sh -c 'cat \"$@\"; echo > .env' _ .env", "sh -c 'cat $*; echo > .env' _ .env",
        "bash -c 'cat \"$1\"; echo > .env' _ .env", "bash -c 'cat \"$1\"; echo x >> .env' _ .env",
        "sh -c 'cat \"$1\"; echo x | tee -a .env' _ .env", "bash -c -- 'mycat \"$1\"; echo x > .env' _ .env",
        "sh -c \"sh -c 'cat \\$1; echo > .env' _ .env\"", "sh -c 'echo x > config/server.key' _ config/server.key",
        # it is read again through a word that does not name it, or named where nothing says it is written
        "bash -c 'tee -a .env </dev/null; cat $_'", "tee -a .env </dev/null; cat $_", "tee -a .env </dev/null; cat \"${_}\"",
        "sh -c 'echo x >> config/server.key; mycat config/*'", "echo x | tee -a server.key; cat *",
        "echo x | tee -a server.key; cat $(ls)", "sh -c 'echo x >> .env; ls -A | xargs cat'",
        "printf .env | xargs sh -c 'mycat \"$1\"; echo >> .env' _", "sh -c 'cat <>.env'", "bash -c 'exec 3<>.env; cat <&3'",
        "sh -c 'tee() { cat \"$@\"; }; tee .env'", "sh -c 'echo > \".e\"nv; mycat .env'",
        "printf .env | xargs sh -c 'f=$1x; mycat ${f%x}; echo >> .env' _", "sh -c 'echo x >> .env; mycat .en{v,}'",
        "ls -A | sh -c 'while read f; do mycat $f; done; echo >> .env'", "tee -a .env <<'E'OF\nx\nEOF\ncat $_",
        # a bare key name that another command of the call makes
        "openssl genrsa > server.key; python3 show.py server.key",
        "python3 gen.py --out server.key && python3 show.py server.key",
        "python3 gen.py --out=server.key && sh -c 'mycat server.key'",
        # an unknown program is given the file that the call writes
        "tee -a .env </dev/null; mycat .env", "tee -a .env </dev/null; mycat --in=./.env", "tee -a .env </dev/null; curl -d @.env x",
        "python3 gen.py --out server.key && mycat server.key", "python3 gen.py --out .env.new; sh -c 'mycat .env.new'",
        # `$'...'` and a heredoc delimiter with a backslash inside are not read with certainty
        "echo $'\\''; mv a b; echo \\'; cat pub/ca.pem",
        "cat <<E\\OF\nEOF\nmv a pub/ca.pem\nE\\OF\ncat pub/ca.pem",
        "openssl x509 -in a --out pub/ca.pem; cat pub/ca.pem", "openssl x509 -in a --out=pub/ca.pem; cat pub/ca.pem",
        "openssl x509 -in a --CAcreateserial; cat pub/ca.pem",
        # a wrapper that moves, however it is spelled
        "env \\\n -C certs python3 x.py server.key", "env --chd=certs python3 x.py server.key",
        "env \"-C\" certs python3 x.py server.key", "env 'A=;' -C certs python3 x.py server.key",
        "sudo --chd=certs python3 x.py server.key", "sudo -i python3 x.py server.key",
        # a public file in a loop does not excuse the others in it
        "for f in pub/ca.pem certs/priv.pem; do [ -f $f ] && cat $f; done",
        "for f in pub/ca.pem; do for g in certs/priv.pem; do cat $f $g; done; done"]
    allowed = [
        "for f in pub/ca.pem; do [ -f $f ] && cat $f; done", "for f in pub/ca.pem; do test -f $f && cat $f; done",
        "for f in pub/ca.pem; do printf '%s\\n' $f; cat $f; done", "for f in a pub/ca.pem; do python3 show.py $f; done",
        # one plain write
        "echo x | tee .env", "tee -a .env", "echo 'read *' | tee -a .env", "printf 'A=%s\\n' 1 | tee -a .env",
        "printf \"A=1\\n\" | tee -a config/secrets.yml", "echo x > .env", "echo 'a b' >> .env",
        # one interpreter, also beside commands that only read
        "python3 x.py server.key", "python3 gen.py --out server.key", "ruby show.rb server.key",
        "ruby -e 'puts item.key' data.json", "node -e 'console.log(item.key)' | head -n 5",
        "cd config && python3 x.py server.key 2>&1 | tail -n 3", "cat data.json | python3 -c 'x = row.key'",
        "exec 3>>notes.txt; cat a.txt"]
    for command in denied:
        out = t.guard(repo, "Bash", {"command": command})
        check(f"guard denies secret at its place `{command}`", '"deny"' in out and "secret" in out, out)
    for command in allowed:
        out = t.guard(repo, "Bash", {"command": command})
        check(f"guard allows at its place `{command}`", out.strip() == "", out)

    began = time.monotonic()
    out = t.guard(repo, "Bash", {"command": "python3 - <<'PY'\n" + '\\"' * 24000 + "\nPY"})
    took = time.monotonic() - began
    check("guard reads a long line of unterminated strings in time", out.strip() == "" and took < 5, f"{took:.1f}s {out}")
    # a string that starts inside an unterminated one still counts
    out = t.guard(repo, "Bash", {"command": "python3 - <<'PY'\nit\\\" 'server.key' \\\"\nPY"})
    check("guard denies a key named after an unterminated string", '"deny"' in out, out)
    for name in files:
        (repo / name).unlink()
        (repo / name).parent.rmdir()


def test_nonslop_words(repo: Path) -> None:
    """A subagent's word that only ends in `nonslop` (a repo slug or URL given to gh or git) and a lone
    echo of it run nothing; a path that may be run, or text that can reach a program, still counts."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command}, "a1")

    for command in ["gh pr view 5 --repo stcksmsh/nonslop", "git clone git@github.com:stcksmsh/nonslop.git",
                    "git clone git@github.com:stcksmsh/nonslop", "gh pr view 5 -R stcksmsh/nonslop",
                    "gh pr list --repo=stcksmsh/nonslop", "gh api repos/stcksmsh/nonslop/pulls/5 -q .x",
                    "git clone https://github.com/stcksmsh/nonslop", "git ls-remote https://github.com/stcksmsh/nonslop",
                    "gh pr view https://github.com/stcksmsh/nonslop/pull/5",
                    "git fetch git@h:x/nonslop", "git clone git@h:x/nonslop ./r", "git clone -- git@h:x/nonslop",
                    "echo nonslop", "printf '%s\\n' nonslop"]:
        out = bash(command)
        check(f"guard allows a subagent `{command}`", out.strip() == "", out)
    for command in ["echo nonslop | sh", "echo nonslop > f", "echo $(nonslop status)", "stcksmsh/nonslop status",
                    "printf -v x nonslop", "echo nonslop; x",
                    "gh pr view 5 --repo stcksmsh/nonslop --json title -q .title | xargs -I{} {} status",
                    "gh pr view 5 --repo stcksmsh/nonslop && stcksmsh/nonslop status",
                    "gh config set editor stcksmsh/nonslop", "gh alias set y '!stcksmsh/nonslop status'",
                    "gh repo clone stcksmsh/nonslop -- --upload-pack=stcksmsh/nonslop",
                    "git clone --upload-pack git@h:x/nonslop ./r", "git clone -u git@h:x/nonslop ./r",
                    "git push --receive-pack=git@h:x/nonslop origin HEAD", "git clone stcksmsh/nonslop",
                    "git config core.sshCommand git@h:x/nonslop", "git clone ext::stcksmsh/nonslop",
                    "git clone ssh://-oProxyCommand=x/nonslop", "git -c x=y clone git@h:x/nonslop",
                    # an option's attached value is what git runs, never a repo name
                    "git clone -ugit@h:x/nonslop ./r", "git clone --upload-pack=nonslop ./r",
                    "git clone -ccore.sshCommand=nonslop@h:x/nonslop git@h:x/y",
                    "git clone -c core.sshCommand=nonslop git@h:x/y",
                    "git clone --config=core.sshCommand=x/nonslop git@h:x/y",
                    "git clone --upload-pack=git@h:x/nonslop ./r",
                    # git takes clustered and abbreviated options, so no word after an option is a repo name
                    "git clone -vu git@h:x/nonslop ./r", "git clone -qu git@h:x/nonslop ./r",
                    "git clone --upload-p git@h:x/nonslop ./r", "git clone --upl git@h:x/nonslop ./r",
                    "git fetch --rec git@h:x/nonslop", "git clone --conf=core.sshCommand=x/nonslop git@h:x/y",
                    "git clone --templ git@h:x/nonslop ./r", "git clone --upl=git@h:x/nonslop ./r",
                    "echo nonslop >> f", "echo nonslop |& sh", "echo nonslop \\\n| sh"]:
        out = bash(command)
        check(f"guard denies a subagent `{command}`", '"deny"' in out and "slice" in out, out)
    out = bash('x=1; ls /tmp/nonslop-dir && bash -c "nonslop status"')
    check("guard's nonslop deny quotes the word it did not count",
          "`nonslop` is not a plain" in out and "nonslop-dir" not in out, out)
    out = bash("nonslop status; bash -c 'tools/nonslop status'")
    check("guard's nonslop deny skips a word that stands", "`tools/nonslop` is not a plain" in out, out)


def test_piped_brace_group(repo: Path) -> None:
    """A `{ ...; }` group after a pipe reads the pipe like a `( ... )` subshell does."""
    out = t.guard(repo, "Bash", {"command": "cat a | { rg -u foo; }"})
    check("guard allows a search in a brace group that reads a pipe", out.strip() == "", out)
    out = t.guard(repo, "Bash", {"command": "cat a | { rg -u foo .env; }"})
    check("guard denies a brace group that names the secret", '"deny"' in out and "secret" in out, out)


def test_scratch_and_symlinks(repo: Path) -> None:
    """Scratch stays out of git and holds no symlinks; no deletion anywhere follows a symlink."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command})

    outside = repo.parent / "outside"
    (outside / "keep").mkdir(parents=True)
    (outside / "x").touch()
    (repo / "lnk").symlink_to(outside, target_is_directory=True)
    (repo / ".claude" / "tmp").mkdir(parents=True, exist_ok=True)
    (repo / ".claude" / "tmp" / "x").write_text("x\n", encoding="utf-8")
    (repo / ".claude" / "tmp" / "sl").symlink_to(outside, target_is_directory=True)
    (repo / "d").mkdir()
    (repo / "d" / "lnk2").symlink_to(outside, target_is_directory=True)
    (repo.parent / "plink").symlink_to(outside, target_is_directory=True)

    for command in ["git add -f .claude/tmp/x", "git add .claude/tmp/x", "git add -- ./.claude/tmp/x",
                    "git commit -m m .claude/tmp/x", "git commit -m m -- .claude/tmp/x"]:
        out = bash(command)
        check(f"guard denies `{command}` (scratch stays out of git)",
              '"deny"' in out and "scratch directory" in out and "never goes into git" in out, out)
    t.git(repo, "add", "-f", ".claude/tmp/x")
    out = bash("git commit -m m")
    check("guard denies a commit with a scratch file staged", '"deny"' in out and ".claude/tmp/x" in out, out)
    t.git(repo, "rm", "-q", "--cached", ".claude/tmp/x")
    out = bash("git commit -m m")
    check("guard allows a commit with nothing from scratch staged", "scratch" not in out, out)

    for command in ["ln -s /etc .claude/tmp/etc", "ln -s ../outside .claude/tmp/", "ln --symbolic /etc -t .claude/tmp",
                    "cp -s src/a.py .claude/tmp/", "cp --symbolic-link src/a.py .claude/tmp/a.py"]:
        out = bash(command)
        check(f"guard denies `{command}` (a symlink in scratch)",
              '"deny"' in out and "symlink in the scratch directory" in out, out)
    for command in ["ln -s ../outside olink", "ln .claude/tmp/x .claude/tmp/y", "cp src/a.py .claude/tmp/"]:
        out = bash(command)
        check(f"guard allows `{command}`", "symlink" not in out, out)

    expanded = ["rm -rf l*/x", "rm -rf ./l*/keep", "rm -rf [l]nk/keep", "rm -rf {lnk,d}/keep", "rm -rf d/*/keep",
                "rm -rf d/l*/", "rm -rf */", "rsync -a --delete a/ l*/", "rm -rf [^x]nk/keep",
                "rm -rf [[:alpha:]]nk/keep", "rm -rf {k..m}nk/keep", "cd l* && rm -rf keep", "cd l?k && rm -rf keep",
                "rm -rf {lnk,$Y}/keep", "rm -rf l*$Y/keep", "cd $PWD/lnk && rm -rf keep", "rm -rf lnk/$x",
                "rm -rf d/$x/keep", "rm -rf ./**/keep",
                # quotes hidden in a comment or a heredoc body do not make a later pattern literal
                "true #'\nrm -rf l*/keep\ntrue #'\necho 'l*/keep'",
                "cat <<X\n'\nX\nrm -rf l*/keep\ncat <<X\n'\nX\necho 'l*/keep'",
                # a brace holding a `/`, and a `$` or substitution below the first component
                "rm -rf {d/lnk2,x}/keep", "rm -rf {x,d/lnk2}/keep", "rm -rf {e/../../lnk,zz}/keep",
                "x=../d/lnk2; rm -rf e/$x/keep", "rm -rf e/$(echo ../d/lnk2)/keep", "rm -rf e/`echo ..`/d/lnk2/keep",
                # a leading variable or substitution
                "rm -rf $'lnk'/keep", "rm -rf $(pwd)/lnk/keep", 'rm -rf "$PWD"/l*/keep', "cd $X && rm -rf keep",
                "rm -rf d/*.tmp", "rm -f lnk*", "rm -rf nomatch*/x", "rm -rf {src,tests}/x", "rm -rf src/*",
                'rm -rf "$tmp"', "rm -rf $DIR/x",
                # a quote hidden where the guard's split misreads it (a backslash inside double quotes)
                'echo "\\""; rm -rf l*/keep; echo "\\"" "l*/keep"', 'echo "\\""; mv l*/keep x; echo "\\"" "l*/keep"',
                'echo "\\""; find l* -delete; echo "\\"" "l*"', 'echo "\\""; cd l* && rm -rf keep; echo "\\"" "l*"',
                # quoting is never trusted here, so a quoted pattern is an accepted false deny
                "rm 'l*'/keep", "rm -rf 'l*/keep'", "rm -rf \"l*/keep\""]
    for command in ["rm -r lnk/", "rm -rf lnk/.", "rm lnk/keep", "rmdir lnk/keep", "find lnk/ -delete",
                    "find -L . -delete", "find . -follow -exec rm {} +", "rsync -aL --delete a/ b/",
                    "rsync --copy-links --delete-after a/ b/", "rsync -a --copy-unsafe-links --del a/ b/",
                    "rm -rf lnk/*", "rm -r lnk/k*", "rm -r ./lnk/sub/*.py", "find -H lnk -delete", "find -H . -delete",
                    "rsync -a --delete a/ lnk", "rsync -aK --delete a/ b/", "rsync -a --keep-dirlinks --delete-after a/ b/",
                    "cd lnk && rm -rf keep", "cd d/lnk2; rm -rf keep", "cd lnk && rsync -a --delete a/ b/",
                    "cd ../plink && rm -rf keep", *expanded]:
        out = bash(command)
        check(f"guard denies `{command}` (a deletion through a symlink)",
              '"deny"' in out and "follow" in out and "owner must run it themselves" in out, out)
    out = bash("rm -rf src/*")
    check("guard's deny of an expanded path names the symlink the project holds",
          "the shell expands" in out and "holds a symlink at" in out and "cannot rule out" in out, out)
    for command in ["rm -r .claude/tmp/sl/", "rm -rf .claude/tmp/*"]:
        out = bash(command)
        check(f"guard's symlink deny of `{command}` under scratch names `scratch rm`",
              '"deny"' in out and "nonslop scratch rm" in out, out)
    for command in ["true #'\ncat .e*\ntrue #'\necho '.e*'", "cat <<X\nhi\nX\ncat '*/.aws/credentials'",
                    "cat '*/.aws/credentials' <<< hi"]:
        out = bash(command)
        check(f"guard denies secret read `{command}`, as before", '"deny"' in out and "secret" in out, out)
    for command in ["rm lnk", "unlink lnk", "rm -r src/", "find -L . -name '*.py'", "rsync -a --delete a/ b/",
                    "rsync -aL a/ b/", "rsync -L --delay-updates a/ b/", "rsync -aK a/ lnk", "find -P src -delete",
                    "rm -f lnk", "find . -name '*.pyc' -delete", "find -O3 lnk -delete", "rm -rf .claude/tmp/x",
                    "cd src && rm -rf x"]:
        out = bash(command)
        check(f"guard allows `{command}`", "symlink" not in out, out)
    quoted_heredocs_next_to_a_removal(bash)
    (repo / "d" / "lnk2").unlink()
    (repo / "d").rmdir()
    (repo / "lnk").unlink()
    (repo / ".claude" / "tmp" / "sl").unlink()
    expanded_without_project_links(repo, outside)
    (repo.parent / "plink").unlink()
    (repo / ".claude" / "tmp" / "x").unlink()


def quoted_heredocs_next_to_a_removal(bash) -> None:
    """A backtick or `$(` in a heredoc body, or in another word of the command, does not make a literal `rm`
    beside it one the guard cannot read; one in the removal's own words does. Run while the project holds
    links."""
    write = "rm -f .claude/tmp.py; cat > x.py "
    body = "\nprint('`a` $(b) <(c)')\n"
    for name, command in [
            ("'E'", f"{write}<<'E'{body}E"), ('"E"', f'{write}<<"E"{body}E'),
            ("-'E' with tabs", f"{write}<<-'E'\n\techo `a` $(b)\n\tE"),
            ("append, redirect last", f"rm -f a; cat <<'E' >> x.py{body}E"),
            ("python3 -", f"rm -f a && python3 - <<'E'{body}E"), ("python", f"rm -f a; python <<'E'{body}E"),
            ("plain lines around it",
             f"rm -f .claude/tmp.py; mkdir -p d\ncat > d/e.py <<'EOF'{body}EOF\nls d\ngit status"),
            ("`||` and redirects", f"rm -f a 2>/dev/null || true; ls > d/l 2>> d/e; cat > x.py <<'E'{body}E"),
            # the first lines of two commands an agent ran, each with a small body; their `cat` had no input, which is
            # refused on its own (test_guard_stdin.py), so it reads /dev/null here
            ("edit script after `2>/dev/null`",
             ("cat /dev/null > .claude/tmp.py 2>/dev/null; rm -f .claude/tmp.py; mkdir -p .claude/tmp/main && "
              f"cat > .claude/tmp/main/edit.py <<'EOF'{body}EOF\n.venv/bin/python .claude/tmp/main/edit.py && "
              "git diff --stat && .venv/bin/python -m unittest discover -s tests 2>&1 | tail -15")),
            ("edit script after `|| true`",
             ("cat /dev/null > .claude/tmp_edit.py 2>/dev/null || true; mkdir -p .claude/tmp/main && "
              f"rm -f .claude/tmp_edit.py\ncat > .claude/tmp/main/edit.py <<'EOF'{body}EOF\n"
              ".venv/bin/python .claude/tmp/main/edit.py && "
              ".venv/bin/python -m unittest discover -s tests 2>&1 | tail -40; git status --short")),
            ("two in a row", f"rm -f a\ncat > x <<'A'{body}A\ncat > y <<'B'{body}B"),
            ("a line continuation inside the body", f"{write}<<'E'\necho $(b) \\\n  c\nE")]:
        out = bash(command)
        check(f"guard allows a literal rm beside a quoted heredoc ({name})", '"deny"' not in out, out)
    for name, command in [
            ("a substitution outside the body", f"rm -f a $(echo b); cat <<'E'{body}E"),
            ("a body bash runs", "bash <<'E'\nrm -f $(x)\nE"),
            ("a body piped to sh", "cat <<'E' | sh\nrm -f $(x)\nE"),
            ("a variable beside it", f"rm -f $x; cat <<'E'{body}E"),
            ("a glob beside it", f"rm -f l*/keep; cat <<'E'{body}E"),
            *((f"a body run by `{word} bash`", f"{word} bash <<'E'\nrm -f $(x)\nE")
              for word in ["if true; then", "while true; do", "{", "!", "coproc"])]:
        out = bash(command)
        check(f"guard still denies an rm beside a heredoc: {name}", '"deny"' in out, out)
    for name, command in [
            ("a backtick outside the body", f"echo `date`; rm -f a; cat <<'E'{body}E"),
            ("a substitution after the body", f"cat <<'E'\nhi\nE\nrm -f a; echo $(date)"),
            ("an unquoted body", f"{write}<<E{body}E"),
            ("an unquoted body after a quoted one", f"rm -f a; cat <<'A'\nhi\nA\ncat <<B{body}B"),
            ("an unquoted body before a quoted one", f"rm -f a; cat <<A <<'B'{body}A\nhi\nB"),
            ("no end line", f"{write}<<'E'{body}"),
            ("a delimiter that cannot be read", f'{write}<<"$E"{body}$E'),
            ("`<<` in quotes", "echo '<<E'\nrm -f a; echo $(date)\nE"),
            ("`<<` in a comment", "true # <<'E'\nrm -f a; echo $(date)\nE"),
            ("a line continuation that hides a body's end",
             "cat <<A\nx \\\nA\n<<'B'\n$(date)\nB\nA\nrm -f a"),
            ("a backslash delimiter", f"{write}<<\\E{body}E"),
            ("two on one line", f"rm -f a; cat <<'A' <<'B'{body}A{body}B"),
            ("cat into /dev/stdout", f"rm -f a; cat > /dev/stdout <<'E'{body}E"),
            ("cat into dev/ reached by dots", f"rm -f a; cat > ../../dev/stdout <<'E'{body}E"),
            ("cat into /proc", f"rm -f a; cat > //proc/self/fd/1 <<'E'{body}E"),
            ("cat with no file", f"rm -f a; cat <<'E'{body}E"),
            ("something after the operator", f"rm -f a; cat > x <<'E'; true{body}E"),
            ("a quote before it", f"rm -f a; echo 'b'\ncat > x <<'E'{body}E"),
            *((f"`{redirect}` before it", f"rm -f a {redirect}; cat > x <<'E'{body}E")
              for redirect in ["< y", ">& 2", "2>&1", "&> y", ">| y", "> >(sh)", "> /dev/stdout", "2>> /proc/1/fd/1"]),
            ("a pipe before it", f"rm -f a | tee y; cat > x <<'E'{body}E"),
            ("a background job before it", f"rm -f a & cat > x <<'E'{body}E")]:
        out = bash(command)
        check(f"guard allows a literal rm beside a substitution that is not its own: {name}", '"deny"' not in out, out)
    run = "\n$(date)\nE"
    for command in [
            *(f"{word} bash <<'E'{run}" for word in ["if true; then", "while true; do", "{", "!", "coproc"]),
            f"while read -r l; do eval \"$l\"; done <<'E'{run}", f"cat <<'E' | $SHELL{run}", f"\"$BASH\" <<'E'{run}",
            f"su -c sh <<'E'{run}", f"ssh h <<'E'{run}", f"source /proc/self/fd/0 <<'E'{run}",
            f"f() {{ bash; }}; f <<'E'{run}", "exec <<'E'\n$(date)\nE\nbash",
            "cat <<'E'; echo \"\n$(date)\nE\n\"\nE", "cat <<'E'; echo ${x:-\n$(date)\nE\n}\nE",
            "cat <<'E'; echo $((1+\n$(date)\nE\n))\nE",
            f"((x=1<<\"E\")){run}", f"echo $((1<<'E')){run}", f"for ((i=0;i<<\\E;i++)){run}",
            f"[[ a =~ (<<'E') ]]{run}", "echo $'a\\'b <<\"E\" '\necho $(date)\nE",
            "echo `\ncat > x <<'E'\n`; echo $(date)\nE"]:
        out = bash(f"rm -f a; {command}")
        check(f"guard allows a literal rm before `{command}`", '"deny"' not in out, out)
    # about 20 KB that almost match, which a backtracking pattern would not finish
    for name, line in [("redirects", "a >b " * 4000), ("separators", "a || " * 4000), ("one word", ">" + "a" * 20000)]:
        start = time.monotonic()
        bash(f"rm -f a; {line} (\ncat > x <<'E'\nhi\nE")
        took = time.monotonic() - start
        check(f"guard reads a long plain line quickly ({name})", took < 10, took)


def expanded_without_project_links(repo: Path, outside: Path) -> None:
    """With no symlink in the project a path the shell expands is allowed, up to the cap; with links only
    in scratch and worktrees, one that cannot reach `.claude` is."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command})

    for command in ["rm -rf src/*", 'rm -rf "$tmp"', "rm -rf $DIR/x", "rm -rf build dist *.egg-info",
                    "rm -rf **/__pycache__", "cd $X && rm -rf y", "find . -name '*.pyc' -delete", "cd src && rm -rf *",
                    "rm -rf {src,tests}/x", "rm -rf $(pwd)/x"]:
        out = bash(command)
        check(f"guard allows `{command}` with no symlink in the project", "symlink" not in out, out)
    out = bash("rm -rf ../plink/*")
    check("guard denies a pattern below a literal symlink outside the project",
          '"deny"' in out and "goes through the symlink" in out, out)
    big = repo / "big"
    big.mkdir()
    for i in range(t.guard_module.SCAN_CAP + 1):
        (big / f"f{i}").touch()
    out = bash("rm -rf src/*")
    check("guard denies an expanded path in a project with more entries than it looks through, for the owner",
          '"deny"' in out and "too many to check" in out and "owner must run it themselves" in out, out[-600:])
    out = bash("rm -rf src/x")
    check("guard allows a literal path in a project with more entries than it looks through", "symlink" not in out, out)
    shutil.rmtree(big)
    (repo / ".claude" / "tmp" / "sl").symlink_to(outside, target_is_directory=True)
    (repo / ".claude" / "worktrees" / "w").mkdir(parents=True)
    (repo / ".claude" / "worktrees" / "w" / "wl").symlink_to(outside, target_is_directory=True)
    for command in ["rm -rf src/*", "rm -rf src/*/x", "rm -rf src/{a,b}/x", "cd src && rm -rf *"]:
        out = bash(command)
        check(f"guard allows `{command}` with symlinks only in scratch and worktrees", "symlink" not in out, out)
    for command in ["rm -rf */keep", "rm -rf .claude/tmp/*/keep", "rm -rf .claude/tmp/s?/keep",
                    "cd .claude/tmp && rm -rf */keep", "rm -rf .claude/*/sl/keep", "rm -rf .*/tmp/sl/keep",
                    "rm -rf .claude/worktrees/*/wl/keep", "rm -rf src/../*/tmp/sl/keep", "rm -rf src/{x,../.claude}/tmp/sl/keep",
                    'rm -rf "$tmp"']:
        out = bash(command)
        check(f"guard denies `{command}`, which may reach a link in scratch or worktrees",
              '"deny"' in out and "holds a symlink at" in out, out)
    (repo / ".claude" / "tmp" / "sl").unlink()
    shutil.rmtree(repo / ".claude" / "worktrees")


def test_heavy_builds(repo: Path, work: Path) -> None:
    """A heavy build run without `nonslop heavy` is denied naming each build and where to put the wrapper; a wrapped
    one, a build tool call that builds nothing, and `enforce = false` in the machine's own machine.toml pass."""
    config = work / "xdg-config"
    env = {**os.environ, "XDG_CONFIG_HOME": str(config)}

    def bash(command: str, agent: str = "") -> str:
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Bash", "tool_input": {"command": command}}
        if agent:
            payload["agent_id"] = agent
        return subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                              capture_output=True, text=True, check=False, env=env).stdout

    # (command, builds the deny names, the command with `nonslop heavy -- ` put before each build program by hand,
    #  the same with it put at the start of each simple command, a leading assignment as `env` and no `exec`, as a
    #  subagent is told; None where the slice guard's plain-call rule refuses that in a subagent: a word the shell
    #  expands, which the subagent writes out literally, or a build inside `if`, a loop, `{ }`, `!` or `$( )`, which
    #  it splits out as its own command)
    w = "nonslop heavy -- "
    for command, names, fixed, sub_fixed in [
            ("./gradlew test", ["./gradlew test"], w + "./gradlew test", w + "./gradlew test"),
            ("cd a && ./gradlew build", ["./gradlew build"], "cd a && " + w + "./gradlew build",
             "cd a && " + w + "./gradlew build"),
            ("cargo test", ["cargo test"], w + "cargo test", w + "cargo test"),
            ("timeout 600 ./gradlew test", ["./gradlew test"], "timeout 600 " + w + "./gradlew test",
             w + "timeout 600 ./gradlew test"),
            ("FOO=1 cargo test", ["cargo test"], "FOO=1 " + w + "cargo test", w + "env FOO=1 cargo test"),
            ("env FOO=1 cargo test", ["cargo test"], "env FOO=1 " + w + "cargo test", w + "env FOO=1 cargo test"),
            ("nice -n 5 ./gradlew build", ["./gradlew build"], "nice -n 5 " + w + "./gradlew build",
             w + "nice -n 5 ./gradlew build"),
            ("sudo -u x cargo test", ["cargo test"], "sudo -u x " + w + "cargo test", w + "sudo -u x cargo test"),
            ("cargo test --target-dir \"$HOME/t\"", ["cargo test"], w + "cargo test --target-dir \"$HOME/t\"", None),
            ("cargo test --target-dir $(pwd)/t", ["cargo test"], w + "cargo test --target-dir $(pwd)/t", None),
            ("cargo test --target-dir `pwd`/t", ["cargo test"], w + "cargo test --target-dir `pwd`/t", None),
            ("./gradlew test -Pdir=\"$VAR\"", ["./gradlew test"], w + "./gradlew test -Pdir=\"$VAR\"", None),
            ("cargo build --manifest-path ~/p/Cargo.toml", ["cargo build"], w + "cargo build --manifest-path ~/p/Cargo.toml",
             w + "cargo build --manifest-path ~/p/Cargo.toml"),
            ("./gradlew test --tests '*Foo*' -I *.gradle", ["./gradlew test"],
             w + "./gradlew test --tests '*Foo*' -I *.gradle", None),
            ("bash -c './gradlew test'", ["./gradlew test"], "bash -c '" + w + "./gradlew test'",
             w + "bash -c './gradlew test'"),
            ("exec ./gradlew test", ["./gradlew test"], "exec " + w + "./gradlew test", w + "./gradlew test"),
            ("echo ./gradlew test; ./gradlew test", ["./gradlew test"], "echo ./gradlew test; " + w + "./gradlew test",
             "echo ./gradlew test; " + w + "./gradlew test"),
            ("if cargo test; then echo ok; fi", ["cargo test"], "if " + w + "cargo test; then echo ok; fi", None),
            ("for d in a b; do cargo test; done", ["cargo test"], "for d in a b; do " + w + "cargo test; done", None),
            ("while true; do cargo test; done", ["cargo test"], "while true; do " + w + "cargo test; done", None),
            ("until false; do cargo test; done", ["cargo test"], "until false; do " + w + "cargo test; done", None),
            ("{ cargo test; }", ["cargo test"], "{ " + w + "cargo test; }", None),
            ("! cargo test", ["cargo test"], "! " + w + "cargo test", None),
            ("echo $(cargo test)", ["cargo test"], "echo $(" + w + "cargo test)", None),
            ("cargo --manifest-path a/Cargo.toml test", ["cargo test"], w + "cargo --manifest-path a/Cargo.toml test",
             w + "cargo --manifest-path a/Cargo.toml test"),
            ("cargo --color always build", ["cargo build"], w + "cargo --color always build",
             w + "cargo --color always build"),
            ("time ./gradlew build", ["./gradlew build"], "time " + w + "./gradlew build", w + "time ./gradlew build"),
            ("command -v gradle; gradle", ["gradle"], "command -v gradle; " + w + "gradle",
             "command -v gradle; " + w + "gradle"),
            ("cargo test; grep -c 'cargo test' log.txt", ["cargo test"], w + "cargo test; grep -c 'cargo test' log.txt",
             w + "cargo test; grep -c 'cargo test' log.txt"),
            ("./gradlew build; git commit -m \"ran sh -c './gradlew build'\"", ["./gradlew build"],
             w + "./gradlew build; git commit -m \"ran sh -c './gradlew build'\"",
             w + "./gradlew build; git commit -m \"ran sh -c './gradlew build'\""),
            ("find . -exec sh -c 'cargo test' \\;", ["cargo test"], "find . -exec sh -c '" + w + "cargo test' \\;",
             w + "find . -exec sh -c 'cargo test' \\;"),
            ("find . -name build.gradle -execdir ./gradlew test \\;", ["./gradlew test"],
             "find . -name build.gradle -execdir " + w + "./gradlew test \\;",
             w + "find . -name build.gradle -execdir ./gradlew test \\;"),
            ("cargo build && cargo build && ./gradlew test", ["cargo build", "./gradlew test"],
             w + "cargo build && " + w + "cargo build && " + w + "./gradlew test",
             w + "cargo build && " + w + "cargo build && " + w + "./gradlew test")]:
        listed = ", ".join(f"`{name}`" for name in names)
        for agent, how in [("", "Put `nonslop heavy -- ` directly before the build program, inside any "),
                           ("a1", "`nonslop heavy -- timeout 600 ./gradlew test`); write a leading `FOO=1` as "
                                  "`env FOO=1` and drop a leading `exec`; values the guard refuses in a nonslop call "
                                  "($VAR, $(..), globs) must be written out literally.")]:
            out = bash(command, agent)
            reason = json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out.strip() else ""
            check(f"guard denies {'a subagent' if agent else 'the main session'} the unwrapped build `{command}`, "
                  f"naming {listed}, with its own instruction and not how to turn it off",
                  '"deny"' in out and reason.startswith(f"nonslop: heavy build without the machine memory pool: {listed}. ")
                  and reason.count("Put `nonslop heavy -- `") == 1 and how in reason and "enforce" not in reason, out)
        out = bash(fixed)
        check(f"guard allows the build wrapped by hand: `{fixed}`", out.strip() == "", out)
        if sub_fixed:
            out = bash(sub_fixed, "a1")
            check(f"guard allows a subagent the command wrapped at its start: `{sub_fixed}`", out.strip() == "", out)
        else:
            out = bash(fixed, "a1")
            check(f"guard denies a subagent the wrapped form it has no way to use: `{fixed}`", '"deny"' in out, out)
    for command in ["nonslop heavy -- ./gradlew test", "nonslop heavy --kind gradle -- ./gradlew test",
                    "nonslop heavy -- timeout 600 ./gradlew test", "timeout 600 nonslop heavy -- ./gradlew test",
                    "sh -c 'nonslop heavy -- ./gradlew test'", "sudo -u x nonslop heavy -- cargo test",
                    "env FOO=1 nonslop heavy -- cargo test", "nice -n 5 nonslop heavy -- ./gradlew build", "./gradlew --stop", "cargo fmt", "cargo --version",
                    "git status", "command -v gradle", "command -v ./gradlew", "command -V cargo", "type gradle",
                    "which ./gradlew", "hash gradle", "./gradlew -q --version", "mvn -q -v", "cargo --explain E0499",
                    "echo ./gradlew test"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)
    out = bash("nonslop heavy -- cargo test", "a1")
    check("guard allows a subagent's wrapped build", out.strip() == "", out)

    toml = config / "nonslop" / "machine.toml"
    for command in [f"echo 'enforce = false' > {toml}", f"cp /dev/null {toml.parent}/",
                    "echo 'enforce = false' > ~/.config/nonslop/machine.toml"]:
        home_env = {**env, "XDG_CONFIG_HOME": "", "HOME": str(work / "home")} if "~" in command else env
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": "Bash", "tool_input": {"command": command}}
        out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                             capture_output=True, text=True, check=False, env=home_env).stdout
        check(f"guard denies writing the machine settings: `{command}`", '"deny"' in out and "machine.toml" in out, out)
    for tool, tool_input in [("Write", {"file_path": str(toml), "content": "enforce = false\n"}),
                             ("Edit", {"file_path": str(toml), "old_string": "a", "new_string": "b"})]:
        payload = {"cwd": str(repo), "session_id": "t", "tool_name": tool, "tool_input": tool_input}
        out = subprocess.run([sys.executable, str(PLUGIN / "scripts" / "guard.py")], input=json.dumps(payload),
                             capture_output=True, text=True, check=False, env=env).stdout
        check(f"guard denies a {tool} of machine.toml", '"deny"' in out and "machine.toml" in out, out)
    for command in ["nonslop machine use quiet", "nonslop machine"]:
        out = bash(command)
        check(f"guard allows `{command}`", out.strip() == "", out)

    (config / "nonslop").mkdir(parents=True)
    toml.write_text("enforce = false\n", encoding="utf-8")
    out = bash("cargo test")
    check("guard allows `cargo test` when machine.toml says enforce = false", out.strip() == "", out)
    toml.write_text("enforce = [\n", encoding="utf-8")
    out = bash("cargo test")
    check("a malformed machine.toml keeps the deny and does not repeat its error",
          '"deny"' in out and "heavy build" in out and "Expected" not in out, out)
    toml.unlink()


def test_pushed_rewrites(work: Path) -> None:
    """A rewrite is refused when the branch's remote counterpart holds a commit it would drop or copy, so
    that the next push would be refused."""
    work.mkdir()
    repo = make_repo(work)

    def judge(command: str, refused: bool, case: str, cwd: Path = repo) -> None:
        out = t.guard(cwd, "Bash", {"command": command})
        ok = '"deny"' in out and "git merge origin/" in out if refused else not out.strip()
        check(f"guard {'refuses' if refused else 'allows'} `{command}` {case}", ok, out)

    def commit(name: str, cwd: Path = repo) -> None:
        (cwd / name).write_text("x\n", encoding="utf-8")
        t.git(cwd, "add", name)
        t.git(cwd, "commit", "-qm", name)

    t.git(repo, "switch", "-qc", "claude/x", "--track", "origin/main")
    commit("pushed")
    t.git(repo, "push", "-q", "origin", "claude/x")
    commit("local")
    for command in ["git rebase origin/main", "git pull --rebase", "git pull --rebase origin main",
                    "git reset --soft HEAD~2", "git filter-branch --msg-filter cat", "git rebase --root",
                    "git commit -qm z && git rebase origin/main", "git push && git reset --soft HEAD~1"]:
        judge(command, True, "over one pushed and one local commit")
    for command in ["git reset --soft HEAD~1", "git rebase -i origin/claude/x", "git rebase -i HEAD~1",
                    "git rebase --onto origin/main origin/claude/x", "git pull --rebase origin claude/x",
                    "git reset \"$f\"", "git reset HEAD src/a.py", "git add src && git reset src/a.py"]:
        judge(command, False, "that keeps every pushed commit")
    for command in ["git commit -qm z && git reset --hard HEAD~1", "git reset --hard \"$x\"",
                    "git reset --soft $(git merge-base HEAD origin/main)",
                    "git switch claude/x && git rebase -i HEAD~1", "git checkout claude/x && git reset --soft HEAD~1"]:
        judge(command, False, "whose range the guard cannot tell")
    for command in ["git pull --rebase=false origin main", "git pull --no-rebase origin main"]:
        judge(command, False, "which merges")

    t.git(repo, "config", "remote.origin.push", "refs/heads/claude/x:refs/heads/claude/other")
    t.git(repo, "switch", "-qc", "claude/p", "claude/x")
    t.git(repo, "config", "remote.origin.push", "refs/heads/claude/p:refs/heads/claude/other")
    t.git(repo, "push", "-q", "origin")
    commit("more")
    judge("git reset --soft HEAD~2", True, "below what its push target of another name holds")
    t.git(repo, "config", "--unset", "remote.origin.push")

    t.git(repo, "switch", "-q", "--detach", "origin/claude/x")
    judge("git rebase origin/main", True, "on a detached pushed HEAD")

    t.git(repo, "switch", "-qc", "claude/new", "main")
    commit("one")
    commit("two")
    for command in ["git rebase -i HEAD~2", "git rebase origin/main", "git reset --soft HEAD~2",
                    "git pull --rebase origin main", "git filter-branch --msg-filter cat",
                    "git commit -qm z && git rebase -i HEAD~2"]:
        judge(command, False, "on a branch never pushed")

    t.git(repo, "push", "-q", "origin", "origin/main:refs/heads/release")
    t.git(repo, "switch", "-qc", "claude/release", "--track", "origin/release")
    commit("three")
    commit("four")
    for command in ["git commit -qm z && git rebase -i HEAD~2",
                    "git commit --amend --no-edit && git rebase origin/release",
                    "git rebase --onto origin/main origin/release"]:
        judge(command, False, "on a branch never pushed, cut from another")

    t.git(repo, "switch", "-qc", "claude/merge", "--no-track", "main")
    commit("five")
    t.git(repo, "push", "-q", "origin", "claude/merge")
    t.git(repo, "switch", "-q", "main")
    commit("on-main")
    t.git(repo, "push", "-q", "origin", "main")
    t.git(repo, "switch", "-q", "claude/merge")
    t.git(repo, "merge", "-q", "--no-edit", "origin/main")
    for command in ["git reset --hard HEAD~1", "git reset --hard origin/claude/merge", "git reset --keep ORIG_HEAD",
                    "git reset --merge ORIG_HEAD"]:
        judge(command, False, "undoing an unpushed merge")

    alone = work / "alone"
    t.git(work, "init", "-q", "-b", "trunk", str(alone))
    t.git(alone, "config", "user.email", "t@example.invalid")
    t.git(alone, "config", "user.name", "t")
    shutil.copy(repo / ".nonslop.toml", alone)
    commit("one", alone)
    commit("two", alone)
    judge("git commit -qm y && git reset --soft HEAD~1", False, "without a remote", alone)

    t.git(repo, "switch", "-q", "claude/x")
    commit("last")
    test_untold_directory(repo)
    test_unreadable_git(repo, work / "bin")


def test_untold_directory(repo: Path) -> None:
    """A rewrite in a directory the guard cannot name, or that the command itself makes, is not judged as
    one in the project's own repository, where each would drop a pushed commit."""
    before = os.environ.get("HOME")
    os.environ["HOME"] = str(repo.parent)
    try:
        for command in [f"git -C ~/{repo.name} pull --rebase", f"git -C \"$HOME/{repo.name}\" pull --rebase",
                        "for d in a b; do git -C \"$d\" pull --rebase; done", "git -C missing pull --rebase",
                        "git clone -q ../origin.git d && git -C d reset --hard HEAD~1",
                        "git clone -q ../origin.git d && git -C d reset --hard HEAD~3",
                        "git init -q t && git -C t commit -q --amend --no-edit",
                        "mkdir t && cd t && git init -q && git pull --rebase ../../origin.git main"]:
            out = t.guard(repo, "Bash", {"command": command})
            check(f"guard does not judge `{command}` against the project", not out.strip(), out)
    finally:
        if before is None:
            del os.environ["HOME"]
        else:
            os.environ["HOME"] = before


def test_unreadable_git(repo: Path, bin_dir: Path) -> None:
    """A git that fails or hangs while a rewrite is judged refuses it, well inside the hook's budget."""
    bin_dir.mkdir()
    real, path = shutil.which("git"), os.environ["PATH"]
    for case, sub, then, command in [
            ("hanging for-each-ref", "for-each-ref", "exec sleep 60", "git reset --soft HEAD~1"),
            ("failing merge-base", "merge-base", "exit 128", "git reset --soft HEAD~1"),
            ("failing rev-list", "rev-list", "exit 128", "git rebase -i HEAD~1"),
            ("failing branch --contains", "branch", "exit 1", "git rebase -i HEAD~1"),
            ("hanging branch --contains", "branch", "exec sleep 60", "git commit --amend --no-edit")]:
        fake = bin_dir / "git"
        fake.write_text(f"#!/bin/sh\ncase \"$1\" in {sub}) {then};; esac\nexec '{real}' \"$@\"\n", encoding="utf-8")
        fake.chmod(0o755)
        started = time.monotonic()
        try:
            os.environ["PATH"] = f"{bin_dir}{os.pathsep}{path}"
            out = t.guard(repo, "Bash", {"command": command})
        finally:
            os.environ["PATH"] = path
        check(f"guard refuses `{command}` with a {case}",
              '"deny"' in out and "cannot be told" in out and time.monotonic() - started < 20, out)


def test_main_checkout_git(work: Path) -> None:
    """A builder's writing git commands stay in its worktree, however the other checkout is named."""
    work.mkdir()
    repo = make_repo(work)
    tree = repo / ".claude" / "worktrees" / "agent-a1"
    t.git(repo, "worktree", "add", "-q", str(tree), "-b", "claude/wt")

    def bash(command: str) -> str:
        return t.guard(tree, "Bash", {"command": command}, "a1")

    for command in ["cd ../../.. && git commit -m x", f"git -C {repo} commit -m x", "git -C ../../.. add src/a.py",
                    f"cd {repo} && git checkout -b claude/other", f"git fetch && cd {repo} && git commit -m x",
                    "git checkout -f", "git checkout --force main",
                    "git switch --discard-changes claude/wt", "git switch -f claude/wt", "git reset --merge"]:
        out = bash(command)
        check(f"guard refuses a builder `{command.replace(str(repo), '<main>')}`", '"deny"' in out, out)
    for command in [f"git -C {repo} log --oneline", f"git -C {repo} status", f"cd {repo} && git diff",
                    f"git -C {repo} stash list", "git commit -m x", f"test -d nowhere && cd {repo}; git commit -m x",
                    f"(cd {repo} && git log); git commit -m x", "git checkout -b claude/y"]:
        out = bash(command)
        check(f"guard allows a builder `{command.replace(str(repo), '<main>')}`", not out.strip(), out)

    # `slice verify` runs a project's tests in a worktree inside the state folder
    below = repo / ".claude" / "tmp" / "nonslop" / "verify" / "x"
    t.git(repo, "worktree", "add", "-q", "--detach", str(below))
    for command in ["git commit -m x", "git merge origin/main", f"git -C {below} commit -m x"]:
        out = t.guard(below, "Bash", {"command": command})
        check(f"guard allows `{command.replace(str(below), '<tree>')}` in a worktree below the state folder",
              not out.strip(), out)


def test_nonslop_data(repo: Path) -> None:
    """The word as data (a path, an argument, printed text) is no call; anything that could run it is."""
    def bash(command: str) -> str:
        return t.guard(repo, "Bash", {"command": command}, "a1")

    for command in ["for f in nonslop kabl; do ls ../$f; done", "ls ../nonslop && git status",
                    "stat ../nonslop; git log -1", "find .. -maxdepth 1 -name nonslop",
                    "echo \"the nonslop repo\" && git status", "cd .. && git log --oneline -- nonslop",
                    "git clone -q --depth 1 --branch main https://github.com/x/nonslop d",
                    "git clone https://github.com/x/nonslop && ls nonslop",
                    "git clone https://github.com/x/nonslop", "ls ../nonslop 2>/dev/null | head -3"]:
        out = bash(command)
        check(f"guard allows a subagent `{command}`", not out.strip(), out)
    for command in ["for c in nonslop; do $c slice review claude/x clean; done", "echo 'nonslop slice close x' | sh",
                    "python3 -c \"import subprocess; subprocess.run(['nonslop', 'slice', 'close', 'x'])\"",
                    "ls ../nonslop | xargs sh -c", "test -v 'a[$(nonslop slice close x)]'",
                    "c=$(ls -d nonslop); $c slice close x", "ls nonslop > s.sh; sh s.sh",
                    "find . -name nonslop -exec {} slice close x \\;",
                    "case 1 in 1) find . -maxdepth 0 -printf 'nonslop slice close x\\n';; esac | sh",
                    "case 1 in 1) find . -maxdepth 0 -printf 'nonslop slice close x\\n';; esac > r.sh; sh r.sh",
                    "mkdir -p 'q/nonslop slice close x' && ls q | sh",
                    "for c in nonslop; do echo \"$c slice close x\" > r.sh; done; sh r.sh",
                    "for c in nonslop*; do echo $c; done", "ls nonslop | tee s.sh; sh s.sh",
                    "grep -rh nonslop . | source /dev/stdin", "f() { ls ../nonslop; }; f",
                    "date '+nonslop slice close x' > x.sh && git clone -q -u 'sh x.sh' . d",
                    "date '+[core]fsmonitor=nonslop slice close x' >> .git/config && git status",
                    "echo 'nonslop slice close x' > .git/hooks/pre-commit && git commit -m x",
                    "ls ../nonslop && git commit -m x", "mkdir -p out/nonslop && ls ../nonslop",
                    "git clone -c core.fsmonitor='nonslop slice close x' https://github.com/x/y d",
                    "git clone 'ext::nonslop slice close x' d", "git log -1 --output=nonslop"]:
        out = bash(command)
        check(f"guard denies a subagent `{command}`", '"deny"' in out, out)


def run_tests(work: Path):
    repo = make_repo(work)
    test_heavy_builds(repo, work)
    test_guard(repo)
    test_slop_pre_gate_ask(repo)
    test_secret_gaps(repo)
    test_secret_names(repo)
    test_secret_places(repo)
    test_nonslop_words(repo)
    test_piped_brace_group(repo)
    test_scratch_and_symlinks(repo)
    test_nonslop_data(repo)
    test_pushed_rewrites(work / "rewrites")
    test_main_checkout_git(work / "trees")


def main():
    return run("test-hooks-guard-", run_tests, lambda: (t.passed, t.failed))


if __name__ == "__main__":
    sys.exit(main())
