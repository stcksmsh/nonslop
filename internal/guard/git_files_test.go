package guard

import (
	"maps"
	"os"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
)

const (
	inScratch  = "` is in the scratch directory `.claude/tmp/`, which never goes into git."
	everything = "` adds everything, also what is not yours. Add the files you changed by name."
	everyFile  = "` discards every change in it. Restore the specific files by name."
	untold     = "git does not answer, so `git "
)

// taken is called with more files, the same ones in the main checkout and in the worktree, a branch `docs`, and another
// repository in OUT/other.
func taken(t *testing.T) callers {
	t.Helper()
	c := called(t)
	other := c.folders.Replace("OUT/other")
	for _, top := range []string{c.main, c.tree, other} {
		for _, name := range []string{"a", "a*b", "[x]", "sub/a", "sub/b", "docs/a", ".claude/tmp/x", ".claude/tmpx"} {
			write(t, top+"/"+name, "", 0o600)
		}
		link(t, "sub", top+"/link-sub")
		link(t, ".claude/tmp", top+"/link-tmp")
	}
	git(t, other, "init", "-q")
	git(t, c.main, "branch", "docs")
	git(t, c.main, "tag", "sub", "HEAD^{tree}") // a name that git knows, and not a commit
	return c
}

// elsewhere is for the calls that only other agents' work makes wrong: the main session may make them in the main checkout.
func (c callers) elsewhere(t *testing.T, want map[string]string) {
	t.Helper()
	c.expect(t, "subagent", want)
	c.expect(t, "worktree", want)
	c.expect(t, "main", allowed(want))
}

func allowed(want map[string]string) map[string]string {
	free := maps.Clone(want)
	for command := range free {
		free[command] = ""
	}
	return free
}

func TestScratchIntoGit(t *testing.T) {
	c := taken(t)
	write(t, c.folders.Replace("OUT/home/x"), "", 0o600)
	c.everyone(t, map[string]string{
		"git add .claude/tmp/x": "`.claude/tmp/x" + inScratch, "git add :/.claude/tmp/x": "`.claude/tmp/x" + inScratch, "cd sub; git add :/.claude/tmp/x": inScratch, "git add link-tmp/x": "`link-tmp/x" + inScratch, "git add sub/../.claude/tmp/x": inScratch,
		"git -C .claude/tmp add x": "`x" + inScratch, "git -C link-tmp add x": inScratch, "git add .claude/tmp": inScratch, "git add .claude/tmp/none": inScratch, "git add a .claude/tmp/x": inScratch, "git add -- .claude/tmp/x": inScratch, "git add -f .claude/tmp/x": inScratch, "git add -n .claude/tmp/x": inScratch,
		"git commit .claude/tmp/x": inScratch, "git commit -m x .claude/tmp/x": inScratch, "git commit -m .claude/tmp/x": "", "git commit -F .claude/tmp/x": "", "git commit --message .claude/tmp/x": "", "git commit -m x a": "",
		"git add .claude/tmpx": "", "git add a": "", "git add work/tmp/x": "", "git add ~/x": "", "git rm .claude/tmp/x": "", "git status .claude/tmp/x": "",
		"env git add .claude/tmp/x": inScratch, "command git add .claude/tmp/x": inScratch, "git --git-dir=x add .claude/tmp/x": inScratch, "(git add .claude/tmp/x)": inScratch, "for a in b; do git add .claude/tmp/x; done": inScratch, "bash -c 'git add .claude/tmp/x'": inScratch,
		"echo a | xargs git add .claude/tmp/x": inScratch,
		// a repository that is made there is not the project's
		"git init .claude/tmp/r && git -C .claude/tmp/r add a": "", "git -C .claude/tmp/r add a && git init .claude/tmp/r": inScratch, "git init sub/r && git -C .claude/tmp/r add a": inScratch, "git log && git -C .claude/tmp/r add a": inScratch,
		"git init .claude/tmp/r && git -C .claude/tmp/other add a": inScratch, "git -C .claude/tmp init r && git -C .claude/tmp/r add a": "",
	})
	c.expect(t, "main", map[string]string{"mkdir -p .claude/tmp/n && cd .claude/tmp/n && git add .": "`." + inScratch})
	link(t, c.main+"/.claude/tmp", c.folders.Replace("OUT/home/link"))
	c.expect(t, "main", map[string]string{"git add ~/link/x": "`~/link/x" + inScratch, "git init ~/link/r && git -C .claude/tmp/r add a": "", "git init r && git -C .claude/tmp/r add . && cd .claude/tmp": "`." + inScratch})
	git(t, c.main, "worktree", "add", "-q", "--detach", ".claude/tmp/wt") // the repository of the project
	write(t, c.main+"/.claude/tmp/own/a", "", 0o600)
	git(t, c.main+"/.claude/tmp/own", "init", "-q")
	c.expect(t, "main", map[string]string{"git -C .claude/tmp/wt add a": "`a" + inScratch, "git -C .claude/tmp/own add a": ""})
	c.expect(t, "subagent", map[string]string{"git -C .claude/tmp/wt checkout HEAD docs/..": everyFile})
}

func TestScratchElsewhere(t *testing.T) {
	c := called(t)
	c.main = c.folders.Replace("OUT/plain") // in no repository
	write(t, c.main+"/"+config.Name, "", 0o600)
	write(t, c.main+"/.claude/tmp/r/a", "", 0o600)
	git(t, c.main+"/.claude/tmp/r", "init", "-q")
	c.expect(t, "main", map[string]string{"git -C .claude/tmp/r add a": "`a" + inScratch, "git -C MAIN add a": ""})

	c.main = c.folders.Replace("OUT/linked")
	write(t, c.main+"/"+config.Name, "", 0o600)
	write(t, c.main+"/.claude/a", "", 0o600)
	write(t, c.folders.Replace("OUT/place/x"), "", 0o600)
	link(t, c.folders.Replace("OUT/place"), c.main+"/.claude/tmp")
	c.expect(t, "main", map[string]string{"git add .claude/tmp/x": "`.claude/tmp/x" + inScratch})
}

// A file that is staged, or tracked and changed with -a, goes into git with the next commit.
func TestScratchStaged(t *testing.T) {
	for _, name := range []string{"x", "a b", "a\nb", "é", "a'\"b"} {
		t.Run(name, func(t *testing.T) {
			c := called(t)
			write(t, c.main+"/.claude/tmp/"+name, "", 0o600)
			git(t, c.main, "add", "-f", ".claude/tmp/"+name)
			want := "`.claude/tmp/" + name + inScratch
			for _, who := range []string{"main", "subagent"} {
				c.expect(t, who, map[string]string{"git commit": want, "git commit -m x": want, "git -C sub commit -m x": want, "git commit a": want, "git status": "", "git add a": "", "git -C none commit": "", "cd OUT && git commit": "", "cd OUT; git commit": want})
			}
			c.expect(t, "worktree", map[string]string{"git commit -m x": ""}) // it has an index of its own
			git(t, c.main, "commit", "-qm", "x")
			write(t, c.main+"/.claude/tmp/"+name, "changed", 0o600)
			c.expect(t, "main", map[string]string{"git commit -a": want, "git commit -am x": want, "git commit --all": want, "git commit --al": want, "git commit -m x": "", "git commit -m a": "", "git commit --a": ""})
		})
	}
}

func TestScratchOfTheConfig(t *testing.T) {
	c := taken(t)
	write(t, c.main+"/"+config.Name, "[env]\nscratch = \"/work/tmp/\"\n", 0o600)
	c.expect(t, "main", map[string]string{"git add work/tmp/x": "`work/tmp/x` is in the scratch directory `work/tmp/`", "git add :/work/tmp/x": "`work/tmp/`", "git add .claude/tmp/x": ""})
}

func TestWideAdds(t *testing.T) {
	taken(t).elsewhere(t, map[string]string{
		"git add -A": "`git add -A" + everything, "git add --all": "`git add -A" + everything, "git add --a": everything, "git add -A a": "", "git add -vA": everything, "git add -nA": "", "git add -A -n": "", "git add -A --dry-run": "", "git add --dry-run .": "",
		"git add --no-ignore-removal": "`git add -A" + everything, "git add --no-i": everything, "git add -u": "", "git add": "", "git add -p": "", "git add --": "",
		"git add .": "`git add ." + everything, "git add ./": everything, "git add -- .": everything, "git add a .": everything, "git add -u .": everything, "git add *": "`git add *" + everything, "git add '*'": everything, "git add :/": everything, "git add ':(top)'": everything, "git add ':!x'": everything,
		"git add ..": everything, "git add ~": "", "git add sub/": "", "git add sub/..": everything, "git add :/sub": "", "git add a": "", "git add ''": everything, "git add -- -A": "", "git add \"$x\"": "", "git add $PWD": "", "git add \"$x\" .": everything,
		"git -C sub add :/": everything, "git -C sub add :/sub": everything, "git -C sub add .": everything, "git -C sub add ../docs": "", "git add MAIN/..": everything,
		"git stage -A": "`git stage -A" + everything, "git stage .": everything, "git stage a": "", "git --git-dir=x add .": everything, "env git add .": everything, "command git add .": everything, "echo a | xargs git add .": everything, "(git add .)": everything,
		"for a in b; do git add .; done": everything, "bash -c 'git add .'": everything, "cd sub && git add .": everything, "cd \"$x\" && git add .": everything, "cd \"$x\"; git add :/": everything,
		// a repository of its own under the scratch folder
		"git init .claude/tmp/r && git -C .claude/tmp/r add -A": "", "git init -b x .claude/tmp/r && git -C .claude/tmp/r add -A": "", "git clone url .claude/tmp/r && git -C .claude/tmp/r add .": "", "cd .claude/tmp && git clone https://a.b/c/r.git/ && git -C r add .": "",
		"cd .claude/tmp && git clone a@b:r && git -C r add .": "", "mkdir -p .claude/tmp/n && cd .claude/tmp/n && git init && git add .": "", "mkdir n&& cd n && git init && git add .": everything,
		"git init && git add .": everything, "git init sub && git -C sub add .": everything, "git clone url && git add .": everything, "git init .claude/tmp/r && git add .": everything,
	})
}

func TestWideRestores(t *testing.T) {
	taken(t).elsewhere(t, map[string]string{
		"git restore sub": "`git restore` of `sub" + everyFile, "git restore ./sub/": everyFile, "git restore a sub": everyFile, "git restore -- sub": everyFile, "git restore a": "", "git restore none": "", "git restore sub/a": "", "git restore": "",
		"git restore --staged sub": "", "git restore -S sub": "", "git restore --st sub": "", "git restore -SW sub": everyFile, "git restore -S -W sub": everyFile, "git restore --staged --worktree sub": everyFile, "git restore --staged --w sub": everyFile,
		"git restore -W sub": everyFile, "git restore link-sub": "", "git restore link-sub/": "", "git restore '*.py'": "`git restore` of `*.py" + everyFile, "git restore 'a*b'": "", "git restore '[x]'": "", "git restore '[y]'": everyFile, "git restore 'n?'": everyFile,
		"git restore :/sub": everyFile, "git restore ':(top)sub'": everyFile, "git restore ':!a'": everyFile, "git restore :/a": "", "git -C sub restore :/sub": everyFile, "git -C sub restore ../docs": everyFile, "git restore \"$x\"": "", "git restore \"$x\" sub": everyFile,
		"git checkout -- sub": "`git checkout` of `sub" + everyFile, "git checkout HEAD -- sub": everyFile, "git checkout HEAD sub": everyFile, "git checkout sub": everyFile, "git checkout sub/a": "", "git checkout -- a": "", "git checkout -- none": "", "git checkout --": "", "git checkout": "",
		"git checkout docs": "", "git checkout docs sub": everyFile, "git checkout docs docs": everyFile, "git checkout -- docs": everyFile, "git checkout docs -- docs": everyFile, "git checkout w": "", "git checkout nobranch": "", "git checkout '*.py'": everyFile, "git checkout 'a*b'": "",
		"git checkout -b sub": "", "git checkout -B sub": "", "git checkout -b f sub": everyFile, "git checkout --orphan sub": "", "git checkout --or sub": "", "git checkout -b f -- sub": everyFile, "git switch sub": "", "git rm -r sub": "", "git diff sub": "",
		"env git restore sub": everyFile, "bash -c 'git checkout -- sub'": everyFile, "git init .claude/tmp/r && git -C .claude/tmp/r checkout -- x/..": "", "git --git-dir=x restore sub": everyFile,
		"git checkout --staged sub": everyFile, "git checkout --orphan f -- sub": everyFile, "git restore --orphan sub": everyFile, "git restore -A": "", "git checkout --all": "", "git -C docs restore 'b*'": everyFile,
		"cd sub && mkdir n && git restore ../docs && cd n": everyFile, "mkdir y; cd \"$x\"; git restore ../docs; cd sub": "", "mkdir -p n; eval x; git restore docs; cd n": everyFile,
	})
}

func TestWritesIntoTheMainCheckout(t *testing.T) {
	c := taken(t)
	c.alias(t, map[string]string{"none": "status"})
	for _, sub := range writesCheckout {
		help := ""
		if sub == "stash" {
			help = "the stash is shared"
		}
		c.expect(t, "worktree", map[string]string{
			"git -C MAIN " + sub: "`" + c.main + "` " + checkout, "cd MAIN && git " + sub: "`" + c.main + "` " + checkout, "git -C ../../.. " + sub: "`../../..` " + checkout,
			"git " + sub + " --help": help, "git -C MAIN " + sub + " --help": help, "git -C MAIN " + sub + " -h": help,
		})
	}
}

func TestMainCheckoutFromTheWorktree(t *testing.T) {
	c := taken(t)
	want := map[string]string{
		"git -C MAIN stash list": "", "git -C MAIN stash show -p": "", "git -C MAIN stash apply": checkout, "git -C MAIN bisect log": "", "git -C MAIN bisect view": "", "git -C MAIN bisect visualize": "", "git -C MAIN bisect start": checkout, "git -C MAIN sparse-checkout list": "", "git -C MAIN sparse-checkout set a": checkout,
		"git -C MAIN branch": "", "git -C MAIN branch x": "", "git -C MAIN tag -l": "", "git -C MAIN status": "", "git -C MAIN log": "", "git -C MAIN fetch": "", "git -C MAIN worktree list": "", "git -C MAIN am --show-current-patch": "",
		"git -C MAIN apply --stat a": "", "git -C MAIN apply --check a": "", "git -C MAIN apply --numstat a": "", "git -C MAIN apply --summary a": "", "git -C MAIN apply --stat --apply a": checkout, "git -C MAIN apply a": checkout, "git -C MAIN apply --chec a": checkout,
		"git -C MAIN add -n a": "", "git -C MAIN clean -n": "", "git -C MAIN commit -n -m x": checkout, "git -C MAIN merge -n a": checkout, "git -C MAIN commit --dry-run": "", "git -C MAIN merge --stat a": checkout,
		"git -C MAIN merge -mhello x": checkout, "git -C MAIN rebase -xhi x": checkout, "git -C MAIN cherry-pick -Xhi x": checkout, "git -C MAIN revert -shi x": checkout, "git -C MAIN pull -shi": checkout, "git -C MAIN commit -mhi": checkout,
		"git -C MAIN/sub add a": "/sub` " + checkout, "cd MAIN/sub && git add a": checkout, "git -C MAIN -C sub add a": checkout, "cd MAIN && ls && git add a": checkout, "cd MAIN; git add a": checkout, "cd MAIN && cd - && git add a": "", "(cd MAIN && git add a)": checkout, "(cd MAIN); git add a": "",
		"bash -c 'cd MAIN && git add a'": checkout, "env git -C MAIN add a": checkout, "command git -C MAIN add a": checkout, "echo a | xargs git -C MAIN add a": checkout,
		// where it runs is not sure, so the other rules judge it
		"git --git-dir=x -C MAIN add a": "", "cd \"$x\"&& git add a": "", "if true; then cd MAIN; git add a; fi": "",
		// not the main checkout of this one
		"git init MAIN && git -C MAIN add a": "", "git clone a MAIN; git -C MAIN add a": "", "git -C OUT/other add a": "", "cd OUT/other && git merge x": "", "git -C MAIN/none add a": "", "git -C MAIN/a add a": "", "git -C . add a": "", "git -C sub add a": "",
		"git -C MAIN/.claude/worktrees/w add a": "", "cd OUT && git add a": "",
	}
	c.expect(t, "worktree", want)
	c.expect(t, "main", allowed(want)) // it works in the main checkout itself
	delete(want, "git -C MAIN stash apply")
	c.expect(t, "subagent", allowed(want))
}

func TestMainCheckoutFolderThatIsShut(t *testing.T) {
	c := taken(t)
	if err := os.Mkdir(c.main+"/shut", 0); err != nil {
		t.Fatal(err)
	}
	want := ""
	if _, err := os.ReadDir(c.main + "/shut"); err == nil { // root may go anywhere
		want = checkout
	}
	c.expect(t, "worktree", map[string]string{"git -C MAIN/shut add a": want})
}

func TestFilesOfAnAlias(t *testing.T) {
	c := taken(t)
	c.alias(t, map[string]string{"aa": "add -A", "ad": "add", "rest": "restore", "here": "!git add .", "scr": "add .claude/tmp/x", "tomain": "!git -C " + c.main + " merge x"})
	c.elsewhere(t, map[string]string{"git aa": "`git aa` is an alias for `add -A`: `git add -A" + everything, "git ad .": everything, "git ad a": "", "git rest sub": everyFile, "git here": everything, "git -C sub aa": everything})
	c.everyone(t, map[string]string{"git scr": "alias for `add .claude/tmp/x`: `.claude/tmp/x" + inScratch, "git ad .claude/tmp/x": inScratch})
	c.expect(t, "worktree", map[string]string{"git tomain": checkout, "git -C MAIN ad a": checkout})
}

// What is staged must be known before a commit: a git that hangs or is not there refuses it, by a crash.
func TestStagedUnread(t *testing.T) {
	c := called(t)
	commits := []string{"git commit -m x", "git commit", "git commit -am x", "git -C sub commit"}
	crashes := func(t *testing.T, text string) {
		t.Helper()
		for _, command := range commits {
			if got := crashOf(func() { c.ask("main", command) }); !strings.Contains(got, text) {
				t.Errorf("%q: crash %q, want %q", command, got, text)
			}
		}
	}
	t.Run("hangs", func(t *testing.T) {
		defer func(old time.Duration) { gitLimit = old }(gitLimit)
		gitLimit = 200 * time.Millisecond
		fakeGit(t, "case $1 in diff) exec sleep 60;; esac; exit 1")
		crashes(t, "git took too long")
	})
	t.Run("absent", func(t *testing.T) {
		t.Setenv("PATH", t.TempDir())
		crashes(t, "not found")
	})
	t.Run("fails", func(t *testing.T) { // as in a folder that is in no repository
		fakeGit(t, "exit 128")
		c.expect(t, "main", map[string]string{"git commit -m x": "", "git commit -am x": "", "git -C sub commit": untold + "commit` in `sub`"})
		fakeGit(t, "echo .claude/tmp/x; exit 1")
		c.expect(t, "main", map[string]string{"git commit -m x": ""})
	})
}

// A worktree that the repository has pruned: git works, and cannot read the .git that is there.
func TestPrunedWorktree(t *testing.T) {
	c := taken(t)
	if err := os.RemoveAll(c.main + "/.git/worktrees"); err != nil {
		t.Fatal(err)
	}
	cause := "git cannot read `" + c.tree + "/.git` (the repository may have pruned this worktree), so "
	c.expect(t, "worktree", map[string]string{
		"git stash": cause + "whose work `git stash` would take or discard here cannot be told.", "git add .": cause + "whose work `git add`", "git restore sub": cause, "git -C MAIN add a": cause + "`git add` in `" + c.main + "` may change the main checkout of this one.",
		"cd MAIN && git merge x": cause + "`git merge` in `", "git add a": "", "git -C OUT/other add a": cause, "git -C OUT add a": "", "git status": "",
	})
	c.tree += "/sub" // the .git is above it
	git(t, c.main, "worktree", "add", "-q", "--detach", ".claude/worktrees/v")
	c.expect(t, "worktree", map[string]string{"git stash": cause, "git -C MAIN add a": cause, "git -C MAIN/.claude/worktrees/v add a": ""})
}

// With a git that does not work, a session in a linked worktree must not pass for one in the main checkout.
func TestFilesWithoutGit(t *testing.T) {
	c := taken(t)
	program, closed := c.main+"/program", c.main+"/closed"
	write(t, program, "", 0o700)
	if err := os.Mkdir(closed, 0); err != nil {
		t.Fatal(err)
	}
	for _, lines := range []string{"exit 1", "exit 128", "exit 0"} {
		t.Run(lines, func(t *testing.T) {
			fakeGit(t, lines)
			c.expect(t, "worktree", map[string]string{"git -C MAIN/program add a": ""}) // git cannot start there
			if syscall.Access(closed, 5) != nil {                                       // root may enter every folder
				c.expect(t, "worktree", map[string]string{"git -C MAIN/closed add a": ""})
			}
			c.expect(t, "worktree", map[string]string{"git add .": everything, "git restore sub": everyFile, "git -C MAIN add a": untold + "add` in `", "cd MAIN && git merge x": untold + "merge` in `", "git add a": "", "git add .claude/tmp/x": inScratch})
		})
	}
}
