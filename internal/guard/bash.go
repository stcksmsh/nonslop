package guard

import (
	"cmp"
	"log"
	"runtime"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/stcksmsh/nonslop/internal/attribution"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/polling"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	pollLimit  = 3 * time.Second // for the polling check, which may be skipped
	maxTracked = 16_384          // characters of the longest command that it reads
)

var (
	// checkLimit is how long the rules may take to read a command: with gitLimit it must fit in the hook's 120 s.
	checkLimit = 60 * time.Second
	pollReason = polling.Reason // a test replaces it
)

// Bash judges a command outside any folder, for cmd/heavydump: a message file that it names is not read.
func Bash(command string, background, subagent bool, table config.Table) (rule, reason string) {
	return bash(command, "", "", background, subagent, table)
}

// bash asks the rules for a shell command, in the order of the Python guard. The first refusal counts.
func bash(command, cwd, root string, background, subagent bool, table config.Table) (rule, reason string) {
	deadline := time.Now().Add(checkLimit)
	// a command that cannot be read is refused, whatever rules are on
	if _, err := shell.Commands(command, deadline); err != nil {
		return tooLong()
	}
	if ruleOn(table, "no_attribution") {
		folders := sync.OnceValues(func() ([]string, error) { return projectFolders(cwd, root) })
		hit, err := attribution.Reason(command, cwd, folders, deadline)
		if err == shell.ErrOutOfTime {
			return tooLong()
		}
		if err != nil {
			fail(err)
		}
		if hit != "" {
			return "attribution", hit
		}
	}
	if runtime.GOOS == "linux" && machine.Enforced() {
		builds, err := machine.Builds(command, deadline)
		if err != nil {
			return tooLong()
		}
		if len(builds) > 0 {
			return "heavy-build", heavyMessage(builds, subagent)
		}
	}
	if hit := pollingHit(command, background, deadline, table); hit != "" {
		return "ci-polling", hit
	}
	if !background && shell.CatWaits(command) {
		return "stdin-wait", "this `cat` waits for input that never comes: it has no file, pipe, heredoc or `<`, so the call " +
			"would hang until it times out. Drop it, or give it a heredoc (`cat > file <<'EOF'`)."
	}
	return "", ""
}

// projectFolders returns the worktree and the main checkout, whose message files may be read.
func projectFolders(cwd, root string) ([]string, error) {
	if root == "" {
		return nil, nil
	}
	top, main, err := config.Roots(cwd)
	return []string{cmp.Or(top, root), main}, err
}

// ruleOn is false when the project sets this key of [rules] to false, and for no other value.
func ruleOn(table config.Table, key string) bool {
	settings, _ := table["rules"].(config.Table)
	return settings[key] != false
}

// tooLong refuses a command that the shell reader gave up on.
func tooLong() (rule, reason string) {
	return "guard-timeout", "this command took too long to check, or nests too deeply, so it was not checked. Split it into " +
		"smaller calls."
}

func heavyMessage(builds []string, subagent bool) string {
	how := "Put `nonslop heavy -- ` directly before the build program, inside any timeout/sudo/env/nice wrapper, and keep " +
		"its arguments exactly as written (e.g. `timeout 600 nonslop heavy -- ./gradlew test`)."
	if subagent { // it may run nonslop only as the first word of a command, so it wraps the whole command
		how = "Put `nonslop heavy -- ` at the very start of the command, before any timeout/sudo/env/nice wrapper, and keep " +
			"the rest exactly as written (e.g. `nonslop heavy -- timeout 600 ./gradlew test`); write a leading `FOO=1` as " +
			"`env FOO=1` and drop a leading `exec`; values the guard refuses in a nonslop call ($VAR, $(..), globs) must be " +
			"written out literally."
	}
	return "heavy build without the machine memory pool: `" + strings.Join(builds, "`, `") + "`. " + how
}

// pollingHit returns why command is refused as a hand-written CI wait, unless the project opts out. A check that fails
// lets the call through, unlike every other one: it only saves tokens and protects nothing.
func pollingHit(command string, background bool, deadline time.Time, table config.Table) (hit string) {
	if !ruleOn(table, "ci_polling") || utf8.RuneCountInString(command) > maxTracked {
		return ""
	}
	defer func() {
		if problem := recover(); problem != nil {
			log.Print("nonslop: polling check skipped: ", problem)
			hit = ""
		}
	}()
	if limit := time.Now().Add(pollLimit); limit.Before(deadline) {
		deadline = limit
	}
	hit, err := pollReason(command, background, deadline)
	if err != nil {
		panic(err)
	}
	return hit
}
