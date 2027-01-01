// Package polling judges hand-written CI waits: `gh ... --watch`, a loop that sleeps between CI reads,
// and a foreground sleep. Each poll is a turn or a screen of output in the agent's context, while
// `nonslop ci <pr>` waits in one background command. It is the Go port of plugin/scripts/polling.py and
// gives its answers; tests/test_go_polling_parity.py compares the two and lists the differences.
package polling

import (
	"fmt"
	"math"
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

const inBackground = "with run_in_background: true"

// call is a simple command with what the rule asks of it.
type call struct {
	*shell.Simple
	words []string // those of a gh call that are no options, nil for another program and for --help
	read  *ciRead  // nil when it reads no CI state
	wait  float64  // see sleeps
}

// Reason returns why command is refused as CI polling, "" when it is not. It returns an error when the
// command cannot be read before deadline. The caller lets the command through then, unlike for the
// guard's other checks: this rule saves tokens and protects nothing.
func Reason(command string, background bool, deadline time.Time) (string, error) {
	found, err := shell.Commands(command, deadline)
	if err != nil {
		return "", err
	}
	texts := append([]string{command}, found.Scripts...)
	var calls, repeated []call
	for _, text := range texts {
		own, again, err := commands(text, deadline)
		if err != nil {
			return "", err
		}
		calls, repeated = append(calls, own...), append(repeated, again...)
	}
	exported := exportedRepo(calls)
	for _, c := range calls {
		if why := watchReason(c, background, exported); why != "" {
			return why, nil
		}
	}
	if reads := readsOf(repeated); len(reads) > 0 {
		return pollReason(reads, exported), nil
	}
	sources, err := loops(texts, deadline)
	if err != nil {
		return "", err
	}
	var visits []call // the commands of loops over items with a long sleep, which the foreground rule must not count
	for _, loop := range sources {
		inside, _, err := commands(loop, deadline)
		if err != nil {
			return "", err
		}
		reads, longest := readsOf(inside), -1.0
		for _, c := range inside {
			longest = max(longest, c.wait)
		}
		if len(reads) == 0 || longest < 0 {
			continue
		}
		if once, err := visitsItems(loop, reads, deadline); err != nil {
			return "", err
		} else if !once {
			return pollReason(reads, exported), nil
		}
		if longest > limit {
			visits = append(visits, inside...)
		}
	}
	if background {
		return "", nil
	}
	if calls, err = outside(calls, visits, deadline); err != nil {
		return "", err
	}
	return sleepReason(calls, exported), nil
}

// commands returns the commands of text, and those among them that `watch` repeats.
func commands(text string, deadline time.Time) (calls, repeated []call, err error) {
	found, err := shell.Commands(text, deadline)
	if err != nil {
		return nil, nil, err
	}
	simples := found.Simples
	for _, s := range found.Simples {
		if s.Prog() == "watch" {
			more, err := shell.Commands(watched(s.Argv), deadline)
			if err != nil {
				return nil, nil, err
			}
			simples = append(simples, more.Simples...)
		}
	}
	calls, err = asked(simples, deadline)
	if err != nil {
		return nil, nil, err
	}
	return calls, calls[len(found.Simples):], nil
}

func asked(simples []*shell.Simple, deadline time.Time) ([]call, error) {
	calls := make([]call, len(simples))
	for i, s := range simples {
		if time.Now().After(deadline) {
			return nil, shell.ErrOutOfTime
		}
		calls[i] = call{Simple: s, wait: sleeps(s)}
		if s.Prog() == "gh" && !slices.ContainsFunc(s.Argv, func(w shell.Word) bool { return w.Text == "--help" }) {
			calls[i].words = ghWords(s.Argv)
			calls[i].read = readOf(s, calls[i].words)
		}
	}
	return calls, nil
}

func readsOf(calls []call) (reads []call) {
	for _, c := range calls {
		if c.read != nil {
			reads = append(reads, c)
		}
	}
	return reads
}

// exportedRepo returns the repository of the first `export GH_REPO=...`, "" when there is none.
func exportedRepo(calls []call) string {
	for _, c := range calls {
		if c.Prog() != "export" {
			continue
		}
		for _, arg := range c.Argv[1:] {
			if repo, ok := strings.CutPrefix(arg.Text, "GH_REPO="); ok {
				return repo
			}
		}
	}
	return ""
}

// loops returns the source of every `for`, `while` and `until` loop in texts, their substitutions and
// the scripts they hand to a shell.
func loops(texts []string, deadline time.Time) (found []string, err error) {
	todo, seen := slices.Clone(texts), map[string]bool{}
	for len(todo) > 0 {
		text := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		if seen[text] {
			continue
		}
		seen[text] = true
		simples, err := shell.ParseBefore(shell.Word{Text: text}, false, deadline)
		if err != nil {
			return nil, err
		}
		tokens, subs := shell.Lex(text)
		todo = append(todo, subs...)
		for _, s := range simples {
			if body, ok := s.ShellBody(); ok {
				todo = append(todo, body.Text)
			}
		}
		found = append(found, loopsIn(text, tokens)...)
	}
	return found, nil
}

// loopsIn returns the source of each loop of text whose keywords stand at a command start: not inside
// quotes, a comment, a heredoc or a substitution, and not an argument.
func loopsIn(text string, tokens []shell.Token) (found []string) {
	var starts []int
	atStart := true
	for _, tok := range tokens {
		if tok.Op {
			atStart = shell.IsSeparator(tok.Text)
			continue
		}
		if atStart && strings.HasPrefix(text[tok.At:], tok.Text) { // `d\one` is no keyword
			switch tok.Text {
			case "for", "while", "until":
				starts = append(starts, tok.At)
			case "done":
				if last := len(starts) - 1; last >= 0 {
					found = append(found, text[starts[last]:tok.At+len(tok.Text)])
					starts = starts[:last]
				}
			}
		}
		atStart = atStart && slices.Contains(beforeCommand, tok.Text)
	}
	return found
}

// visitsItems reports whether loop is a `for` loop whose every CI read uses its variable: it reads each
// item once.
func visitsItems(loop string, reads []call, deadline time.Time) (bool, error) {
	head := forVar().FindStringSubmatch(loop)
	if head == nil {
		return false, nil
	}
	variable, err := regexp.Compile(`\$\{?[#!]?` + head[1] + `\b`)
	if err != nil { // only for a name of tens of megabytes
		return false, err
	}
	_, subs := shell.Lex(loop)
	// a substitution leaves an empty word, so the variable may be inside it
	filled := slices.ContainsFunc(subs, variable.MatchString)
	uses := func(w shell.Word) bool { return variable.MatchString(w.Text) || filled && w.Text == "" }
	for _, read := range reads {
		if time.Now().After(deadline) {
			return false, shell.ErrOutOfTime
		}
		if !slices.ContainsFunc(read.Argv, uses) &&
			!slices.ContainsFunc(read.Env, func(a shell.Assignment) bool { return variable.MatchString(a.Value.Text) }) {
			return false, nil
		}
	}
	return true, nil
}

// outside returns calls without the sleeps and gh calls among visits. By command, not by source text:
// in `bash -c "... \$p"` the loop is not a substring of the command.
func outside(calls, visits []call, deadline time.Time) (rest []call, err error) {
	spare := map[string]int{}
	for i, c := range slices.Concat(visits, calls) {
		if time.Now().After(deadline) {
			return nil, shell.ErrOutOfTime
		}
		key := ""
		if c.Prog() == "sleep" || c.Prog() == "gh" {
			var argv strings.Builder
			for _, word := range c.Argv {
				argv.WriteString(word.Text + "\x00")
			}
			key = argv.String()
		}
		switch {
		case i < len(visits):
			spare[key]++
		case key != "" && spare[key] > 0:
			spare[key]--
		default:
			rest = append(rest, c)
		}
	}
	return rest, nil
}

// watchReason refuses a `gh` call that itself waits: `pr checks --watch`, or `run watch` in the foreground.
func watchReason(c call, background bool, exported string) string {
	group, sub, target := firstThree(c.words)
	if group == "pr" && sub == "checks" && watching(c.Argv) {
		return pollReason([]call{c}, exported)
	}
	if group != "run" || sub != "watch" || background {
		return ""
	}
	repo := namedRepo(c.Simple, c.words)
	if repo == "" {
		repo = exported
	}
	if !isNumber(target) {
		target = "<run-id>"
	}
	return fmt.Sprintf("Run %s %s, not in the foreground. For a pull request, run `nonslop ci <pr>`%s that way.",
		runWatch(target, repo), inBackground, checkout(repo))
}

func pollReason(reads []call, exported string) string {
	pr, run, repo := "<pr>", "<run-id>", exported
	named := slices.IndexFunc(reads, func(c call) bool { return c.read.kind == "pr" && c.read.number != "" })
	if named >= 0 {
		reads = reads[named : named+1]
		pr = reads[0].read.number
	}
	if at := slices.IndexFunc(reads, func(c call) bool { return c.read.repo != "" }); at >= 0 {
		repo = reads[at].read.repo
	}
	reason := fmt.Sprintf("Do not poll CI by hand: run `nonslop ci %s`%s %s and wait for its notification.",
		pr, checkout(repo), inBackground)
	if named >= 0 {
		return reason
	}
	if at := slices.IndexFunc(reads, func(c call) bool { return c.read.number != "" }); at >= 0 {
		run = reads[at].read.number
	}
	return reason + fmt.Sprintf(" For a run that has no pull request (the default branch), run %s the same way.", runWatch(run, repo))
}

// checkout names the directory to run in: `nonslop ci` reads the repository of its directory, and no
// `GH_REPO=` prefix passes for a subagent.
func checkout(repo string) string {
	if repo == "" {
		return ""
	}
	return " from a checkout of " + repo
}

func runWatch(run, repo string) string {
	if repo != "" {
		repo = " -R " + repo
	}
	return fmt.Sprintf("`gh run watch %s --exit-status%s`", run, repo)
}

// sleepReason refuses a foreground sleep beside a CI read, or on its own.
func sleepReason(calls []call, exported string) string {
	reads := readsOf(calls)
	if len(reads) > 0 && slices.ContainsFunc(calls, func(c call) bool { return c.wait > limit }) {
		return pollReason(reads, exported)
	}
	long := false
	for _, c := range calls {
		// `bash -c 'sleep 30'` is only a sleep too; the `}` of a group is no command
		if _, script := c.ShellBody(); script || len(c.Argv) == 0 || slices.Contains(closers, c.Prog()) {
			continue
		}
		if c.wait < 0 {
			return ""
		}
		long = long || c.wait > limit && !math.IsInf(c.wait, 1)
	}
	if !long {
		return ""
	}
	return fmt.Sprintf("A foreground sleep only holds the turn: run it %s, or to wait for CI run `nonslop ci <pr>` that way.", inBackground)
}
