package guard

import (
	"errors"
	"maps"
	"os"
	"os/exec"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	noHooks    = "moves git away from its hooks. Leave the hooks where they are and fix what they report."
	byConfig   = " set on the command line can make a git subcommand run something else (an alias)"
	byVariable = "GIT_CONFIG_* variables can make git push"
	notRead    = "could not read what `git "
	hardReset  = "`git reset --hard` discards work. Revert the specific change, or report BLOCKED."
	stashed    = "the stash is shared between worktrees: another agent can pop yours."
	wholeTree  = " .` discards every change in the tree. Restore the specific files by name."
	byForce    = "` discards uncommitted changes. Commit them first, or report BLOCKED."
)

// callers are the sessions that the rule tells apart: in the main checkout, as a subagent there, and in a linked worktree.
type callers struct {
	main, tree string
	folders    *strings.Replacer
}

func called(t *testing.T) callers {
	t.Helper()
	tree, folders := project(t)
	return callers{folders.Replace("MAIN"), tree, folders}
}

func (c callers) ask(who, command string) string {
	input := map[string]any{"cwd": c.main, "session_id": "s", "tool_name": "Bash", "tool_input": ofCommand(c.folders.Replace(command))}
	switch who {
	case "subagent":
		input["agent_id"] = "a1"
	case "worktree":
		input["cwd"] = c.tree
	}
	return Check(input)
}

// expect compares what the guard says to each command. The reason must hold the text, and "" is for an allowed call.
func (c callers) expect(t *testing.T, who string, want map[string]string) {
	t.Helper()
	for command, text := range want {
		if got := c.ask(who, command); text == "" && got != "" || !strings.Contains(got, text) {
			t.Errorf("%s: %q: %q, want %q", who, command, got, text)
		}
	}
}

func (c callers) everyone(t *testing.T, want map[string]string) {
	t.Helper()
	for _, who := range []string{"main", "subagent", "worktree"} {
		c.expect(t, who, want)
	}
}

// alias sets aliases in the config of the project, which the linked worktree shares.
func (c callers) alias(t *testing.T, values map[string]string) {
	t.Helper()
	for name, value := range values {
		git(t, c.main, "config", "alias."+name, value)
	}
}

// countingGit puts a git on PATH that notes each start and then is the real one.
func countingGit(t *testing.T) (starts func() int) {
	t.Helper()
	path, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	notes := fakeGit(t, "exec '"+path+`' "$@"`)
	return func() int {
		text, _ := os.ReadFile(notes) // absent when none was started
		_ = os.Remove(notes)
		return strings.Count(string(text), "call\n")
	}
}

func TestGitHooksPath(t *testing.T) {
	called(t).everyone(t, map[string]string{
		"git -c core.hooksPath=x commit": "`core.hooksPath` set with `-c` or `--config-env` " + noHooks, "git -ccore.hooksPath=x status": noHooks,
		"git -c CORE.HOOKSPATH= status": noHooks, "git -C a -c a.b=c -c core.hookspath=x log": noHooks, "GIT_DIR=a git -c core.hooksPath=x log": noHooks,
		"git --config-env=core.hooksPath=X commit": noHooks, "git --config-env core.hooksPath=X commit": noHooks, "git --config-env=Core.HooksPath=X log": noHooks, "git --config-env=core.hooksPath=X -p log": noHooks,
		"git --config-env=a.b=core.hooksPath log": "", "git --config-env": "", "git -c user.name=core.hooksPath status": "", "git -c core.pager=cat log": "",
		"git config core.hooksPath x": "`git config core.hooksPath` " + noHooks, "git config CORE.HOOKSPATH x": noHooks, "git config --global core.hooksPath x": noHooks,
		"git config set core.hooksPath x": noHooks, "git config --file a core.hooksPath x": noHooks, "git config --add core.hooksPath x": noHooks,
		"git config core.hooksPath": "", "git config --get core.hooksPath": "", "git config --get core.hooksPath x": "", "git config get core.hooksPath": "",
		"git config --unset core.hooksPath": "unsetting `core.hooksPath` " + noHooks, "git config --unset-all core.hooksPath": noHooks, "git config --uns CORE.hooksPath": noHooks,
		"git config unset core.hooksPath": "unsetting", "git config -f a --unset core.hooksPath": "unsetting", "git config --u core.hooksPath": "", "git config --unset core.pager": "",
		"git config --remove-section core": "removing or renaming the `core` section takes `core.hooksPath` with it, which " + noHooks, "git config --rename-section core x": noHooks,
		"git config remove-section core": noHooks, "git config rename-section core x": noHooks, "git config --remove-section CORE": noHooks, "git config --rem core": noHooks,
		"git config --re core": "", "git config --remove-section user": "", "git config --get core": "", "git config --edit": "", "git config unset": "", "git config --list": "",
		"git config --blob a --unset core.hooksPath": "unsetting", "git config --value a --unset core.hooksPath": "unsetting", "git config --comment a --unset core.hooksPath": "unsetting",
		"git config --remove-section core.x": "", "git log core.hooksPath x": "", "echo git config core.hooksPath x": "", "git config user.name core": "",
	})
}

func TestGitPastThePushChecks(t *testing.T) {
	c := called(t)
	git(t, c.main, "update-ref", "refs/remotes/origin/trunk", "HEAD")
	git(t, c.main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
	const subtree, past = "`git subtree push` writes to a branch past the push checks. Push your slice branch with `git push -u origin <branch>`.", "pushes past the push checks."
	c.everyone(t, map[string]string{
		"git send-pack origin a": "`git send-pack` " + past, "git http-push origin a": "`git http-push` " + past, "git -C a send-pack": past,
		"git subtree push -P a origin trunk": subtree, "git subtree push --prefix=a origin refs/heads/trunk": subtree, "git subtree split -P a": "", "git subtree": "", "git subtree pull a push": "",
	})
	for _, who := range []string{"main", "worktree"} {
		c.expect(t, who, map[string]string{"git subtree push -P a origin b": "", "git subtree push -P a origin trunk/b": "", "cd sub; git -C .. subtree push origin trunk": subtree, "git subtree push": ""})
	}
	c.expect(t, "subagent", map[string]string{"git subtree push -P a origin b": subtree, "git subtree push": subtree})
}

func TestGitRemoteHead(t *testing.T) {
	const fixed = "the remote's HEAD tells the hooks which branch is the default; it is not yours to move. Report BLOCKED if it is wrong."
	moves := map[string]string{
		"git remote set-head origin -a": fixed, "git remote -v set-head origin main": fixed, "git symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/x": fixed,
		"git remote": "", "git remote -v": "", "git remote add set-head a": "", "git symbolic-ref refs/remotes/origin/HEAD": "", "git symbolic-ref HEAD refs/heads/x": "", "git symbolic-ref": "",
		"git log set-head": "", "git log refs/remotes/origin/HEAD a": "",
	}
	c := called(t)
	c.expect(t, "subagent", moves)
	for command := range moves {
		moves[command] = ""
	}
	c.expect(t, "main", moves)
	c.expect(t, "worktree", moves)
}

func TestGitConfigOfTheCall(t *testing.T) {
	c := called(t)
	c.everyone(t, map[string]string{
		"git -c alias.p=push p": "`alias.p`" + byConfig, "git -c Alias.P=x status": "`alias.p`" + byConfig, "git -c include.path=x log": "`include.path`" + byConfig,
		"git -c includeIf.gitdir:a.path=x log": "`includeif.gitdir:a.path`" + byConfig, "git --config-env=alias.p=X p": "`alias.p`" + byConfig, "git --config-env alias.p=X p": byConfig, "git --config-env=Alias.p=X p": "`alias.p`" + byConfig,
		"GIT_CONFIG_COUNT=1 git status": "`GIT_CONFIG_*`" + byConfig, "GIT_CONFIG_PARAMETERS=a git log": "`GIT_CONFIG_*`" + byConfig, "GIT_CONFIG=a git log": byConfig,
		"GIT_CONFIG_COUNT=1 git push": byVariable, "export GIT_CONFIG_COUNT=1; git push": byVariable, "export GIT_CONFIG_COUNT=1; git mine": byVariable, "export GIT_CONFIG_COUNT=1; git subtree push": byVariable,
		"export GIT_'CONFIG'_COUNT=1; git push": byVariable, `export GIT_"CONF"IG_COUNT=1; git push`: byVariable, `export GIT_CON\FIG_COUNT=1; git send-pack`: byVariable, "export GIT_CONFIG_COUNT=1; git http-push": byVariable,
		"export GIT_CONFIG_COUNT=1": "", "echo GIT_CONFIG_COUNT": "", "ls; git push --dry-run": "", "export GIT_CONFI=1; git push": "", "GIT_DIR=a git log": "", "git -c user.name=alias.x log": "",
		"git -c aliases=1 log": "", "echo GIT_CONFIG_COUNT; git log": "", "GIT_CONFIG_COUNT=1 ls; git log": "", "bash -c 'export GIT_CONFIG_COUNT=1'; git push": byVariable,
		"bash <<E\nexport GIT_CONFIG_COUNT=1; git push\nE": byVariable, "cat <<E\n$(export GIT_CONFIG_COUNT=1; git push)\nE": byVariable,
	})
	sets := map[string]string{
		"export GIT_CONFIG_COUNT=1; git status": byVariable, "printf -v GIT_CONFIG_COUNT 1; git log": byVariable, "printf  -v GIT_CONFIG_COUNT 1; git log": byVariable, "read GIT_CONFIG_COUNT; git log": byVariable,
		"declare -x GIT_CONFIG_COUNT=1; git log": byVariable, "env GIT_CONFIG_COUNT=1 ls; git log": byVariable, "echo a > printf; echo GIT_CONFIG_COUNT; git log": "", "exported=GIT_CONFIG; git log": "",
		"export GIT_CONFIG_COUNT=1; ls": "", "printf x GIT_CONFIG; git log": "",
		"reexport GIT_CONFIG; git log": "", "sprintf -v GIT_CONFIG; git log": "", "printf -vx GIT_CONFIG; git log": "",
	}
	c.expect(t, "subagent", sets)
	for command := range sets {
		sets[command] = ""
	}
	c.expect(t, "main", sets)
}

func TestGitAddForce(t *testing.T) {
	const forced = "`git add -f` commits files the project ignores on purpose. Add the files you changed by name."
	called(t).everyone(t, map[string]string{
		"git add -f a": forced, "git add --force a": forced, "git add -vf a": forced, "git add a -f": forced, "git -C sub add -f a": forced, "git add -- -f": "", "git add a": "", "git add -v a": "", "git rm -f a/b": "",
	})
}

// isolated are the calls that discard work, refused where other agents share the stash and the files.
func isolated() map[string]string {
	const merged, cleaned = "`git reset --merge` discards work.", "`git clean` deletes untracked files, yours or another agent's. Delete the files you made by name."
	return map[string]string{
		"git reset --hard": hardReset, "git reset --hard HEAD~1": hardReset, "git reset HEAD --hard": hardReset, "git reset --merge": merged, "git reset --mer a": merged, "git reset": "", "git reset --soft a": "", "git reset --mixed": "", "git reset --keep a": "", "git reset --har": "",
		"git reset --m a": "", "git checkout --f a": "", "git switch --d a": "", // git takes none of these for one option
		"git clean -f": cleaned, "git clean -fd": cleaned, "git clean -xdf a": cleaned, "git clean --force": cleaned, "git clean -n": "", "git clean -fn": "", "git clean -f -n": "", "git clean": "", "git clean -d": "",
		"git stash": stashed, "git stash -u": stashed, "git stash pop": stashed, "git stash push -m list": stashed, "git stash list": "", "git stash show -p": "", "git stash -q list": "",
		"git checkout .": "`git checkout" + wholeTree, "git checkout -- .": wholeTree, "git checkout :/": wholeTree, "git checkout HEAD '*'": wholeTree, "git restore .": "`git restore" + wholeTree, "git restore --staged :/": wholeTree, "git restore -- '*'": wholeTree,
		"git checkout a": "", "git restore a": "", "git restore -q a": "", "git switch .": "",
		"git checkout -f": "a forced `git checkout" + byForce, "git checkout --force a": byForce, "git checkout --for a": byForce, "git checkout -b f": "", "git checkout -bf": "", "git switch -f a": "a forced `git switch" + byForce,
		"git switch --force a": byForce, "git switch --discard-changes a": byForce, "git switch --dis a": byForce, "git switch -c f": "", "git switch -cf": "", "git switch a": "", "git restore --force a": "", "git checkout --discard-changes a": "",
		"git log --hard": "", "git commit -m '--hard .'": "", "git log stash": "",
		// each way to start git
		"git -C sub reset --hard": hardReset, "git --git-dir=x reset --hard": hardReset, "env git reset --hard": hardReset, "command git reset --hard": hardReset, "/usr/bin/git reset --hard": hardReset, "echo a | xargs git reset --hard": hardReset,
		"(git reset --hard)": hardReset, "for a in b; do git reset --hard; done": hardReset, "bash -c 'git reset --hard'": hardReset, "ls && git reset --hard; ls": hardReset, "echo git reset --hard": "", "git -c a.b=c stash": stashed,
	}
}

func TestGitDiscards(t *testing.T) {
	c, want := called(t), isolated()
	for _, option := range []string{"message", "file", "author", "date", "cleanup", "fixup", "squash", "reuse-message", "reedit-message", "template", "trailer", "pathspec-from-file"} {
		want["git stash --"+option+" list"] = stashed // the value of an option is not what the stash is asked to do
	}
	want["git stash > MAIN/.claude/tmp/nonslop/a"] = stashed // the rule on git comes before the one on files
	c.expect(t, "subagent", want)
	c.expect(t, "worktree", want)
	delete(want, "git stash > MAIN/.claude/tmp/nonslop/a")
	for command := range want {
		want[command] = ""
	}
	c.expect(t, "main", want)
}

// Where git names no checkout, the main session may be in a linked worktree all the same.
func TestGitDiscardsUntold(t *testing.T) {
	c, want := called(t), isolated()
	outside := c.folders.Replace("OUT/alone")
	write(t, outside+"/"+config.Name, "", 0o600)
	maps.DeleteFunc(want, func(command, text string) bool { return strings.Contains(command, "bash -c") }) // its script is as good as the others
	t.Run("git works", func(t *testing.T) {
		for command := range want {
			if got := Check(map[string]any{"cwd": outside, "session_id": "s", "tool_name": "Bash", "tool_input": ofCommand(command)}); got != "" {
				t.Errorf("outside a repository: %q: %q", command, got)
			}
		}
		bare := c
		bare.tree = outside + "/bare" // no folder above has a .git, but git names a checkout
		git(t, outside, "init", "-q", "--bare", bare.tree)
		bare.expect(t, "worktree", map[string]string{"git stash": stashed, "git status": ""})
	})
	t.Chdir(t.TempDir()) // the guard's own log goes to the folder that the git below names
	for _, lines := range []string{"exit 128", "exit 0", "exit 1", "case $1 in --list-cmds*) echo stash;; *) exit 128;; esac"} {
		t.Run(lines, func(t *testing.T) {
			fakeGit(t, lines)
			works, told := strings.Contains(lines, "echo stash"), maps.Clone(want)
			for command, text := range want {
				if works && text != "" { // git is fine, and cannot read the .git that is there
					told[command] = "/.git` (the repository may have pruned this worktree), so whose work `git "
				}
			}
			c.expect(t, "subagent", want)
			c.expect(t, "main", told)
			c.expect(t, "worktree", told)
			worktree := c.tree
			c.tree = outside
			text, found := stashed, stashed
			if works {
				text, found = "", "git cannot read `" // without a .git, and with one
			}
			c.expect(t, "worktree", map[string]string{"git stash": text, "git status": ""})
			c.tree = worktree + "/sub" // the .git is above it
			c.expect(t, "worktree", map[string]string{"git stash": found, "git status": ""})
			c.tree = outside + "/" + config.Name // no folder, so nothing tells whether it has a .git
			c.expect(t, "worktree", map[string]string{"git stash": found, "git status": ""})
			c.tree = outside + "/link"
			link(t, worktree+"/sub", c.tree)
			c.expect(t, "worktree", map[string]string{"git stash": found})
			if err := os.Remove(c.tree); err != nil {
				t.Fatal(err)
			}
			c.tree = worktree
		})
	}
	t.Run("no git", func(t *testing.T) {
		t.Setenv("PATH", t.TempDir())
		const commit = "git commit -m '--hard .'"
		if got := crashOf(func() { c.ask("main", commit) }); !strings.Contains(got, "not found") { // what is staged cannot be told
			t.Errorf("a commit: crash %q", got)
		}
		delete(want, commit)
		c.everyone(t, want)
	})
	t.Run("git hangs", func(t *testing.T) {
		defer func(old time.Duration) { gitLimit = old }(gitLimit)
		gitLimit = 50 * time.Millisecond
		fakeGit(t, "exec sleep 60")
		maps.DeleteFunc(want, func(_, text string) bool { return text == "" })
		for command := range want {
			if got := crashOf(func() { c.ask("worktree", command) }); !strings.Contains(got, "git took too long") { // a crash refuses the call
				t.Errorf("%q: %q", command, got)
			}
		}
	})
}

func TestGitAlias(t *testing.T) {
	c := called(t)
	c.alias(t, map[string]string{
		"st": "status", "x": "reset --hard", "xs": "!git reset --hard", "r": "reset", "rs": "!git reset", "cfg": "config", "say": "!echo", "q": "'log", "qs": "!echo 'a", "two": "x", "log": "reset --hard", "force": "add -f",
		"n1": "st", "n2": "n1", "n3": "n2", "n4": "n3", "n5": "n4", "loop": "loop", "quoted": `log --grep "reset --hard"`, "rmtmp": "!rm -r .claude/tmp", "self": "!echo hi; git x", "blank": "", "w": "!touch .claude/tmp/nonslop/a",
		"section.y": "send-pack", "up": "!touch ../.claude/tmp/nonslop/a", "a0": "reset --hard", "a9": "reset --hard",
	})
	const ofX = "`git x` is an alias for `reset --hard`: " + hardReset
	c.expect(t, "subagent", map[string]string{
		"git st": "", "git none": "", "git say reset --hard": "", "git log": "", "git quoted": "", "git x": ofX, "git x HEAD": ofX, "git xs": "`git xs` is an alias for `!git reset --hard`: " + hardReset,
		"git r --hard": "`git r` is an alias for `reset`: " + hardReset, "git rs --hard": hardReset, "git rs 'a b' --hard": hardReset, "git r --soft": "", "git -C sub x": ofX, "git -C none x": notRead + "x` runs",
		"git two": "`git two` is an alias for `x`: " + ofX, "git self": ofX, "git cfg core.hooksPath x": "`git cfg` is an alias for `config`: `git config core.hooksPath` " + noHooks,
		"git n3": "", "git n4": notRead + "st` runs", "git n5": "`git n5` is an alias for `n4`: `git n4` is an alias for `n3`: `git n3` is an alias for `n2`: `git n2` is an alias for `n1`: " + notRead + "n1` runs", "git loop": notRead + "loop` runs",
		"git q": notRead + "q` runs", "git qs": "", "git blank": notRead + "blank` runs", "git config a.b c; git st": notRead + "st` runs", "git st; git config --get a.b": notRead + "st` runs", "git log; git config a.b c": "",
		"git force a": "`git force` is an alias for `add -f`: `git add -f`", "bash -c 'git x'": ofX, "git X": "`git X` is an alias for `reset --hard`: " + hardReset, "git section.y": "pushes past",
		// every rule judges what an alias stands for, and at the top of the worktree when it is a shell command
		"git w": "`git w` is an alias for `!touch .claude/tmp/nonslop/a`: `.claude/tmp/nonslop/a` is nonslop's own state", "cd sub; git w": "alias for `!touch", "git -C sub w": "alias for `!touch",
		"cd .git; git up":           "alias for `!touch", // there is no top here, so it runs in the folder itself
		"cd OUT && git -C MAIN two": "`git two` is an alias for `x`: " + ofX, "git say 'a; git reset --hard'": "", "git a0": hardReset, "git a9": hardReset,
		// git's config cannot hold an alias of these names
		"git 'a\nb.c'": "", "git 1a": "", "git a_b": "", "git a.": "", "git é": "",
	})
	c.expect(t, "worktree", map[string]string{"git x": ofX, "git xs": hardReset, "git st": ""})
	c.expect(t, "main", map[string]string{"git x": "", "git xs": "", "git force a": "add -f", "git loop": notRead + "loop` runs", "git st": "", "git self": ""})
}

// A git that cannot tell what a name stands for refuses the call: the alias may be a push to the default branch.
func TestGitAliasUnread(t *testing.T) {
	c := called(t)
	t.Chdir(t.TempDir()) // the guard's own log goes to the folder that the git below names
	defer func(old time.Duration) { gitLimit = old }(gitLimit)
	gitLimit = time.Second
	t.Run("after the alias", func(t *testing.T) {
		fakeGit(t, "case $1 in config) echo '!ls';; --list-cmds*) echo log;; *) exec sleep 60;; esac")
		for _, command := range []string{"git p", "git subtree push origin b"} {
			if got := crashOf(func() { c.ask("main", command) }); !strings.Contains(got, "git took too long") { // a crash refuses the call
				t.Errorf("%q: %q", command, got)
			}
		}
	})
	for lines, want := range map[string]string{
		"echo '!ls'; exit 1": notRead + "p` runs", "exit 0": notRead + "p` runs", "exit 1": notRead + "p` runs", "exit 128": notRead + "p` runs", "exec sleep 60": notRead + "p` runs", "case $1 in config) exit 128;; esac; echo p": "", "echo -": "",
		"case $1 in config) exec sleep 60;; esac":   notRead + "p` runs",
		"echo '!" + strings.Repeat("$(", 100) + "'": notRead + "p` runs", // nested too deeply
	} {
		t.Run(lines, func(t *testing.T) {
			fakeGit(t, lines)
			c.expect(t, "main", map[string]string{"git p": want})
			c.expect(t, "subagent", map[string]string{"git p": want, "git log": ""})
		})
	}
	t.Run("no git", func(t *testing.T) {
		t.Setenv("PATH", t.TempDir())
		c.expect(t, "main", map[string]string{"git p": notRead + "p` runs", "git log": ""})
	})
}

// The guard runs before every command, so a usual one starts no git at all.
func TestUsualCommandsStartNoGit(t *testing.T) {
	c := called(t)
	starts := countingGit(t)
	for command, most := range map[string]int{
		"ls": 0, "git status": 0, "git diff": 0, "git log": 0, "git add a": 0, "git add a; git status": 0, "echo $GIT_CONFIG_COUNT; git status": 0,
		"git stash list": 0, "git reset a": 0,
		"git commit -m x": 1, "git add a; git commit -m x": 1, // what is staged is known only to git
		"git mine": 2, "git mine; git mine": 3, // one for the names of git's own, one for each alias
	} {
		for _, who := range []string{"main", "subagent", "worktree"} {
			starts()
			c.ask(who, command)
			if got := starts(); got > most {
				t.Errorf("%s: %q started git %d times, want at most %d", who, command, got, most)
			}
		}
	}
	// other names are git's own too, which git itself is asked for once
	c.ask("main", "git whatchanged; git whatchanged; git hook run a")
	if got := starts(); got != 1 {
		t.Errorf("git was started %d times for its own names", got)
	}
}

// builtins only saves a question to git: each name in it comes with git, as a builtin or, in an older one, as a script.
func TestBuiltins(t *testing.T) {
	names, ok := config.Git(time.Minute, "", "--list-cmds=main")
	if !ok {
		t.Fatal("git did not list its subcommands")
	}
	for _, name := range builtins {
		if !strings.Contains("\n"+names+"\n", "\n"+name+"\n") {
			t.Errorf("git has no %s", name)
		}
	}
}

// What the rule cannot find out is an error, and no more is judged once the time is over.
func TestGitErrors(t *testing.T) {
	main, _ := worktree(t)
	git(t, main, "config", "alias.x", "status")
	git(t, main, "config", "alias.s", "stash")
	part := func(command string) *shell.Simple {
		found, err := shell.Commands(command, time.Now().Add(time.Minute))
		if err != nil {
			t.Fatal(err)
		}
		return found.Simples[0]
	}
	lost := errors.New("no project")
	g := gitCalls{here: func() (*Project, error) { return nil, lost }, deadline: time.Now().Add(time.Minute), git: config.Git}
	if _, hit, err := g.of(part("git stash"))(shell.Place{Folder: main}); hit != "" || !errors.Is(err, lost) {
		t.Errorf("without a project: %q, %v", hit, err)
	}
	g.judges = []judge{g.of}
	if _, _, err := g.of(part("git s"))(shell.Place{Folder: main}); !errors.Is(err, lost) {
		t.Errorf("without a project for an alias: %v", err)
	}
	if _, _, err := g.of(part("git -C " + strings.Repeat("a", 300) + " s"))(shell.Place{Folder: main}); err == nil {
		t.Error("a folder that cannot be looked at gives no error")
	}
	g.deadline = time.Now().Add(-time.Second)
	if _, hit, err := g.of(part("git x"))(shell.Place{Folder: main}); hit != "" || !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("out of time: %q, %v", hit, err)
	}
}
