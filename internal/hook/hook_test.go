package hook

import (
	"bytes"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"
	"testing/iotest"
)

// answer runs one call and returns the exit code, stdout and stderr.
func answer(check Check, input string) (int, string, string) {
	var stdout, stderr bytes.Buffer
	code := Run(check, strings.NewReader(input), &stdout, &stderr)
	return code, stdout.String(), stderr.String()
}

// wantDeny fails unless stdout is exactly the deny shape Claude Code reads, with this reason.
func wantDeny(t *testing.T, stdout, reason string) {
	t.Helper()
	var got map[string]any
	if err := json.Unmarshal([]byte(stdout), &got); err != nil {
		t.Fatalf("stdout %q: %v", stdout, err)
	}
	want := map[string]any{"hookSpecificOutput": map[string]any{
		"hookEventName":            "PreToolUse",
		"permissionDecision":       "deny",
		"permissionDecisionReason": reason,
	}}
	if !reflect.DeepEqual(got, want) {
		t.Errorf("stdout = %v, want %v", got, want)
	}
}

const crashReason = "nonslop: internal error, so this call was not checked (panic: boom). Do not retry it in " +
	"another form; a subagent reports BLOCKED to the coordinator; the coordinator notes it under its open " +
	"items and continues with other work."

func boom(map[string]any) string { panic("boom") }

func TestRefusal(t *testing.T) {
	code, stdout, _ := answer(func(map[string]any) string { return "no <pushes> & such" }, "{}")
	if code != 0 {
		t.Errorf("exit %d, want 0", code)
	}
	wantDeny(t, stdout, "nonslop: no <pushes> & such")
}

func TestPanicDenies(t *testing.T) {
	t.Setenv("SLOP_FAIL_OPEN", "")
	code, stdout, stderr := answer(boom, "{}")
	if code != 0 {
		t.Errorf("exit %d, want 0", code)
	}
	wantDeny(t, stdout, crashReason)
	if want := "nonslop guard internal error: panic: boom\n"; stderr != want {
		t.Errorf("stderr = %q, want %q", stderr, want)
	}
}

func TestPanicFailsOpenWhenAsked(t *testing.T) {
	t.Setenv("SLOP_FAIL_OPEN", "1")
	code, stdout, stderr := answer(boom, "{}")
	if code != 0 || stdout != "" {
		t.Errorf("exit %d, stdout %q, want an empty allow", code, stdout)
	}
	if !strings.Contains(stderr, "internal error: panic: boom") {
		t.Errorf("stderr = %q", stderr)
	}
}

func TestUnreadableInputDenies(t *testing.T) {
	t.Setenv("SLOP_FAIL_OPEN", "")
	var stdout, stderr bytes.Buffer
	Run(func(map[string]any) string { return "" }, iotest.ErrReader(errors.New("boom")), &stdout, &stderr)
	wantDeny(t, stdout.String(), crashReason)
}

type closed struct{}

func (closed) Write([]byte) (int, error) { return 0, errors.New("closed") }

func TestUnwritableRefusalStillBlocks(t *testing.T) {
	var stderr bytes.Buffer
	code := Run(func(map[string]any) string { return "no" }, strings.NewReader("{}"), closed{}, &stderr)
	if code != 2 {
		t.Errorf("exit %d, want 2", code)
	}
}

func TestInput(t *testing.T) {
	lossy := "the hook input has a character that is not Unicode text"
	for input, want := range map[string]map[string]any{
		"":                            {},
		" \n":                         {},
		"[1]":                         {},
		`"x"`:                         {},
		`{"Tool_name":"Read"}`:        {"Tool_name": "Read"},
		`{"a":1e999}`:                 {"a": json.Number("1e999")},
		"{not json":                   {Unread: "the hook input is not JSON"},
		`{"a":1} x`:                   {Unread: "the hook input is not JSON"},
		`{"a":"\ud83d\ude00\\ud800"}`: {"a": "\U0001F600\\ud800"},
		`{"a":"\ufffd"}`:              {"a": "\ufffd"},
		`{"a":"\ud800"}`:              {"a": "\ufffd", Unread: lossy},
		`{"a":"\ud800\n"}`:            {"a": "\ufffd\n", Unread: lossy},
		`{"a":"\ud800\u0041"}`:        {"a": "\ufffdA", Unread: lossy},
		`{"a":"\udc00\ud800"}`:        {"a": "\ufffd\ufffd", Unread: lossy},
		"{\"a\":\"\xff\"}":            {"a": "\ufffd", Unread: lossy},
	} {
		if got := read(strings.NewReader(input)); !reflect.DeepEqual(got, want) {
			t.Errorf("read(%q) = %v, want %v", input, got, want)
		}
	}
}
