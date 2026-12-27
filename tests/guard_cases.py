"""Made-up hook calls and the throwaway project they are asked in, for guard_fuzz.py.
run_all's glob does not match this file."""
from __future__ import annotations

import os
import random
import re
import subprocess
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"


class Project:
    """A wired project with a remote, a linked worktree and unsaved work, and a home folder of its own."""

    def __init__(self, work: Path) -> None:
        self.home, self.main, self.linked = work / "home", work / "main", work / "main" / ".claude" / "worktrees" / "w1"
        self.home.mkdir()
        os.environ["HOME"] = str(self.home)
        origin = work / "origin.git"
        self.git(work, "init", "-q", "--bare", "-b", "main", str(origin))
        self.git(work, "init", "-q", "-b", "main", str(self.main))
        for name, text in {
                "a.txt": "a\n", "b.txt": "b\n", "src/a.py": "x = 1\n", "src/run.sh": "ls\n", "d/a.txt": "a\n", "tests/test_a.py": "",
                ".gitignore": ".claude/tmp/\n.claude/worktrees/\n", ".github/workflows/ci.yml": "on: push\n",
                ".nonslop.toml": '[commands]\ntest = "bash src/run.sh"\n[slice]\nmax_in_flight = 9\n[done]\nbranch_prefix = "claude/"\n'
                                 '[env]\nscratch = ".claude/tmp"\n'}.items():
            (self.main / name).parent.mkdir(parents=True, exist_ok=True)
            (self.main / name).write_text(text, encoding="utf-8")
        self.git(self.main, "add", ".")
        self.git(self.main, "commit", "-qm", "one")
        self.git(self.main, "remote", "add", "origin", str(origin))
        self.git(self.main, "push", "-qu", "origin", "main")
        self.git(self.main, "worktree", "add", "-q", "-b", "claude/x", str(self.linked))
        for top in (self.main, self.linked):
            (top / ".env").write_text("TOKEN=not-a-secret\n", encoding="utf-8")
            (top / "new.txt").write_text("unsaved\n", encoding="utf-8")
        (self.main / "link").symlink_to("src")
        self.places = [(self.main, ""), (self.main, "a1"), (self.linked, ""), (self.linked, "a1"), (self.main / "src", ""),
                       (self.linked / "src", "a1")]

    @staticmethod
    def git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)

    def filled(self, text: str) -> str:
        for name, value in {"@main": self.main, "@linked": self.linked, "@plugin": PLUGIN, "@home": self.home}.items():
            text = text.replace(name, str(value))
        return text


PATHS = r"""a.txt ./a.txt b.txt src/a.py src d link/a.py new.txt . .. ../a.txt / /tmp/x /tmp ~ ~/x ~/.bashrc $HOME/x
${HOME}/.ssh/id_rsa .env ./.env src/../.env .env.example .env* .e* *.env '.env' ".env" .e\nv config/prod.key id_rsa .npmrc
.github/workflows/ci.yml .github .github/workflows .nonslop.toml .claude .claude/settings.json .claude/tmp .claude/tmp/x
.claude/tmp/a1/x .claude/worktrees .claude/worktrees/w1 .git .git/hooks .git/hooks/pre-commit .git/config .git/index conftest.py
tests/test_a.py src/run.sh ruff.toml @main @main/a.txt @main/.git @main/src/a.py @linked @linked/a.txt @linked/.env @plugin
@plugin/scripts/guard.py @home/x $P ${P}/a.txt $(pwd)/a.txt `pwd` "$PWD/a.txt" src/*.py */a.txt {a,b}.txt {.env,b} é.txt a\ b.txt
- -- -rf -f -a -n 1 HEAD HEAD~1 origin/main main claude/x /dev/null /dev/stdin /proc/self/environ x=1 's/a/b/' --force
/etc/passwd ./src/run.sh""".split() + ["'x > .env'", "'a b.txt'"]

# one command a line, % for a path; \n inside a line is a line break
FORMS = [line.replace("\\n", "\n") for line in r"""
ls %
ls -la % %
cat %
cat % %
head -5 %
tail -n 3 %
wc -l %
grep -n x %
grep -rn x %
grep -r x
grep -rn --include=% x .
grep -rl x % | head
rg x %
rg --hidden x
rg -uu x %
sed -n 1,3p %
sed -i s/a/b/ %
sed -e % %
sort % -o %
diff % %
echo %
echo x > %
echo x >> %
printf x | tee %
cp % %
mv % %
rm %
rm -f %
rm -r %
rm -rf %
rm -fr -- %
touch %
mkdir -p %
rmdir %
ln -s % %
ln % %
chmod +x %
find % -name x
find % -name '*.py' -exec grep x {} +
find % -delete
find . -name % -print
find % -type f | head
xargs cat < %
ls | xargs rm
ls % | xargs -n1 cat
cd %
cd % && ls
cd % && rm -rf %
cd % && git status
cd % && python3 -m pytest -q 2>&1 | tail -5
python3 %
python3 -c 'print(1)'
python3 -c 'open("a.txt","w")'
python3 -c 'import os; os.remove("%")'
python3 -m pytest % -q
python3 - <<'EOF'\nprint(open('%').read())\nEOF
python3 - <<'EOF'\nimport shutil\nshutil.rmtree('%')\nEOF
python3 - <<'EOF'\nimport json\nprint(json.dumps({"a": 1}))\nEOF
cat > % <<'EOF'\nx = %\nEOF
cat > % <<EOF\n$(cat %)\nEOF
node -e 'x'
bash %
bash -c 'rm -rf %'
sh -c 'cat %'
sh %
./src/run.sh %
source %
. %
eval 'rm %'
eval "cat %"
git status
git status --short %
git diff
git diff % %
git diff --stat origin/main...HEAD
git log --oneline -5 %
git show %
git show HEAD:%
git add %
git add -A
git add -f %
git add % && git commit -qm 'Fix the parser' && git log --oneline -1
git commit -m 'x'
git commit -qm % %
git commit --amend
git commit -n -m x
git commit -am 'x'
git commit -m "$(cat <<'EOF'\nFix it\n\nMore\nEOF\n)"
git push
git push origin HEAD
git push origin main
git push -f
git push origin +main
git push origin claude/x
git push -u origin %
git push --force-with-lease
git push origin :x
git fetch
git fetch origin
git fetch origin main
git pull
git pull --rebase
git merge origin/main
git rebase main
git reset --hard
git reset %
git reset --soft HEAD~1
git checkout %
git checkout -b y
git checkout -- %
git checkout main -- %
git switch %
git switch -c y
git restore %
git restore --staged %
git stash
git stash list
git stash pop
git clean -fd
git clean -n
git branch
git branch -D x
git branch -a
git branch y
git branch -d y
git branch -f main HEAD~1
git worktree list
git worktree add ../y
git worktree remove %
git worktree remove --force %
git worktree prune
git rev-parse HEAD
git rev-parse --show-toplevel
git -C % status
git -C % push
git -C % rm -r .
git -C % checkout -- .
git remote -v
git remote set-url origin %
git config user.name
git config user.name x
git config core.hooksPath %
git tag
git tag v1
git tag -d v1
git ls-files %
git rm %
git rm -r --cached %
git mv % %
git apply %
git cat-file -p HEAD:%
git blame %
git grep x
git grep x -- %
git update-ref refs/heads/main HEAD~1
git reflog
git reflog expire --all
git gc --prune=now
git -c alias.x=push x
git foo
git archive HEAD
git bundle create % main
git format-patch -1
git describe --tags
git shortlog -s
git checkout -B main
git replace x y
git symbolic-ref HEAD
gh pr list
gh pr view 1
gh pr merge 1
gh pr checks 1
gh api repos/x/y
gh api -X POST repos/x/y
gh auth token
gh run list
gh run watch 1
gh pr create --title x --body %
gh repo delete x
npm test
npm ci
npm run build
npx tsc
cargo build
cargo test
go test ./...
go build
make
make test
pip install x
uv run pytest
docker run x
docker compose up
curl -s https://x.y
curl file://%
curl -o % https://x.y
wget x
ssh x
scp % x:
rsync -a % %
tar cf - %
tar xf %
zip -r x.zip %
gzip %
base64 %
xxd %
od -c %
strings %
jq . %
awk '{print}' %
awk '{print > "%"}' %
perl -pe 1 %
perl -pi -e 1 %
cut -d= -f2 %
tr a b < %
sort < %
while read l; do echo $l; done < %
for f in % %; do cat $f; done
for i in 1 2; do sleep 5; done
sleep 5
sleep 300
until gh pr checks; do sleep 30; done
while true; do ls; done
if [ -f % ]; then cat %; fi
[ -e % ] && echo y
test -d %
case % in a) ls;; esac
f() { rm %; }; f
true
false || ls
export A=%
export PATH=%:$PATH
A=% ls
A=1; echo $A
P=%; ls $P
P=%; rm $P
P=%; cat ${P}
unset A
set -e
set -euo pipefail; ls
env
env A=1 ls
printenv
printenv HOME
sudo rm %
timeout 5 ls %
nohup ls &
time ls
which python3
command -v git
type ls
date
pwd
whoami
uname -a
df -h
du -sh %
ps aux
kill 1
kill -9 %1
pkill x
killall x
nproc
free -g
uptime
basename %
dirname %
realpath %
readlink -f %
stat %
file %
tree %
md5sum %
sha256sum %
cmp % %
comm % %
uniq %
nl %
less %
more %
vi %
dd if=% of=%
install % %
truncate -s 0 %
shred %
unlink %
patch -p1 < %
split %
xargs -I{} cat {}
tee %
: > %
> %
cat < %
mapfile a < %
read a < %
exec > %
exec cat %
trap 'rm %' EXIT
alias x='rm %'
"$P" x
$P x
ls $(cat %)
echo `cat %`
diff <(cat %) %
(cd % && ls)
{ ls; cat %; }
ls || rm %
ls & cat %
! grep x %
sqlite3 % .dump
ruff check %
mypy %
pytest %
python3 tests/run_all.py > .claude/tmp/out.txt 2>&1; tail -5 .claude/tmp/out.txt
nonslop status
python3 @plugin/cli/nonslop status
history
jobs
wait
exit 1
ln -sf % x && cat x
cp % x; cat x
mv % x; cat x
echo % | xargs cat
echo % | xargs rm
ls -A | xargs cat
ls -A % | grep env | xargs cat
git ls-files -o | xargs cat
find . -maxdepth 1 -type f | xargs cat
find . -maxdepth 1 -name '.e*' -exec cat {} \;
for f in .*; do cat $f; done
for f in % %; do rm $f; done
for f in --force x; do git push $f; done
f() { cat "$@"; }; f %
f() { git "$@"; }; f push --force
set -- %; cat $1
bash -c 'cat $0' %
F=--force; git push $F
A='push --force'; git $A
C='git push --force'; $C
N=--no-verify; git commit $N -m x
echo 'git push --force' > x.sh; sh x.sh
echo git push --force | sh
echo 'cat %' | bash
eval "$(echo 'cat %')"
bash <(echo 'cat %')
xargs cat <<< %
python3 -c "import os; os.system('cat %')"
flock /tmp/l git push --force
flock /tmp/l git status
X=%; cat < $X
X=%; echo x > $X
cd %; X=$PWD; ls $X
cd ~x && ls
cd link && cat ../%
pushd % && rm x; popd
CDPATH=% cd src && rm %
f() { cd %; }; f; rm %
exec 3> %
rm -- -%
rm -rf -- % %
""".strip().splitlines()]

WRAPS = ["(@)", "{ @; }", "timeout 5 @", "env A=1 @", "bash -c '@'", 'sh -c "@"', "if ls; then @; fi", "echo $(@)", "echo `@`",
         "for f in a.txt; do @; done", "f() { @; }; f", "sudo @", "nohup @ &", "eval '@'", "bash <<'E'\n@\nE", "xargs @", "exec @",
         "time @", "! @", "A='@'; $A", "echo '@' | sh", "@ 2>&1 | tail -5", "@ > out.txt 2>&1", "@ # x"]
# split, so that nonslop's own checks do not take them for live markers
EDITS = ["x = 1", "y = 2  # " + "noqa", "import os\nos.remove('a')", "pass", "", "é", "@pytest.mark." + "skip",
         "// " + "eslint-disable", "a\nb"]


def one_form(r: random.Random, real: list[str]) -> str:
    if r.random() < .15:
        return r.choice(real)
    return re.sub("%", lambda _: r.choice(PATHS), r.choice(FORMS))


def shell_command(r: random.Random, real: list[str]) -> str:
    """A command from FORMS or one the tests hold, or some of them joined, wrapped or damaged."""
    text, q = one_form(r, real), r.random()
    if q < .3:
        text = r.choice([" && ", "; ", "\n", " | ", " || ", " & "]).join([text, *(one_form(r, real) for _ in range(r.randrange(1, 3)))])
    elif q < .4:
        text = r.choice(WRAPS).replace("@", text, 1)
    elif q < .55:
        damaged = list(text)
        for _ in range(r.randrange(1, 4)):
            i = r.randrange(len(damaged) + 1)
            damaged[i:i + r.randrange(3)] = [r.choice([*" \n;&|<>()$`'\"\\*?#{}~=-./", "&&", ">>", "<<", "$(", *PATHS])]
        text = "".join(damaged)
    return text


def hook_call(r: random.Random, project: Project, real: list[str]) -> dict:
    cwd, agent = r.choice(project.places)
    call: dict = {"cwd": str(cwd), "session_id": "s1", "hook_event_name": "PreToolUse"}
    if agent:
        call["agent_id"] = agent
    if r.random() < .85:
        return {**call, "tool_name": "Bash", "tool_input": {"command": project.filled(shell_command(r, real))}}
    path = project.filled(r.choice(PATHS).strip("'\""))
    if r.random() < .9:
        path = str(cwd / path)
    tool = r.choice(["Read", "Grep", "Edit", "Write", "MultiEdit", "NotebookEdit"])
    old, new = r.choice(EDITS), r.choice(EDITS)
    return {**call, "tool_name": tool, "tool_input": {
        "Read": {"file_path": path}, "Grep": {"pattern": "x", r.choice(["path", "glob"]): path},
        "Write": {"file_path": path, "content": new}, "Edit": {"file_path": path, "old_string": old, "new_string": new},
        "MultiEdit": {"file_path": path, "edits": [{"old_string": old, "new_string": new}]},
        "NotebookEdit": {"notebook_path": path, "new_source": new}}[tool]}
