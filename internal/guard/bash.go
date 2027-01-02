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
	// git is asked for the project at most once, and only for a command that writes, removes or reads a message file
	here := sync.OnceValues(func() (*Project, error) { return FindProject(cwd, root, scratch) })
	steps, err := rulesOf(command, cwd, scratch, found, walk, here, subagent, secretOn(table), deadline, config.Git)
	if err != nil {
		return tooLong()
	}
	rule, hit, err := inTurn(steps...)
	if hit != "" || err != nil {
		return refusal(rule, hit, err)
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

// rulesOf returns the steps that judge what a command does to git and to files. secretOn is whether it may read no secret.
func rulesOf(command, cwd, scratch string, found shell.Found, walk shell.Walk, here func() (*Project, error), subagent, secretOn bool, deadline time.Time, git Git) ([]step, error) {
	w := writes{here, deadline}
	g := &gitCalls{parts: found.Simples, cwd: cwd, subagent: subagent, here: here, deadline: deadline, git: git,
		scratch: strings.Trim(scratch, "/"), final: walk.Places[len(walk.Places)-1].Folder,
		ran: sync.OnceValues(func() ([][]string, error) { return shell.Ran(command, cwd, found.Simples, deadline) })}
	steps := []step{func() (string, string, error) { return w.heredocs(found, walk) }}
	g.judges = []judge{g.of, removalsOf(command, walk, here, deadline, git), linksOf(walk, here, deadline), w.of}
	if secretOn {
		s, err := secretsOf(command, cwd, found, deadline, git)
		if err != nil {
			return nil, err
		}
		steps = []step{s.heredocs, steps[0], s.named}
		g.judges = append(g.judges, s.of)
	}
	return append(steps, func() (string, string, error) { return g.variables(command) },
		func() (string, string, error) { return eachPart(found, walk, deadline, g.judges...) }), nil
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
	w := writes{here, deadline}
	_, hit, err := inTurn(func() (string, string, error) { return w.heredocs(found, walk) },
		func() (string, string, error) { return eachPart(found, walk, deadline, w.of) })
	return hit, err
}

// A step returns the rule that a command breaks, and why, "" for none.
type step func() (rule, reason string, err error)

// inTurn takes the steps one after the other. The first refusal counts.
func inTurn(steps ...step) (rule, reason string, err error) {
	for _, step := range steps {
		if rule, reason, err = step(); reason != "" || err != nil {
			return rule, reason, err
		}
	}
	return "", "", nil
}

// A judge returns how to judge a part of a command in each place where it may run, nil when it has nothing to judge.
type judge func(part *shell.Simple) visit

// A visit returns the rule that a part breaks in place, and why, "" for a part that may run there.
type visit func(place shell.Place) (rule, reason string, err error)

// writes refuses to write a protected file.
type writes struct {
	here     func() (*Project, error)
	deadline time.Time
}

// heredocs judges what code in a heredoc writes.
func (w writes) heredocs(found shell.Found, walk shell.Walk) (rule, reason string, err error) {
	for _, doc := range found.Heredocs {
		if visit := w.to(found.CodeTargets(doc)); visit != nil {
			if rule, reason, err = visit(walk.Places[0]); reason != "" || err != nil {
				return rule, reason, err
			}
		}
	}
	return "", "", nil
}

func (w writes) of(part *shell.Simple) visit { return w.to(part.Targets()) }

func (w writes) to(targets []string) visit {
	if len(targets) == 0 {
		return nil
	}
	return func(place shell.Place) (string, string, error) {
		p, err := w.here()
		if err != nil {
			return "", "", err
		}
		for _, target := range targets {
			if time.Now().After(w.deadline) {
				return "", "", shell.ErrOutOfTime
			}
			if hit := p.PathReason(target, place); hit != "" {
				return "path-guard", hit, nil
			}
		}
		return "", "", nil
	}
}

// eachPart asks the judges about each part in every place where it may run. The first refusal counts.
func eachPart(found shell.Found, walk shell.Walk, deadline time.Time, judges ...judge) (rule, reason string, err error) {
	for i, part := range found.Simples {
		var visits []visit
		for _, judge := range judges {
			if visit := judge(part); visit != nil {
				visits = append(visits, visit)
			}
		}
		if visits == nil {
			continue
		}
		for _, place := range walk.Of(i) {
			if time.Now().After(deadline) {
				return "", "", shell.ErrOutOfTime
			}
			for _, visit := range visits {
				if rule, reason, err = visit(place); reason != "" || err != nil {
					return rule, reason, err
				}
			}
		}
	}
	return "", "", nil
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
