package guard

import (
	"os"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	pollLoop = "until gh pr checks 1; do sleep 30; done"
	tooSlow  = "this command took too long to check, or nests too deeply, so it was not checked. Split it into smaller calls."
)

// bashIn asks the guard about a Bash call in a project with this config.
func bashIn(t *testing.T, config string, fields map[string]any, agent string) string {
	t.Helper()
	return Check(map[string]any{"cwd": wired(t, config), "session_id": "s", "agent_id": agent, "tool_name": "Bash", "tool_input": fields})
}

func ofCommand(command string) map[string]any { return map[string]any{"command": command} }

// machineToml makes text the machine.toml of this test.
func machineToml(t *testing.T, text string) {
	t.Helper()
	folder := t.TempDir()
	t.Setenv("XDG_CONFIG_HOME", folder)
	write(t, folder+"/nonslop/machine.toml", text, 0o644)
}

func TestBashRules(t *testing.T) {
	machineToml(t, "")
	for _, test := range []struct{ command, agent, linux, elsewhere string }{
		{"ls", "", "", ""},
		{"", "", "", ""},
		{"cat", "", "this `cat` waits", "this `cat` waits"},
		{pollLoop + "; cat", "", "Do not poll CI by hand", "Do not poll CI by hand"},
		{"gradle a; cargo test; gradle a", "", "heavy build without the machine memory pool: `gradle a`, `cargo test`. Put `nonslop heavy -- ` directly before", ""},
		{"gradle a", "a1", "heavy build without the machine memory pool: `gradle a`. Put `nonslop heavy -- ` at the very start", ""},
		{"gradle a; " + pollLoop, "", "heavy build", "Do not poll CI by hand"},
	} {
		want := test.elsewhere
		if runtime.GOOS == "linux" {
			want = test.linux
		}
		got := bashIn(t, "", ofCommand(test.command), test.agent)
		if want == "" && got != "" || !strings.Contains(got, want) {
			t.Errorf("%q: %q, want %q in it", test.command, got, want)
		}
	}
}

func TestBackgroundCallMayWait(t *testing.T) {
	machineToml(t, "")
	for value, waits := range map[any]bool{true: false, "false": false, 1.0: false, false: true, 0.0: true, nil: true, "": true} {
		got := bashIn(t, "", map[string]any{"command": "cat", "run_in_background": value}, "")
		if (got != "") != waits {
			t.Errorf("cat with run_in_background=%v: %q", value, got)
		}
	}
	got := bashIn(t, "", map[string]any{"command": "gradle a", "run_in_background": true}, "")
	if (got != "") != (runtime.GOOS == "linux") {
		t.Errorf("a heavy build in the background: %q", got)
	}
}

func TestMachineOwnerTurnsHeavyBuildOff(t *testing.T) {
	machineToml(t, "enforce = false")
	if got := bashIn(t, "", ofCommand("gradle a"), ""); got != "" {
		t.Errorf("with enforce = false: %q", got)
	}
}

func TestPollingCanBeTurnedOff(t *testing.T) {
	for config, refuses := range map[string]bool{
		"": true, "[rules]\nci_polling = true": true, "[rules]\nci_polling = false": false,
	} {
		if got := bashIn(t, config, ofCommand(pollLoop), ""); (got != "") != refuses {
			t.Errorf("with %q: %q", config, got)
		}
	}
}

func TestPollingReadsNoLongCommand(t *testing.T) {
	const maxTracked = 16_384
	longest := pollLoop + " #" + strings.Repeat("é", maxTracked-len(pollLoop)-2)
	if got := bashIn(t, "", ofCommand(longest), ""); got == "" {
		t.Error("a command of maxTracked characters is not checked")
	}
	if got := bashIn(t, "", ofCommand(longest+"é"), ""); got != "" {
		t.Errorf("a longer command: %q", got)
	}
}

func TestFailedPollingCheckLetsTheCallPass(t *testing.T) {
	defer func(old func(string, bool, time.Time) (string, error)) { pollReason = old }(pollReason)
	var limit time.Duration
	for name, fail := range map[string]func(string, bool, time.Time) (string, error){
		"error": func(_ string, _ bool, deadline time.Time) (string, error) {
			limit = time.Until(deadline)
			return "refused", shell.ErrOutOfTime
		},
		"panic": func(string, bool, time.Time) (string, error) { panic("broken") },
	} {
		pollReason = fail
		if got := bashIn(t, "", ofCommand("ls"), ""); got != "" {
			t.Errorf("%s: %q", name, got)
		}
		if got := bashIn(t, "", ofCommand("cat"), ""); !strings.Contains(got, "waits for input") {
			t.Errorf("%s: the next rule is skipped: %q", name, got)
		}
	}
	if limit <= pollLimit/2 || limit > pollLimit {
		t.Errorf("the check has %v, want %v", limit, pollLimit)
	}

	defer func(old time.Duration) { checkLimit = old }(checkLimit)
	checkLimit = pollLimit / 3
	pollReason = func(_ string, _ bool, deadline time.Time) (string, error) {
		limit = time.Until(deadline)
		return "", nil
	}
	if bashIn(t, "", ofCommand("ls"), ""); limit > checkLimit {
		t.Errorf("the check has %v of the %v that are left", limit, checkLimit)
	}
}

func TestCommandPastTheDeadlineIsRefused(t *testing.T) {
	if checkLimit+gitLimit > 110*time.Second {
		t.Errorf("checkLimit %v and gitLimit %v do not fit in the hook's 120 s", checkLimit, gitLimit)
	}
	nested := strings.Repeat("$(", 200) + "ls" + strings.Repeat(")", 200)
	for _, machine := range []string{"", "enforce = false"} {
		machineToml(t, machine)
		if got := bashIn(t, "", ofCommand(nested), ""); got != tooSlow {
			t.Errorf("nested too deeply, machine.toml %q: %q", machine, got)
		}
		func() {
			defer func(limit time.Duration) { checkLimit = limit }(checkLimit)
			checkLimit = -time.Second
			if got := bashIn(t, "", ofCommand("ls"), ""); got != tooSlow {
				t.Errorf("past the deadline, machine.toml %q: %q", machine, got)
			}
		}()
	}
}

const credit = "Claude-Session: a"

func TestAttribution(t *testing.T) {
	machineToml(t, "")
	refuses := func(got string) bool {
		return strings.HasPrefix(got, "this records a line that credits Claude:\n- "+credit+"\nNo commit")
	}
	commit := ofCommand("git commit -m '" + credit + "'")
	for config, want := range map[string]bool{
		"": true, "[rules]": true, "[rules]\nno_attribution = true": true, "[rules]\nno_attribution = false": false,
		"[rules]\nno_attribution = \"false\"": true, "[rules]\nno_attribution = 0": true, "[rules]\nno_attribution = []": true,
		"rules = 3": true, "[rules]\nci_polling = false": true,
	} {
		if got := bashIn(t, config, commit, ""); refuses(got) != want || !want && got != "" {
			t.Errorf("with %q: %q", config, got)
		}
	}
	if got := bashIn(t, "", ofCommand("git commit -m '"+credit+"'; gradle a; "+pollLoop+"; cat"), ""); !refuses(got) {
		t.Errorf("the rule is not the first: %q", got)
	}
	calls := fakeGit(t, "exit 1")
	if got, _ := Resources("git commit -m '"+credit+"' -F f; echo a > f", false, false, time.Now().Add(time.Minute), nil); got != "" {
		t.Errorf("the rules for the machine refuse a credit: %q", got)
	}
	if _, err := os.Stat(calls); err == nil {
		t.Error("git is asked for the rules that need no folder")
	}
}

func TestAttributionReadsMessageFiles(t *testing.T) {
	machineToml(t, "")
	main, tree := worktree(t)
	outside := t.TempDir()
	for _, folder := range []string{main, tree, outside} {
		write(t, folder+"/f", credit, 0o600)
	}
	for file, want := range map[string]bool{"f": true, main + "/f": true, tree + "/f": true, outside + "/f": false} {
		input := map[string]any{"cwd": tree, "tool_name": "Bash", "tool_input": ofCommand("git commit -F " + file)}
		if got := Check(input); (got != "") != want {
			t.Errorf("-F %s: %q", file, got)
		}
	}
	// the whole worktree is the project, also when only a folder of it is wired
	beside := t.TempDir() + "/tree"
	git(t, main, "worktree", "add", "-q", "-b", "beside", beside)
	write(t, beside+"/part/"+config.Name, "", 0o600)
	write(t, beside+"/f", credit, 0o600)
	above := map[string]any{"cwd": beside + "/part", "tool_name": "Bash", "tool_input": ofCommand("git commit -F ../f")}
	if got := Check(above); got == "" {
		t.Error("a message file above the wired folder is not read")
	}
	// a folder that is no repository is a project too
	t.Setenv("GIT_CEILING_DIRECTORIES", "/")
	root := wired(t, "")
	write(t, root+"/sub/f", credit, 0o600)
	input := map[string]any{"cwd": root + "/sub", "tool_name": "Bash", "tool_input": ofCommand("git commit -F f")}
	if got := Check(input); got == "" {
		t.Error("a message file outside any repository is not read")
	}
}

// An error inside the rule must refuse the call, unlike one inside the polling check.
func TestFailedAttributionCheckRefuses(t *testing.T) {
	machineToml(t, "")
	crash := func(command string) string { return crashOf(func() { bashIn(t, "", ofCommand(command), "") }) }
	if got := crash("git commit -F 'f\x00'"); got != "ValueError: embedded null byte" {
		t.Errorf("a name with a NUL: crash %q", got)
	}
	defer func(git, check time.Duration) { gitLimit, checkLimit = git, check }(gitLimit, checkLimit)
	gitLimit = 200 * time.Millisecond
	calls := fakeGit(t, "exec sleep 60")
	if got := crash("git commit -F f; git commit -F f"); got != "TimeoutExpired: git took too long" {
		t.Errorf("a git that hangs: crash %q", got)
	}
	if _, err := os.Stat(calls); err != nil {
		t.Error("git was not asked")
	}

	// the command is read in time, its many message files are not
	checkLimit = time.Second
	root := wired(t, "")
	write(t, root+"/f", strings.Repeat("co-authored-by: x\n", 200_000), 0o600)
	fakeGit(t, "echo '"+root+"/.git'; echo '"+root+"'")
	input := map[string]any{"cwd": root, "tool_name": "Bash", "tool_input": ofCommand("git commit" + strings.Repeat(" -Ff", 2000))}
	if got := Check(input); got != tooSlow {
		t.Errorf("too many files: %q", got)
	}
}

func TestAttributionStartsGitOnce(t *testing.T) {
	machineToml(t, "")
	calls := fakeGit(t, "exit 1")
	if got := bashIn(t, "", ofCommand("git commit -F f; git tag -F f v; gh pr create -F f"), ""); got != "" {
		t.Errorf("refused: %q", got)
	}
	if text, _ := os.ReadFile(calls); string(text) != "call\ncall\n" { // and one for what is staged
		t.Errorf("git calls: %q", text)
	}
}
