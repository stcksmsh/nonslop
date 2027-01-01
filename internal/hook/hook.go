// Package hook is the frame around a PreToolUse check: the JSON Claude Code writes to stdin, the
// deny answer, and what a crash in the check means.
package hook

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
)

// Check returns why a tool call is refused, or "" to allow it.
type Check func(input map[string]any) string

// Run answers one hook call and returns the exit code. Allow is no output. A panic while reading or
// checking denies, because a check that could not look must not answer "allowed", unless
// SLOP_FAIL_OPEN=1.
func Run(check Check, stdin io.Reader, stdout, stderr io.Writer) (code int) {
	defer func() {
		crash := recover()
		if crash == nil {
			return
		}
		fmt.Fprintf(stderr, "nonslop guard internal error: panic: %v\n", crash)
		if os.Getenv("SLOP_FAIL_OPEN") != "1" {
			code = deny(stdout, stderr, fmt.Sprintf("internal error, so this call was not checked (panic: %v). "+
				"Do not retry it in another form; a subagent reports BLOCKED to the coordinator; "+
				"the coordinator notes it under its open items and continues with other work.", crash))
		}
	}()
	if reason := check(read(stdin)); reason != "" {
		return deny(stdout, stderr, reason)
	}
	return 0
}

// read parses the hook input into a map: Go matches struct keys case-insensitively, so a struct
// would take "Command" for "command". Text that is not JSON is kept under "_unparsed"; JSON that is
// not an object is no hook input.
func read(stdin io.Reader) map[string]any {
	raw, err := io.ReadAll(stdin)
	if err != nil {
		panic(err)
	}
	if strings.TrimSpace(string(raw)) == "" {
		return map[string]any{}
	}
	var data any
	if err := json.Unmarshal(raw, &data); err != nil {
		return map[string]any{"_unparsed": string(raw)}
	}
	if object, ok := data.(map[string]any); ok {
		return object
	}
	return map[string]any{}
}

// deny prints the refusal. An answer that cannot be written exits 2, which also blocks the call.
func deny(stdout, stderr io.Writer, reason string) int {
	err := json.NewEncoder(stdout).Encode(map[string]any{"hookSpecificOutput": map[string]string{
		"hookEventName":            "PreToolUse",
		"permissionDecision":       "deny",
		"permissionDecisionReason": "nonslop: " + reason,
	}})
	if err != nil {
		fmt.Fprintf(stderr, "nonslop: %s (the refusal could not be written: %v)\n", reason, err)
		return 2
	}
	return 0
}
