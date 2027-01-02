package guard

import (
	"log"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/stcksmsh/nonslop/internal/attribution"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/polling"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const pollLimit = 3 * time.Second // for the polling check, which may be skipped

var (
	// checkLimit is how long the rules may take to read a command: with gitLimit it must fit in the hook's 120 s.
	checkLimit = 60 * time.Second
	pollReason = polling.Reason // a test replaces it
	follow     = shell.Follow   // and this
)

// bash asks the rules for a shell command, in the order of the Python guard. The first refusal counts.
func bash(command, cwd, root, scratch string, background, subagent bool, table config.Table) (rule, reason string) {
	deadline := time.Now().Add(checkLimit)
	// a command that cannot be read is refused, whatever rules are on
	found, err := shell.Commands(command, deadline)
	if err != nil {
		return tooLong()
	}
	walk, err := follow(command, cwd, found.Simples, deadline)
	if err != nil {
		return tooLong()
	}
	// git is asked for the project at most once, and only for a command that writes or reads a message file
	here := sync.OnceValues(func() (*Project, error) { return FindProject(cwd, root, scratch) })
	hit, err := WriteReason(found, walk, here, deadline)
	if hit != "" || err != nil {
		return refusal("path-guard", hit, err)
	}
	if ruleOn(table, "no_attribution") {
		folders := func() ([]string, error) {
			p, err := here()
			if err != nil {
				return nil, err
			}
			return []string{p.worktree, p.checkout}, nil
		}
		hit, err := attribution.Reason(command, walk.Folders(), folders, deadline)
		if hit != "" || err != nil {
			return refusal("attribution", hit, err)
		}
	}
	return Resources(command, background, subagent, deadline, table)
}

// refusal returns what a rule refuses. An error refuses too: by a crash, if it is not that the time is over.
func refusal(rule, hit string, err error) (string, string) {
	if err == shell.ErrOutOfTime {
		return tooLong()
	}
	if err != nil {
		fail(err)
	}
	return rule, hit
}

// WriteReason returns why a file that the command writes is protected, "" when none is. A part is judged in every place
// where it may run. here returns the project; only a command that writes needs it. It is exported for cmd/walkdump.
func WriteReason(found shell.Found, walk shell.Walk, here func() (*Project, error), deadline time.Time) (string, error) {
	judge := func(targets []string, places []shell.Place) (string, error) {
		if len(targets) == 0 {
			return "", nil
		}
		p, err := here()
		if err != nil {
			return "", err
		}
		for _, place := range places {
			for _, target := range targets {
				if time.Now().After(deadline) {
					return "", shell.ErrOutOfTime
				}
				if hit := p.PathReason(target, place); hit != "" {
					return hit, nil
				}
			}
		}
		return "", nil
	}
	for _, doc := range found.Heredocs {
		if hit, err := judge(found.CodeTargets(doc), walk.Places[:1]); hit != "" || err != nil {
			return hit, err
		}
	}
	for i, part := range found.Simples {
		if hit, err := judge(part.Targets(), walk.Of(i)); hit != "" || err != nil {
			return hit, err
		}
	}
	return "", nil
}

// Resources asks the rules that protect the machine and the time of the session, which need no folder. It is exported for
// cmd/heavydump.
func Resources(command string, background, subagent bool, deadline time.Time, table config.Table) (rule, reason string) {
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
	if !ruleOn(table, "ci_polling") || shell.TooLong(command) {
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
