// Package hook is the frame around a PreToolUse check: the JSON Claude Code writes to stdin, the
// deny answer, and what a crash in the check means.
package hook

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"unicode/utf16"
	"unicode/utf8"
)

// Check returns why a tool call is refused, or "" to allow it.
type Check func(input map[string]any) string

// Crash is a panic value that names its kind itself, as in "TypeError: command is not a string".
type Crash string

// CrashText is what a refusal and a log line say about a recovered panic.
func CrashText(crash any) string {
	if named, ok := crash.(Crash); ok {
		return string(named)
	}
	return fmt.Sprintf("panic: %v", crash)
}

// Unread is the key under which Run tells a check why it does not have the whole input.
const Unread = "_unread"

// Run answers one hook call and returns the exit code. Allow is no output. A panic while reading or
// checking denies, because a check that could not look must not answer "allowed", unless
// SLOP_FAIL_OPEN=1.
func Run(check Check, stdin io.Reader, stdout, stderr io.Writer) (code int) {
	defer func() {
		crash := recover()
		if crash == nil {
			return
		}
		surviveClosedPipe()
		text := CrashText(crash)
		fmt.Fprintf(stderr, "nonslop guard internal error: %s\n", text)
		if os.Getenv("SLOP_FAIL_OPEN") != "1" {
			code = deny(stdout, stderr, fmt.Sprintf("internal error, so this call was not checked (%s). "+
				"Do not retry it in another form; a subagent reports BLOCKED to the coordinator; "+
				"the coordinator notes it under its open items and continues with other work.", text))
		}
	}()
	if reason := check(read(stdin)); reason != "" {
		return deny(stdout, stderr, reason)
	}
	return 0
}

// read parses the hook input into a map: Go matches struct keys case-insensitively, so a struct
// would take "Command" for "command". JSON that is not an object is no hook input.
func read(stdin io.Reader) map[string]any {
	raw, err := io.ReadAll(stdin)
	if err != nil {
		panic(err)
	}
	if len(bytes.TrimSpace(raw)) == 0 {
		return map[string]any{}
	}
	if !json.Valid(raw) {
		return map[string]any{Unread: "the hook input is not JSON"}
	}
	var data any
	decoder := json.NewDecoder(bytes.NewReader(raw))
	decoder.UseNumber() // a number too big for a float64 is no error
	if err := decoder.Decode(&data); err != nil {
		panic(err)
	}
	object, ok := data.(map[string]any)
	if !ok {
		return map[string]any{}
	}
	if lossy(raw) {
		object[Unread] = "the hook input has a character that is not Unicode text"
	}
	return object
}

// lossy reports whether encoding/json put U+FFFD in the place of something in raw, which is valid JSON: a
// byte that is not UTF-8, or half a surrogate pair. A name or command is then not the one that will be used.
func lossy(raw []byte) bool {
	if !utf8.Valid(raw) {
		return true
	}
	for {
		start := bytes.IndexByte(raw, '\\')
		if start < 0 {
			return false
		}
		raw = raw[start:]
		first, ok := unit(raw)
		if !ok {
			raw = raw[2:]
			continue
		}
		raw = raw[6:]
		if !utf16.IsSurrogate(first) {
			continue
		}
		if second, ok := unit(raw); !ok || utf16.DecodeRune(first, second) == utf8.RuneError {
			return true
		}
		raw = raw[6:]
	}
}

// unit returns the code unit of the \uXXXX that raw starts with.
func unit(raw []byte) (rune, bool) {
	if len(raw) < 6 || raw[0] != '\\' || raw[1] != 'u' {
		return 0, false
	}
	value, err := strconv.ParseUint(string(raw[2:6]), 16, 16)
	return rune(value), err == nil
}

// deny prints the refusal. An answer that cannot be written exits 2, which also blocks the call.
func deny(stdout, stderr io.Writer, reason string) int {
	surviveClosedPipe()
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

// surviveClosedPipe makes a write to a closed stdout or stderr an error. Without it SIGPIPE ends the
// process there, and Claude Code lets the call through.
func surviveClosedPipe() {
	signal.Notify(make(chan os.Signal, 1), syscall.SIGPIPE)
}
