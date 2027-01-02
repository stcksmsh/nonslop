package guard

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const ends = "a file in the installed nonslop plugin ends with that path"

// bashAt asks the guard about this command, called from cwd.
func bashAt(cwd, command string) string {
	return Check(map[string]any{"cwd": cwd, "tool_name": "Bash", "tool_input": ofCommand(command)})
}

// expectBash compares what the guard says to each command called from cwd. PLUGIN, MAIN and OUT in a command are
// folders. The reason must hold the text, and "" is for an allowed call.
func expectBash(t *testing.T, cwd string, folders *strings.Replacer, want map[string]string) {
	t.Helper()
	for command, text := range want {
		command = folders.Replace(command)
		if got := bashAt(cwd, command); text == "" && got != "" || !strings.Contains(got, text) {
			t.Errorf("%q in %s: %q, want %q", command, cwd, got, text)
		}
	}
}

// project returns a worktree, and the folders PLUGIN, MAIN and OUT that its commands name.
func project(t *testing.T) (tree string, folders *strings.Replacer) {
	t.Helper()
	main, tree := worktree(t)
	outside := t.TempDir()
	machineToml(t, "")
	t.Setenv("HOME", outside+"/home")
	t.Setenv("CDPATH", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", outside+"/plugin")
	for _, file := range []string{
		main + "/a", main + "/sub/a", tree + "/sub/a", main + "/.claude/worktrees/other/a", outside + "/plugin/hooks/hooks.json",
		outside + "/plugin/tools/slop/slop.py", outside + "/plugin/README.md", outside + "/plugin/docs/a/b.md", outside + "/plugin/.git/hooks/c",
		outside + "/plugin/scripts/__pycache__/d.pyc",
	} {
		write(t, file, "", 0o600)
	}
	return tree, strings.NewReplacer("PLUGIN", outside+"/plugin", "MAIN", main, "OUT", outside)
}

func TestWriteOfACommand(t *testing.T) {
	tree, folders := project(t)
	settings := os.Getenv("XDG_CONFIG_HOME") + "/nonslop/machine.toml"
	expectBash(t, tree, folders, map[string]string{
		"echo x >a": "", "echo x >sub/a": "", "touch OUT/a": "", "cat MAIN/a": "", "touch ../other/a": "", "touch MAIN/.claude/tmp/a": "",
		"echo x >MAIN/a": checkout, "touch ../../../a": checkout, "cp a MAIN": checkout, "cp -t MAIN a": checkout, "git -C MAIN restore a": checkout, "sed -i p MAIN/a": checkout,
		"python3 -c \"open('MAIN/a','w')\"": checkout, "ls; touch a MAIN/a": checkout, "bash -c 'touch MAIN/a'": checkout, "echo $(touch MAIN/a)": checkout,
		"tee .claude/tmp/nonslop/a": state, "rm -r MAIN/.claude/tmp/nonslop": state, "touch " + settings: owner, "cp a " + filepath.Dir(settings): owner,
		"rm PLUGIN/hooks/hooks.json": plugin, "touch PLUGIN/new": plugin, "touch ~/.claude/plugins/cache/nonslop/a": plugin,
		// where a part runs
		"cd MAIN && touch a": checkout, "cd MAIN && ls && cat a": "", "cd MAIN && cd - && touch a": checkout, "cd MAIN; touch a": checkout, "ls; touch a; cd MAIN": checkout,
		"touch a; cd MAIN": "", "touch a && cd MAIN": "", "cd OUT && touch a": "", "cd OUT && cd MAIN/sub && touch ../a": checkout, "cd sub && touch ../a": "",
		"cd ../../.. && touch a": checkout, "cd PLUGIN/hooks && touch a": plugin,
		// code in a heredoc is read from where the command starts
		"python3 <<E\nopen('MAIN/a', 'w')\nE": checkout, "python3 <<'E'\nopen('MAIN/a', 'w')\nE": checkout, "node <<E\nwrite('../../../a')\nE": checkout,
		"cat <<E\nwrite MAIN/a\nE": "", "python3 <<E\nprint('MAIN/a')\nE": "", "cd MAIN && python3 <<E\nwrite('sub/a')\nE": "",
	})
}

// After a cd to a variable the folder may be one of the plugin.
func TestWriteInAnUnknownFolder(t *testing.T) {
	tree, folders := project(t)
	want := map[string]string{
		"cd \"$D\"; touch hooks/hooks.json": ends, "cd \"$D/hooks\"; touch hooks.json": ends, "cd \"$D/x\"; touch ../hooks/hooks.json": ends, "cd \"$D\"; touch ../../../../../../hooks/hooks.json": ends,
		"cd \"$D\"; touch tools/slop/slop.py": ends, "cd \"$D\"; touch slop/slop.py": ends, "cd \"$D/slop\"; touch ./slop.py": ends,
		"touch hooks/hooks.json; cd \"$D\"": "", "cd \"$D\"; touch slop.py": "", "cd \"$D\"; touch README.md": "", "cd \"$D\"; touch a/b.md": "", "cd \"$D\"; touch docs/a/b.md": "",
		"cd \"$D\"; touch hooks/new": "", "cd \"$D\"; touch hooks/c": "", "cd \"$D\"; touch __pycache__/d.pyc": "", "cd \"$D\"; touch OUT/hooks/hooks.json": "", "cd sub; touch hooks/hooks.json": "",
	}
	expectBash(t, tree, folders, want)
	t.Setenv("CLAUDE_PLUGIN_ROOT", tree)
	write(t, tree+"/hooks/hooks.json", "", 0o600)
	expectBash(t, tree, folders, map[string]string{"cd \"$D\"; touch hooks/hooks.json": ""})
}

// A plugin of too many files to list may hold any.
func TestWriteInAnUnknownFolderWithALargePlugin(t *testing.T) {
	tree, folders := project(t)
	large := folders.Replace("PLUGIN/docs/")
	command := map[string]string{"cd \"$D\"; touch sub/new": ""}
	for i := range maxPluginFiles - 4 { // project makes four that count
		write(t, fmt.Sprint(large, i), "", 0o600)
	}
	expectBash(t, tree, folders, command)
	write(t, large+"last", "", 0o600)
	expectBash(t, tree, folders, map[string]string{"cd \"$D\"; touch sub/new": ends, "cd \"$D\"; touch OUT/new": ""})
}

// Every folder with gates counts, and a plugin that is not there has none.
func TestGateFolders(t *testing.T) {
	tree, folders := project(t)
	for _, folder := range strings.Fields(".claude-plugin agents cli hooks rules scripts skills templates tools") {
		write(t, folders.Replace("PLUGIN/"+folder+"/gate"), "", 0o600)
		expectBash(t, tree, folders, map[string]string{"cd \"$D\"; touch " + folder + "/gate": ends})
	}
	t.Setenv("CLAUDE_PLUGIN_ROOT", folders.Replace("OUT/none"))
	expectBash(t, tree, folders, map[string]string{"cd \"$D\"; touch hooks/gate": ""})
}

// The checkout that git names may be behind a link.
func TestWriteIntoACheckoutBehindALink(t *testing.T) {
	tree, folders := project(t)
	link(t, folders.Replace("MAIN"), folders.Replace("OUT/link"))
	write(t, tree+"/.git", folders.Replace("gitdir: OUT/link/.git/worktrees/w\n"), 0o600)
	expectBash(t, tree, folders, map[string]string{"touch MAIN/a": checkout, "touch OUT/link/a": checkout, "touch a": ""})
}

// Path guard comes first, as in the Python guard, and a message file counts in every folder where git may run.
func TestPathRuleBesideAttribution(t *testing.T) {
	tree, folders := project(t)
	write(t, tree+"/sub/f", credit, 0o600)
	write(t, tree+"/other/g", credit, 0o600)
	expectBash(t, tree, folders, map[string]string{
		// a program cd leaves the chain where it stands, in a folder that is among the places of no other part
		"/usr/bin/cd sub && cd other && git commit -F g": credit, "/bin/cd sub && cd other && git commit -F g": credit, "cd sub && cd other && git commit -F g": "",
		"git commit -m '" + credit + "'; touch MAIN/a": checkout, "touch MAIN/a; gradle a; cat": checkout,
		"cd sub; git commit -F f": credit, "cd sub && git commit -F f": credit, "git commit -F f": "", "cd OUT; git commit -F f": "",
	})
}

// A program whose name has a backtick or a `$` may be anything, also a cd back: what follows may still run where the
// command started, in a worktree beside the main checkout.
func TestWriteAfterAnUnknownProgram(t *testing.T) {
	_, folders := project(t)
	main := folders.Replace("MAIN")
	beside := filepath.Dir(main) + "/beside"
	git(t, main, "worktree", "add", "-q", "-b", "beside", beside)
	write(t, beside+"/sub/a", "", 0o600)
	expectBash(t, beside, strings.NewReplacer("P", filepath.Base(main)), map[string]string{
		"cd sub && '`x`' && touch ../P/a": checkout, "cd sub && '$x' && touch ../P/a": checkout, "touch ../P/a": checkout, "cd sub && x && touch ../P/a": "",
	})
}

// git takes a few milliseconds, so it is asked only when a command writes or reads a message file, and then once.
func TestWriteStartsGitOnce(t *testing.T) {
	machineToml(t, "")
	t.Setenv("HOME", t.TempDir())
	start := wired(t, "")
	write(t, start+"/a/b", "", 0o600)
	for command, want := range map[string]string{
		"ls": "", "cd a && cat b": "", "grep -rn x src": "", "go test ./...": "", "cd \"$D\"; cat <<E\nwrite /a\nE": "", "git add b": "", "": "",
		"git commit -m a": "call\n", "touch b; git commit -F b": "call\ncall\n", // one call more, for what is staged
		"echo x > a/b": "call\n", "cd a; touch b; rm c; gh pr create -F b": "call\n", "python3 <<E\nwrite /a\nE\ntouch b": "call\n",
		// a removal asks once more when it takes a folder: for the list of the worktrees
		"rm a/b": "call\n", "rm -r none": "call\n", "find a -name b": "", "git worktree list": "", "git worktree remove none": "", "rm -r a": "call\ncall\n", "rm -r a; rmdir a": "call\ncall\n",
	} {
		calls := fakeGit(t, "exit 1")
		if got := bashAt(start, command); got != "" {
			t.Errorf("%q is refused: %q", command, got)
		}
		if text, _ := os.ReadFile(calls); string(text) != want {
			t.Errorf("%q: git calls %q, want %q", command, text, want)
		}
	}
}

func TestWritePastTheDeadlineIsRefused(t *testing.T) {
	machineToml(t, "")
	found, err := shell.Commands("touch a", time.Now().Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	walk := shell.Walk{Places: []shell.Place{{Folder: "/"}}}
	here := func() (*Project, error) { return &Project{cache: "/c"}, nil }
	if _, err := WriteReason(found, walk, here, time.Now().Add(-time.Second)); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("past the deadline: %v", err)
	}
	// the command is read in time, but where its parts run is not found in time
	defer func() { follow = shell.Follow }()
	follow = func(string, string, []*shell.Simple, time.Time) (shell.Walk, error) {
		return shell.Walk{}, shell.ErrOutOfTime
	}
	if got := bashIn(t, "", ofCommand("touch a"), ""); got != tooSlow {
		t.Errorf("the walk is late: %q", got)
	}
	follow = shell.Follow
	// git is slow
	defer func(old time.Duration) { checkLimit = old }(checkLimit)
	checkLimit = 500 * time.Millisecond
	fakeGit(t, "sleep 0.6; exit 1")
	if got := bashIn(t, "", ofCommand("touch a"), ""); got != tooSlow {
		t.Errorf("the guard: %q", got)
	}
}

// Without the answer of git it is not known what to protect.
func TestWriteIsRefusedWhenGitHangs(t *testing.T) {
	machineToml(t, "")
	defer func(old time.Duration) { gitLimit = old }(gitLimit)
	gitLimit = 200 * time.Millisecond
	fakeGit(t, "exec sleep 60")
	start := wired(t, "")
	for _, command := range []string{"touch a", "python3 <<E\nwrite /a\nE"} {
		if got := crashOf(func() { bashAt(start, command) }); got != "TimeoutExpired: git took too long" {
			t.Errorf("%q: crash %q", command, got)
		}
	}
	if got := crashOf(func() { bashAt(start, "cd 'a\x00'; touch b") }); got == "" {
		t.Error("a folder with a NUL is no reason to refuse")
	}
}

// Without a home folder the settings of the owner and the installed plugins are nowhere, so no write is judged.
func TestUnknownHomeFolder(t *testing.T) {
	tree, folders := project(t)
	t.Setenv("XDG_CONFIG_HOME", "")
	t.Setenv("HOME", "")
	if err := os.Unsetenv("HOME"); err != nil {
		t.Fatal(err)
	}
	expectBash(t, tree, folders, map[string]string{"touch a": ""}) // the account of the process has one
	defer func() { expandUser = pypath.ExpandUser }()
	expandUser = func(path string) string { return path }
	for name, call := range map[string]func(){"an edit": func() { Check(edit(tree, "a")) }, "a command": func() { bashAt(tree, "touch a") }} {
		if got := crashOf(call); got != "RuntimeError: Could not determine home directory." {
			t.Errorf("%s: crash %q", name, got)
		}
	}
	if got := bashAt(tree, "ls"); got != "" {
		t.Errorf("a command that writes nothing: %q", got)
	}
}
