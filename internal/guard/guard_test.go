package guard

import (
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/hook"
)

func write(t *testing.T, path, text string, mode os.FileMode) {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(text), mode); err != nil {
		t.Fatal(err)
	}
}

// wired returns a new folder with a config of this text.
func wired(t *testing.T, text string) string {
	t.Helper()
	folder := t.TempDir()
	write(t, folder+"/"+config.Name, text, 0o600)
	return folder
}

// fakeGit puts a git of the given shell lines on PATH that also notes each call, and returns the file of notes.
func fakeGit(t *testing.T, lines string) string {
	t.Helper()
	folder := t.TempDir()
	write(t, folder+"/git", "#!/bin/sh\necho call >> '"+folder+"/calls'\n"+lines+"\n", 0o700)
	t.Setenv("PATH", folder+":"+os.Getenv("PATH"))
	return folder + "/calls"
}

// crashOf returns what run panics with, or "".
func crashOf(run func()) (text string) {
	defer func() {
		if crash := recover(); crash != nil {
			text = hook.CrashText(crash)
		}
	}()
	run()
	return ""
}

// In "slow" each call ends within the limit and fails, so only a limit that all of them share refuses.
func TestGitCallsShareOneLimit(t *testing.T) {
	if gitLimit > time.Minute {
		t.Errorf("gitLimit is %v, want at most a minute", gitLimit)
	}
	defer func(limit time.Duration) { gitLimit = limit }(gitLimit)
	gitLimit = time.Second
	tree := t.TempDir()
	write(t, tree+"/.git", "gitdir: /nowhere", 0o600)
	for name, lines := range map[string]string{"slow": "sleep 0.4; exit 1", "hanging": "exec sleep 60"} {
		t.Run(name, func(t *testing.T) {
			fakeGit(t, lines)
			started := time.Now()
			got := crashOf(func() { Check(map[string]any{"cwd": tree, "agent_id": "a1"}) })
			if got != "TimeoutExpired: git took too long" {
				t.Errorf("crash %q", got)
			}
			if took := time.Since(started); took > 5*time.Second {
				t.Errorf("took %v", took)
			}
		})
	}
}

func TestOrdinaryCallStartsNoGit(t *testing.T) {
	calls := fakeGit(t, "exit 1")
	input := map[string]any{"cwd": wired(t, ""), "agent_id": "a1", "tool_name": "Bash",
		"tool_input": map[string]any{"command": "ls"}}
	if got := Check(input); got != "" {
		t.Errorf("refused: %s", got)
	}
	if _, err := os.Stat(calls); err == nil {
		t.Error("git was started")
	}
}

// refuse stands in for a rule.
func refuse(rule string) rules {
	return func(map[string]any, config.Table, string, string) (string, string) { return rule, "no" }
}

func TestRefusalIsLogged(t *testing.T) {
	for rule, file := range map[string]string{"path-guard": "guard", "merge-guard": "merge-guard"} {
		root := wired(t, "")
		if out, err := exec.Command("git", "init", "-q", root).CombinedOutput(); err != nil {
			t.Fatal(err, string(out))
		}
		input := map[string]any{"cwd": root, "session_id": "<s>", "tool_name": "Bash",
			"tool_input": map[string]any{"command": "secret"}}
		if got := check(input, refuse(rule)); got != "no" {
			t.Errorf("reason %q", got)
		}
		line, err := os.ReadFile(root + "/.claude/tmp/nonslop/" + file + ".jsonl")
		if err != nil {
			t.Fatal(err)
		}
		var got map[string]any
		if err := json.Unmarshal(line, &got); err != nil {
			t.Fatal(err)
		}
		if _, err := time.Parse("2006-01-02T15:04:05-0700", fmt.Sprint(got["ts"])); err != nil {
			t.Error(err)
		}
		delete(got, "ts")
		want := map[string]any{"event": file, "session": "<s>", "agent": "", "decision": "deny", "rule": rule, "tool": "Bash"}
		if fmt.Sprint(got) != fmt.Sprint(want) {
			t.Errorf("logged %v, want %v", got, want)
		}
	}
}

func TestLogThatCannotBeWrittenChangesNothing(t *testing.T) {
	root := wired(t, "")
	write(t, root+"/.claude/tmp", "a file", 0o600)
	if got := check(map[string]any{"cwd": root, "tool_name": "Bash"}, refuse("path-guard")); got != "no" {
		t.Errorf("reason %q", got)
	}
}

func TestSettingsOfAWrongTypeCrash(t *testing.T) {
	for _, text := range []string{"env = 3", "[env]\nscratch = 3", "guard = []"} {
		root := wired(t, text)
		got := crashOf(func() { Check(map[string]any{"cwd": root, "tool_name": "Read"}) })
		if !strings.HasPrefix(got, "TypeError: [") {
			t.Errorf("%q: crash %q", text, got)
		}
	}
}
