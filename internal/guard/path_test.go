package guard

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
)

func git(t *testing.T, folder string, args ...string) {
	t.Helper()
	command := exec.Command("git", append([]string{"-c", "user.name=t", "-c", "user.email=t@t"}, args...)...)
	command.Dir = folder
	if out, err := command.CombinedOutput(); err != nil {
		t.Fatal(args, err, string(out))
	}
}

// worktree returns a wired repository and a linked worktree of it.
func worktree(t *testing.T) (main, tree string) {
	t.Helper()
	main = wired(t, "")
	tree = main + "/.claude/worktrees/w"
	git(t, main, "init", "-q")
	git(t, main, "add", config.Name)
	git(t, main, "commit", "-qm", "base")
	git(t, main, "worktree", "add", "-q", "-b", "w", tree)
	return main, tree
}

func link(t *testing.T, target, path string) {
	t.Helper()
	if err := os.Symlink(target, path); err != nil {
		t.Fatal(err)
	}
}

func edit(cwd, path string) map[string]any {
	return map[string]any{"cwd": cwd, "tool_name": "Edit", "tool_input": map[string]any{"file_path": path}}
}

const (
	state    = "is nonslop's own state"
	owner    = "holds the machine owner's nonslop settings"
	plugin   = "is inside the installed nonslop plugin"
	checkout = "is in the main checkout, but you work in the worktree"
)

func TestPathRule(t *testing.T) {
	main, tree := worktree(t)
	home, outside := t.TempDir(), t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_CONFIG_HOME", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", outside+"/plugin")
	cache := home + "/.claude/plugins/cache/nonslop"
	for _, file := range []string{
		main + "/a", main + "/sub/a", tree + "/sub/a", main + "/.claude/worktrees/other/a", outside + "/plugin/hooks/a",
		cache + "/nonslop/1.0/a",
	} {
		write(t, file, "", 0o600)
	}
	link(t, main+"/a", tree+"/link")
	link(t, main+"/sub", tree+"/folder")
	link(t, "sub/a", tree+"/own")
	for _, c := range []struct{ cwd, path, want string }{
		{tree, "sub/a", ""}, {tree, "gone/a", ""}, {tree, ".", ""}, {tree, tree, ""}, {tree, "own", ""}, {tree, outside + "/a", ""},
		{tree, "", ""}, {tree, "a b", ""}, {tree, "a\nb", ""}, {tree, "a\xffb", ""},
		{tree, main + "/a", checkout}, {tree, main, checkout}, {tree, main + "/gone/a b\n\xff", checkout}, {tree, "../../../a", checkout},
		{tree + "/sub", "../a", ""}, {tree + "/sub", "../../../../a", checkout},
		{tree, "link", checkout}, {tree, "folder/a", checkout}, {tree, "folder/../a", checkout}, {tree, tree + "x", ""},
		{tree, "../other/a", ""}, {tree, "..", ""}, {tree, "../..", checkout}, {tree, main + "/.claude/tmp/a", ""}, {tree, main + "/.claude/tmp", ""},
		{tree, main + "/.claude/tmpx", checkout}, {tree, main + "/.claude/tmp/nonslop/a", state},
		{main, "a", ""}, {main, main + "/sub/a", ""}, {main + "/sub", "../a", ""}, {main, "../a", ""}, {main, tree + "/sub/a", ""},
		{main, ".claude/tmp/a", ""}, {main, ".claude/tmp/nonslop", state}, {main, ".claude/tmp/nonslop/guard.jsonl", state},
		{main, ".claude/tmp/nonslop-x", ""}, {main + "/sub", "../.claude/tmp/nonslop/a", state}, {tree, ".claude/tmp/nonslop/a", state},
		{main, "~/.config/nonslop/machine.toml", owner}, {main, "$HOME/.config/nonslop", owner}, {main, "~/.config", ""},
		{main, "~/.config/nonslop/other", ""}, {main, "~/a", ""},
		{main, outside + "/plugin/hooks/a", plugin}, {main, outside + "/plugin", plugin}, {main, outside + "/plugin2", ""},
		{main, "~/.claude/plugins/cache/nonslop/nonslop/1.0/a", plugin}, {main, cache, plugin}, {main, filepath.Dir(cache), ""},
	} {
		got := Check(edit(c.cwd, c.path))
		if c.want == "" && got != "" || !strings.Contains(got, c.want) || got != "" && !strings.HasPrefix(got, "`"+c.path+"` ") {
			t.Errorf("%q in %s: %q, want %q", c.path, c.cwd, got, c.want)
		}
	}
	if got := Check(edit(tree, "../../../a")); !strings.Contains(got, "in the worktree `"+tree+"`. Use") {
		t.Errorf("the worktree is not named: %q", got)
	}
	for _, tool := range []string{"Write", "MultiEdit", "NotebookEdit"} {
		for _, field := range []string{"file_path", "notebook_path"} {
			input := map[string]any{"cwd": tree, "tool_name": tool, "tool_input": map[string]any{field: main + "/a"}}
			if got := Check(input); !strings.Contains(got, checkout) {
				t.Errorf("%s with %s: %q", tool, field, got)
			}
		}
	}
	if got := crashOf(func() { Check(edit(tree, "a\x00")) }); got != "ValueError: embedded null byte" {
		t.Errorf("crash %q", got)
	}
}

func TestScratchOfAnotherPlace(t *testing.T) {
	t.Setenv("GIT_CEILING_DIRECTORIES", "/")
	for text, c := range map[string]struct{ refused, allowed string }{
		"[env]\nscratch = \"/tmp/x/\"": {"tmp/x/nonslop/a", ".claude/tmp/nonslop/a"},
		"[env]\nscratch = \"\"":        {"", "nonslop/a"}, // the state is then below "/nonslop/", which no path starts with
		"[env]":                        {".claude/tmp/nonslop/a", "tmp/x/nonslop/a"},
	} {
		root := wired(t, text)
		if c.refused != "" && !strings.Contains(Check(edit(root, c.refused)), state) {
			t.Errorf("%q: %s is allowed", text, c.refused)
		}
		if got := Check(edit(root, c.allowed)); got != "" {
			t.Errorf("%q: %q", text, got)
		}
	}
}

// Where the plugin is developed, its files are the project's own.
func TestPluginDevelopedInTheProject(t *testing.T) {
	main, tree := worktree(t)
	outside, beside := wired(t, ""), t.TempDir()+"/tree"
	git(t, main, "worktree", "add", "-q", "-b", "beside", beside)
	t.Setenv("HOME", t.TempDir())
	for root, c := range map[string]struct{ cwd, path, want string }{
		main + "/plugin":            {main, "plugin/a", ""},
		tree + "/plugin":            {tree, "plugin/a", ""},
		beside + "/plugin":          {beside, "plugin/a", ""},
		main + "/plugin/":           {tree, main + "/plugin/a", checkout},
		outside + "/plugin":         {main, outside + "/plugin/a", plugin},
		filepath.Dir(outside) + "/": {outside, "a", ""},
	} {
		t.Setenv("CLAUDE_PLUGIN_ROOT", root)
		if got := Check(edit(c.cwd, c.path)); c.want == "" && got != "" || !strings.Contains(got, c.want) {
			t.Errorf("plugin in %s: %q, want %q", root, got, c.want)
		}
	}
}

// Without CLAUDE_PLUGIN_ROOT the plugin is the folder above the one that holds the binary.
func TestPluginOfTheBinary(t *testing.T) {
	t.Setenv("CLAUDE_PLUGIN_ROOT", "")
	binary, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if got, want := pluginRoot(), realPath("", filepath.Dir(filepath.Dir(binary))); got != want {
		t.Errorf("%s, want %s", got, want)
	}
}

func TestEditStartsGitOnce(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	for script, want := range map[string]string{"exit 1": "call\n", "echo /a/.git; echo /a": "call\n"} {
		calls, root := fakeGit(t, script), wired(t, "")
		if got := Check(edit(root, root+"/a")); got != "" {
			t.Errorf("refused: %q", got)
		}
		if text, _ := os.ReadFile(calls); string(text) != want {
			t.Errorf("git that runs %q is called: %q", script, text)
		}
		Check(edit(root, ""))
		if text, _ := os.ReadFile(calls); string(text) != want {
			t.Error("an edit without a path starts git")
		}
	}
}

func TestEditIsRefusedWhenGitHangs(t *testing.T) {
	defer func(old time.Duration) { gitLimit = old }(gitLimit)
	gitLimit = 200 * time.Millisecond
	fakeGit(t, "exec sleep 60")
	root := wired(t, "")
	if got := crashOf(func() { Check(edit(root, "a")) }); got != "TimeoutExpired: git took too long" {
		t.Errorf("crash %q", got)
	}
}

// The folder of the call counts, not the wired repository below it that gives the config.
func TestCallFromAboveTheProject(t *testing.T) {
	t.Setenv("GIT_CEILING_DIRECTORIES", "/")
	t.Setenv("HOME", t.TempDir())
	above := t.TempDir()
	write(t, above+"/repo/"+config.Name, "", 0o600)
	git(t, above+"/repo", "init", "-q")
	link(t, ".env", above+"/link")
	for tool, want := range map[string]string{"Edit": state, "Read": above + "/.env` holds secrets"} {
		path := map[string]string{"Edit": "repo/.claude/tmp/nonslop/a", "Read": "link"}[tool]
		input := map[string]any{"cwd": above, "tool_name": tool, "tool_input": map[string]any{"file_path": path}}
		if got := Check(input); !strings.Contains(got, want) {
			t.Errorf("%s of %s: %q", tool, path, got)
		}
	}
	if got := Check(edit(above, ".claude/tmp/nonslop/a")); got != "" {
		t.Errorf("a path that is not in the project: %q", got)
	}
}
