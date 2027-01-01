package guard

import (
	"errors"
	"runtime"
	"strings"
	"testing"
	"time"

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

func TestOtherReaderErrorIsACrash(t *testing.T) {
	if got := crashOf(func() { tooLong(errors.New("broken")) }); !strings.Contains(got, "broken") {
		t.Errorf("got %q", got)
	}
}
