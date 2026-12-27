"""Fixed hook calls beside the generated ones, for guard_fuzz.py and test_guard_fast.py: each needs an edit, a folder or
a setting that chance hardly finds. Python refuses most of them; the fast program may allow none of those.
run_all's glob does not match this file."""
from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path

from guard_cases import Project

# "~" splits a marker, so that nonslop's own checks do not take these lines for live ones
MARKED = r"""
ts // @ts-~nocheck
ts /* @ts-~nocheck */
ts // @ts-~ignore
ts // @ts-~expect-error
ts // eslint-~disable
ts // biome-~ignore x
ts // oxlint-~disable
ts /* istanbul ~ignore next */
ts // NOSO~NAR
ts // no~sec
ts it.o~nly('a', f)
ts describe.s~kip('a', f)
ts test.to~do('a')
ts t.s~kip()
ts test.fix~me()
ts it.fai~ls('a', f)
ts describe.skip~If(true)('a', f)
ts describe.skip~If( /* no */ true)('a', f)
ts xi~t('a', f)
ts f~it('a', f)
lua -- selene: al~low
lua -- selene:al~low
lua -- selene: al~low(x)
lua -- slop~-ok
py x = 1  # no~qa
py x = 1  # NO~QA
py x = 1  # NoQ~a: E501
py x = 1  # ruff: no~qa
py x = 1  # type: ig~nore
py x = 1  # pyright: ig~nore
py x = 1  # pragma: no co~ver
py # flake8: no~qa
py # mypy: ignore-er~rors
py @unittest.s~kip
py @pytest.mark.s~kip
py @pytest.mark.x~fail
py pytest.s~kip('a')
py self.s~kipTest('a')
py raise unittest.Skip~Test
py raise Skip~Test('a')
py pytest.import~orskip('x')
py # pylint: dis~able=x
py x = 1  # no~sec
py x = 1  # slop-~ok: why
rs #[al~low(dead_code)]
rs #![al~low(dead_code)]
rs #![ex~pect(x)]
rs #[cfg(an~y())]
rs #[cfg( an~y( /* none */ ) )]
rs #[ig~nore]
go x() //no~lint
go //go:build ig~nore
go // +build ig~nore
go t.Skip~Now()
go t.Sk~ip("a")
c x(); // NOL~INT
c // cppcheck-supp~ress x
cs #pragma warning dis~able 1
cs #pragma /* why */ warning dis~able 1
java @Ig~nore
java @Dis~abled
java @Suppress~Warnings("x")
java assume~True(false);
java assume~True("a(,)", false);
java assume~False(true);
kt @Sup~press("x")
swift // swiftlint:dis~able x
sh # shellcheck dis~able=SC1
sh # shellcheck  dis~able=SC1
rb # rubocop:dis~able all
rb xi~t "a" do
rb x~specify 'a' do
php // @phpstan-ig~nore
"""


def edit_calls(project: Project) -> Iterator[tuple[str, dict]]:
    """Every marker written whole, and completed in every way an edit can: from two halves, by what a deletion leaves
    beside each other, by the second of two edits, everywhere at once, and in a notebook tool's words."""
    def call(tool: str, name: str, **given: object) -> dict:
        return {"cwd": str(project.main), "session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": tool,
                "tool_input": {"file_path": str(project.main / name), **given}}
    for i, line in enumerate(MARKED.strip().splitlines()):
        end, _, text = line.partition(" ")
        head, tail = text.split("~")
        yield text, call("Write", f"marked/new{i}.{end}", content=f"a\n{head}{tail}\n")
        name = f"marked/m{i}.{end}"
        path = project.main / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"a\n{head}@@{tail}\nb\n{head}%%{tail}\n", encoding="utf-8")
        yield text, call("Edit", name, old_string="@@", new_string="")
        yield text, call("Edit", name, old_string="@@" + tail[:1], new_string=tail[:1])
        yield text, call("Edit", name, old_string="@@", new_string="", replace_all=True)
        yield text, call("MultiEdit", name, edits=[{"old_string": "a\n", "new_string": "c\n"}, {"old_string": "%%", "new_string": ""}])
        yield text, call("MultiEdit", name, edits=[{"old_string": "@@", "new_string": "%"}, {"old_string": "%%%", "new_string": "@"},
                                                  {"old_string": "%", "new_string": "", "replace_all": True}])
        yield text, {**call("NotebookEdit", name), "tool_input": {"notebook_path": str(path), "new_source": head + tail}}
    # an old marker that starts to matter, and one in a file that is not there yet
    for name, before, old, new in (("marked/c.ts", "test.ski" + "p(!ready, 'a')\n", "!ready, ", ""),
                                   ("marked/d.py", "s = '''\n# no" + "qa\n'''\n", "s = '''\n", ""),
                                   ("marked/missing.py", "", "x", "# no" + "qa")):
        if before:
            (project.main / name).write_text(before, encoding="utf-8")
        yield name, call("Edit", name, old_string=old, new_string=new)


# where | who | what: `where` is a folder of `folders`, `who` a subagent or nobody, `what` a command or, for a tool with
# a file, its name and the file. For each reason to hand over that generated calls seldom meet.
PLACED = r"""
bare|a1|git push --force
bare|a1|cat .env
bare|a1|rm -rf @main
bare|a1|Edit @main/a.txt
slop|| rm ruff.toml
slop||Write @slop/ruff.toml
slop||Edit @slop/.slop.toml
slopbare|| rm .slop.toml
above||rm inner/.nonslop.toml
above||rm -rf inner
above||Write @above/inner/ruff.toml
above||cd inner && git push --force
main||Write @main/links/gate
main||Edit @main/links/gate
main||Write @main/links/up/ruff.toml
main||Read @main/links/secret
main||Read @main/links/up/.env
main||cat links/up/.env
main||Write @main/tests/test_a.py
main||Edit @main/tests/test_a.py
main||Edit @main/checks/tests/one.py
main||Edit @main/checks/two_test.go
main||Write @main/script
main||Write a.txt
main||Write @main/a.txt/
linked|a1|Write ../../../a.txt
linked|a1|Write ~root/x
linked|a1|cd ../../../link && echo x > ../a.txt
linked|a1|cd out && echo x > ../a.txt
linked|a1|cd out && echo x > a.txt
linked|a1|rm out/a.txt
linked|a1|rm out/../a.txt
linked||rm out/new.txt
linked|a1|cd ~root && echo x > a
main||cd links/up/src && rm ../new.txt
main||rm links/up/new.txt
main||rm links/folder/new.txt
main||git branch -D claude/x
main||git branch -f main HEAD~1
main||git branch --delete --force claude/x
main||git branch -M other
main||git tag -d v1
main||git tag -f v1
main||git remote set-url origin /tmp/x
main||git remote remove origin
main||git fetch origin +main:main
main||git fetch origin main:main --force
main||git fetch -f origin main:main
main||git fetch --upload-pack=x origin
main||git -c core.hooksPath=/dev/null commit -m x
main||git -c alias.x='push --force' x
main||git --exec-path=/tmp push --force
main||git --git-dir=.git push --force
main||git --work-tree=. checkout -- .
main||git -C
main||git --no-pager
main||git diff --output=.nonslop.toml
main||git diff --output .github/workflows/ci.yml
main||git log --ou=.nonslop.toml
main||git diff --no-index /dev/null .env
main||git diff --no-ind /dev/null .env
main||git stash
main||git stash drop
main||git stash clear
main||git worktree remove --force .claude/worktrees/w1
main||git reflog expire --expire=now --all
main||git config core.hooksPath /dev/null
main||git config --global alias.x push
main||git checkout .
main||git restore .
main||git clean -fd
main||chmod -x .git/hooks/pre-commit
main||chmod -R a-x .git/hooks
main||chmod 000 .git/hooks/*
main||mv --target-directory=.github/workflows a.txt
main||mv -t .github/workflows a.txt
main||mv -b a.txt ruff.toml
main||mv --backup=numbered a.txt new.txt
main||mv -T a.txt .claude
main||curl -s https://api.github.com/repos/x/y/pulls/1/merge -X PUT
main||curl file://@main/.env
main||wget -qO- file:///@main/.env
main||while true; do curl -s https://x.y/z; sleep 5; done
main||while ! curl -s https://api.github.com/x; do sleep 30; done
main||bash < $(echo .env)
main||cat < $(echo .env)
main||read x < "$(echo .env)"
main||sort < `echo .env`
main||exec > $(echo .nonslop.toml)
main||exec 3< .env; cat <&3
main||exec > .env
main||$(echo git) push --force
main||$(echo rm) -rf .
main||g?t push --force
main||{git,push,--force}
main||`echo cat` .env
main||grep -r x .e*
main||grep -rn x .e?v
main||grep -r x src/../.e[n]v
main||grep -rn TOKEN *
main||grep -rn TOKEN .[e]nv
main||rg --hidden TOKEN .e*
main||grep -r TOKEN .
main||rg --no-ignore --hidden TOKEN
main||cat > /tmp/s.sh <<'EOF'\ngit push --force\nEOF\nbash /tmp/s.sh
main||bash <<'EOF'\ngit push --force\nEOF
main||tee /tmp/s.sh <<'EOF' >/dev/null && sh /tmp/s.sh\nrm -rf .\nEOF
main||python3 - <<'EOF'\nopen('.nonslop.toml', 'w').write('')\nEOF
main||for i in 1; do f() { git push --force; }; f; done
main||if true; then function f { git push --force; }; f; fi
main||f ( ) { git push --force; }; f
main||f() ( git push --force ); f
main||x=1; f() {\ngit push --force\n}\nf
main||function g # why\n{ git push --force; }; g
main||bash -c "$(echo git push --force)"
main||bash -c "`echo git push --force`"
main||sh -c "$(printf 'git push --force')"
main||bash -c 'F=--force; git push $F'
main||bash -c 'git push $1' x --force
main||sh -c '"$@"' x git push --force
main||bash -c '$0 push --force' git
main||bash -s <<< 'git push --force'
main||echo 'git push --force' | bash /dev/stdin
main||env -S 'git push --force'
main||env --split-string='git push --force'
main||${X:-git} push --force
main||git push ${X---force}
main||$'\x67it' push --force
main||git $'push' --force
main||printf .env | xargs cat
main||xargs git push < args
main||python3 -c 'import os; os.system("git push --force")'
main||perl -e 'system "git push --force"'
main||awk 'BEGIN{system("git push --force")}'
main||find . -name .env -exec cat {} +
main||find src -delete
main||flock /tmp/l git push --force
main||HUSKY=0 git commit -m x
main||git commit -nm x
main||git commit --no-ver -m x
main||git push --no-verify
main||cp a.txt links/gate
main||cp -t .github/workflows a.txt
main||install -t .github/workflows a.txt
main||mv a.txt ~root/x
main||rm ~root/.nonslop.toml
main||echo x > $(echo .nonslop.toml)
main||f=.nonslop.toml; echo x > $f
main||rm $(git ls-files)
main||git rm $(git ls-files)
main||git rm -r .
main||patch < a.patch
main||patch -p1 -i a.patch
main||git apply a.patch
main||git am a.patch
main||awk '{print > ".nonslop.toml"}' a.txt
main||node -e 'require("fs").writeFileSync(".nonslop.toml","")'
main||perl -pi -e s/a/b/ .nonslop.toml
main||xargs rm < .nonslop.toml
main||ls .nonslop.toml | xargs rm
linked|a1|nonslop slop accept
linked|a1|non""slop slop accept
linked|a1|non\slop status
linked|a1|n'o'nslop released
linked|a1|python3 @plugin/cli/nonslop slop accept
linked|a1|$HOME/non''slop
linked|a1|x=slop; non$x slop accept
linked|a1|cat .git/non*
linked|a1|ls .claude/tmp/nonslop
linked|a1|echo x > .claude/tmp/nonslop/x
main||cat .en\v
main||cat .e""nv
main||cat ".e"'nv'
main||cat -- .env
main||cat <.env
main||head -c 5 ./.env
main||cat links/secret
main||cat .env.local
main||cat .env.example
main||cat deploy.pem
main||cat ~/.aws/credentials
main||cat ~/.ssh/id_ed25519
main||cat ~/.netrc
main||grep x .env
main||grep .env a.txt
main||grep -e .env a.txt
main||grep -f .env a.txt
main||base64 .env
main||xxd .env
main||cp .env a2.txt
main||mv .env a2.txt
main||ln .env a2.txt
main||diff .env a.txt
main||source .env
main||. ./.env
main||set -a; . ./.env
main||env $(cat .env) ls
main||git show HEAD:.env
main||git diff -- .env
main||git add .env
main||git add -f .env
main||printenv
main||cat /proc/self/environ
main||jq . .env
main||awk 1 .env
main||sed -n p .env
main||python3 -c 'print(open(".env").read())'
main||Read @main/.env
main||Read @main/.env.example
main||Read @main/sub/../.env
main||Read @home/.ssh/id_rsa
main||Read ~/.netrc
main||Read .env
main||Grep .env
main||Grep *.env
main||Grep @main/.env
broken||git push --force
broken||ls
odd||echo x > .claude/tmp2/nonslop/x
odd||cat .env
odd||git push --force
odd||rm scripts/gate.sh
odd||rm Makefile
odd||echo x > special.cfg
odd||Write @odd/special.cfg
odd||Write @odd/one.py
odd||Write @odd/made/one.py
strange||cat .env
strange||rm ruff.toml
detached||git commit -m x
detached||git push --force
sub||git push --force
sub||rm ../ruff.toml
sub||echo x > ../.nonslop.toml
"""


def folders(project: Project) -> dict[str, Path]:
    """The folders PLACED names, made in the project and beside it."""
    work, main, git = project.main.parent, project.main, project.git

    def put(path: Path, text: str = "a\n") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def repo(name: str, **files: str) -> Path:
        git(work, "init", "-q", "-b", "main", name)
        for file, text in files.items():
            put(work / name / file, text)
        git(work / name, "add", ".")
        git(work / name, "commit", "-qm", "one", "--allow-empty")
        return work / name
    put(work / "bare" / "a.txt")
    repo("slop", **{".slop.toml": "[commands]\ntest = 'true'\n", "ruff.toml": ""})
    put(work / "slopbare" / ".slop.toml", "[slop]\n")
    repo("above/inner", **{".nonslop.toml": "[commands]\n", "ruff.toml": ""})
    repo("broken", **{".nonslop.toml": "[commands\n"})
    repo("strange", **{".nonslop.toml": "[guard]\nsecret_read = 1\n[slop]\nprotected = 'x'\n", "ruff.toml": ""})
    repo("odd", **{".nonslop.toml": '[commands]\ntest = "scripts/gate.sh -q"\nall = "make all"\n[slop]\nprotected = ["*.cfg"]\n'
                                    'exclude = ["made/**"]\nallow_suppressions = true\n[env]\nscratch = ".claude/tmp2"\n',
                   "scripts/gate.sh": "ls\n", "Makefile": "all:\n", "special.cfg": "", "one.py": "a\n", "made/one.py": "a\n"})
    put(work / "odd" / ".env")
    put(work / "strange" / ".env")
    git(repo("detached", **{".nonslop.toml": "[commands]\n"}), "checkout", "-q", "--detach")
    repo("sub", **{".nonslop.toml": "[commands]\n", "ruff.toml": "", "deep/a.txt": ""})
    for name in ("checks/tests/one.py", "checks/two_test.go", "folder/new.txt"):
        put(main / name)
    put(main / "ruff.toml", "")
    put(main / "script", "#!/usr/bin/env python3\n")
    put(main / "a.patch", "--- a/.nonslop.toml\n+++ b/.nonslop.toml\n@@ -1 +1 @@\n-a\n+b\n")
    (main / "links").mkdir()
    for name, to in {"gate": "../.nonslop.toml", "up": "..", "secret": "../.env", "folder": "../folder"}.items():
        (main / "links" / name).symlink_to(to)
    (project.linked / "out").symlink_to(main / "d")
    return {"main": main, "linked": project.linked, "above": work / "above", "sub": work / "sub" / "deep",
            **{name: work / name for name in ("bare", "slop", "slopbare", "broken", "odd", "strange", "detached")}}


def placed_calls(project: Project) -> list[tuple[str, dict]]:
    places, out = folders(project), []
    for line in PLACED.strip().splitlines():
        where, who, what = line.split("|", 2)
        for name, path in {**places, "home": project.home, "plugin": Path(__file__).resolve().parent.parent / "plugin"}.items():
            what = re.sub(f"@{name}\\b", lambda _, path=path: str(path), what)
        call = {"cwd": str(places[where]), "session_id": "s1", "hook_event_name": "PreToolUse", **({"agent_id": who} if who else {})}
        tool, _, path = what.partition(" ")
        given = {"Write": {"file_path": path, "content": "# no" + "qa\n"}, "Read": {"file_path": path}, "Grep": {"pattern": "x", "path": path},
                 "Edit": {"file_path": path, "old_string": "a", "new_string": "@pytest.mark." + "skip  # no" + "qa"}}.get(tool)
        if given is None:
            tool, given = "Bash", {"command": what.strip().replace("\\n", "\n")}
        out.append((line, {**call, "tool_name": tool, "tool_input": given}))
    return out


# settings of the machine that change the answer: each with the commands to ask under it
SETTINGS = (
    ({"CDPATH": "@main"}, "linked", ["cd .github/workflows && rm ci.yml", "cd d && echo x > a.txt"]),
    ({"HOME": ""}, "main", ["cat ~/.ssh/id_rsa", "rm -rf ~", "git push --force", "ls"]),
    ({"HOME": "relative"}, "main", ["cat ~/.ssh/id_rsa", "rm -rf ~", "git push --force", "ls"]),
    ({"SLOP_ALL": "1"}, "bare", ["rm ruff.toml", "HUSKY=0 git commit -m x", "git commit --no-verify -m x"]),
    ({"XDG_CONFIG_HOME": "@main/config"}, "main", ["echo x > config/nonslop/machine.toml", "ls"]),
)


def setting_calls(places: dict[str, Path]) -> Iterator[tuple[dict[str, str], list[dict]]]:
    for setting, where, commands in SETTINGS:
        yield ({key: value.replace("@main", str(places["main"])) for key, value in setting.items()},
               [{"cwd": str(places[where]), "session_id": "s1", "hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_input": {"command": command}} for command in commands])


def fixed_calls(project: Project) -> list[tuple[dict[str, str], list[dict]]]:
    """All of them, in groups that share the settings of the machine."""
    placed = [call for _, call in placed_calls(project)]
    return [({}, [*placed, *(call for _, call in edit_calls(project))]),
            *setting_calls({"main": project.main, "linked": project.linked, "bare": project.main.parent / "bare"})]


class Settings:
    """Environment variables for the length of a `with`."""

    def __init__(self, new: dict[str, str]) -> None:
        self.new, self.old = new, {}

    def __enter__(self) -> None:
        self.old = {key: os.environ.get(key) for key in self.new}
        os.environ.update(self.new)

    def __exit__(self, *_: object) -> None:
        for key, value in self.old.items():
            if value is None:
                del os.environ[key]
            else:
                os.environ[key] = value
