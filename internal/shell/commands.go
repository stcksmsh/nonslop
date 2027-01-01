package shell

import (
	"cmp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Found is what a shell runs for a command.
type Found struct {
	Simples  []*Simple // each from behind the shell keywords and runners in front of it
	Heredocs []Heredoc
	Scripts  []string // the scripts run from the heredocs, already read into Simples
}

// Heredoc is the text of a `<<`. In one with a quoted delimiter the shell expands nothing.
type Heredoc struct {
	Body   string
	Quoted bool
}

// Commands is the one reader for everything a command runs: every simple command, the heredocs, and the
// scripts run from those: the substitutions of an unquoted body, and all of a body fed to a shell,
// `source` or `eval`. It returns ErrOutOfTime past deadline, or for a script nested deeper than
// maxDepth, rather than leave some of it unread.
func Commands(command string, deadline time.Time) (Found, error) {
	return commands(command, deadline, 0)
}

func commands(command string, deadline time.Time, depth int) (Found, error) {
	simples, err := parse(Word{Text: command}, 0, true, deadline)
	if err != nil {
		return Found{}, err
	}
	reader := runnerReader{deadline: deadline, seen: map[string]int{}}
	if err := reader.read(simples, 0); err != nil {
		return Found{}, err
	}
	found := Found{Simples: reader.out}
	if found.Heredocs, err = Heredocs(command, deadline); err != nil {
		return Found{}, err
	}
	for _, doc := range found.Heredocs {
		if !doc.Quoted {
			subs, err := substitutions(doc.Body, deadline)
			if err != nil {
				return Found{}, err
			}
			found.Scripts = append(found.Scripts, subs...)
		}
	}
	fed, err := scriptsFed(found.Heredocs, found.Simples, deadline)
	if err != nil {
		return Found{}, err
	}
	found.Scripts = append(found.Scripts, fed...)
	if len(found.Scripts) > 0 && depth >= maxDepth {
		return Found{}, ErrOutOfTime
	}
	for _, script := range found.Scripts { // those of this command only: range keeps the slice it began with
		more, err := commands(script, deadline, depth+1)
		if err != nil {
			return Found{}, err
		}
		found.Simples = append(found.Simples, more.Simples...)
		found.Heredocs = append(found.Heredocs, more.Heredocs...)
		found.Scripts = append(found.Scripts, more.Scripts...)
	}
	return found, nil
}

func expired(deadline time.Time) bool { return time.Now().After(deadline) }

// Heredocs returns each heredoc in command. A body whose delimiter cannot be told, or that the command
// parser would end elsewhere, runs to the end: reading too much only adds checks.
func Heredocs(command string, deadline time.Time) ([]Heredoc, error) {
	var out []Heredoc
	for next := 0; next <= len(command); {
		start, end := next, indexFrom(command, '\n', next)
		line := command[start:end]
		next = end + 1
		for op, ok := heredocOperator(line, 0); ok; op, ok = heredocOperator(line, op.end) {
			if opens, err := opensHeredoc(command[:start+op.at], deadline); err != nil {
				return nil, err
			} else if !opens {
				continue
			}
			delimiter, told := toldDelimiter(op.word)
			from := min(next, len(command))
			to := from
			for next <= len(command) {
				end := indexFrom(command, '\n', next)
				text := command[next:end]
				next = end + 1
				if op.stripTabs {
					text = strings.TrimLeft(text, "\t")
				}
				if told && text == delimiter {
					break
				}
				to = end
			}
			out = append(out, Heredoc{command[from:to], told && op.word != delimiter})
		}
	}
	return out, nil
}

// opensHeredoc reports whether the shell reads a `<<` right after prefix as an operator: by the same
// quoting, comment and heredoc-body rules as the command parser, also inside a substitution. Past
// maxNesting open substitutions the command is not read.
func opensHeredoc(prefix string, deadline time.Time) (bool, error) {
	const mark = "NONSLOP\x00MARK" // a word no command holds, to see where the lexer stands after prefix
	for range maxNesting {
		if expired(deadline) {
			break
		}
		tokens, subs, _ := lex(Word{Text: prefix + " " + mark})
		if len(tokens) > 0 && tokens[len(tokens)-1].Text == mark {
			return true, nil
		}
		if len(subs) == 0 {
			return false, nil
		}
		inner, open := strings.CutSuffix(subs[len(subs)-1], " "+mark)
		if !open {
			return false, nil
		}
		prefix = inner
	}
	return false, ErrOutOfTime
}

// substitutions returns the `$(...)` and backtick commands the shell runs in an unquoted heredoc body.
// Quotes around them are text, so each one is read from where it starts; a backtick may open or close one.
func substitutions(body string, deadline time.Time) ([]string, error) {
	var found, ticked []string
	tick := -1
	for i := range len(body) {
		if strings.HasPrefix(body[i:], "$(") {
			if expired(deadline) {
				return nil, ErrOutOfTime
			}
			found = append(found, body[i+2:matchingParen(body, i+2)])
		} else if body[i] == '`' {
			if tick >= 0 {
				ticked = append(ticked, body[tick+1:i])
			}
			tick = i
		}
	}
	return append(found, ticked...), nil
}

// optionEnds returns where the wrapped command may start in a runner's arguments, in order. An option
// not known to take no value may take one, so both readings are kept. Past runnerUnknown such options
// the call is not read at all: the readings multiply through nested runners.
func optionEnds(args []Word, takesValue []string) ([]int, error) {
	var found []int
	add := func(at int) {
		if at < len(args) && (len(found) == 0 || found[len(found)-1] != at) {
			found = append(found, at)
		}
	}
	unknown := 0
	here, next := true, false // whether an option may stand at i, and at i+1
	for i := 0; i < len(args) && (here || next); i++ {
		arg, after := args[i].Text, false
		switch {
		case !here:
		case arg == "--":
			add(i + 1)
		case !strings.HasPrefix(arg, "-") || arg == "-":
			add(i)
		case slices.Contains(takesValue, arg):
			after = true
		case slices.Contains(runnerFlags, arg) || strings.HasPrefix(arg, "--") && strings.Contains(arg, "="):
			next = true
		default:
			if unknown++; unknown > runnerUnknown {
				return nil, ErrOutOfTime
			}
			next, after = true, true
		}
		here, next = next, after
	}
	return found, nil
}

// runnerReads calls read with each command that a package-manager runner (`uv run`, `npx`, `pnpm exec`,
// ...) may run, as the argv it would have if run directly. One at a time, since a long command may have
// more of them than fit in memory.
func (s *Simple) runnerReads(deadline time.Time, read func(argv []Word) error) error {
	script := func(text Word) error { return read([]Word{{Text: "sh"}, {Text: "-c"}, text}) }
	for _, runner := range runners {
		if s.Prog() != runner.name {
			continue
		}
		for j, word := range s.Argv {
			// The runner's own options before sub are not known, so sub may be any word equal to it.
			if j == 0 && runner.sub != "" || j > 0 && (runner.sub == "" || word.Text != runner.sub) {
				continue
			}
			if expired(deadline) {
				return ErrOutOfTime
			}
			args := s.Argv[j+1:]
			ends, err := optionEnds(args, runner.takesValue)
			if err != nil {
				return err
			}
			for _, at := range ends {
				if err := read(args[at:]); err != nil {
					return err
				}
			}
			for k, arg := range args {
				if slices.Contains(runnerShell, arg.Text) {
					if err := script(joined(args, k+1)); err != nil {
						return err
					}
				}
			}
			for _, arg := range args {
				if text, ok := strings.CutPrefix(arg.Text, "--call="); ok {
					if err := script(Word{text, arg.Expanded}); err != nil {
						return err
					}
				}
			}
		}
	}
	return nil
}

// runnerReader collects simple commands plus, for each runner among them, the commands it runs (also
// inside `sh -c` bodies), which carry the runner's environment and redirections.
type runnerReader struct {
	deadline time.Time
	// seen has the depth at which a command was read. It is not read again there or deeper: the
	// readings of nested runners overlap, and reading each anew grows exponentially.
	seen map[string]int
	out  []*Simple
}

// read adds simples, found inside depth runners. A command not read yet past maxDepth runners ends it.
func (r *runnerReader) read(simples []*Simple, depth int) error {
	for _, simple := range simples {
		r.out = append(r.out, simple)
		err := simple.runnerReads(r.deadline, func(argv []Word) error {
			if expired(r.deadline) {
				return ErrOutOfTime
			}
			key := simple.readKey(argv)
			if at, ok := r.seen[key]; ok && at <= depth {
				return nil
			}
			if depth >= maxDepth {
				return ErrOutOfTime
			}
			r.seen[key] = depth
			run := &Simple{Argv: argv, Writes: simple.Writes, Reads: simple.Reads}
			for _, a := range simple.Env {
				run.setEnv(a.Name, a.Value)
			}
			run.unwrap(true)
			inner := []*Simple{run}
			if body, ok := run.ShellBody(); ok {
				parsed, err := parse(body, 1, true, r.deadline)
				if err != nil {
					return err
				}
				inner = append(inner, parsed...)
			}
			return r.read(inner, depth+1)
		})
		if err != nil {
			return err
		}
	}
	return nil
}

// readKey tells apart what runnerReader has read: argv with its marks, and the redirections and the
// environment that come from the runner s.
func (s *Simple) readKey(argv []Word) string {
	var key []byte
	add := func(text string) {
		key = strconv.AppendInt(key, int64(len(text)), 10)
		key = append(key, ':')
		key = append(key, text...)
	}
	for _, word := range argv {
		key = strconv.AppendBool(key, word.Expanded)
		add(word.Text)
	}
	for _, words := range [][]Word{s.Writes, s.Reads} {
		key = append(key, '|')
		for _, word := range words {
			add(word.Text)
		}
	}
	key = append(key, '|')
	env := slices.Clone(s.Env)
	slices.SortFunc(env, func(a, b Assignment) int { return cmp.Compare(a.Name, b.Name) })
	for _, a := range env {
		add(a.Name)
		add(a.Value.Text)
	}
	return string(key)
}

// runsStdin reports whether the shell runs what this command reads on stdin as a script: a shell,
// `eval` (of a substitution that may print it), or `source`/`.` of stdin.
func (s *Simple) runsStdin() bool {
	switch s.Prog() {
	case "source", ".":
		return len(s.Argv) < 2 || slices.Contains(stdinNames, s.Argv[1].Text)
	case "eval":
		return true
	}
	return s.ShellArgv() != nil
}

// waitsForScript reports whether a shell call (see runsStdin) may run text that its words do not name:
// from a pipe, a substitution, a variable, a glob or xargs. Not `bash t.sh`, nor `bash <<E`, whose text
// is its own.
func (s *Simple) waitsForScript() bool {
	words := s.Argv
	if argv := s.ShellArgv(); argv != nil {
		words = argv
	}
	words = words[1:]
	_, hasBody := s.ShellBody()
	open := func(w Word) bool { return w.Expanded || strings.ContainsAny(w.Text, "$`*?[{") }
	if slices.ContainsFunc(words, open) || slices.ContainsFunc(s.Reads, open) {
		return !hasBody || slices.ContainsFunc(words, func(w Word) bool { return w.Expanded || strings.ContainsAny(w.Text, "$`") })
	}
	if s.behindXargs() {
		return true
	}
	readsStdin := slices.ContainsFunc(words, func(w Word) bool { return w.Text == "-s" || w.Text == "-" })
	named := hasBody || !readsStdin && slices.ContainsFunc(words, func(w Word) bool {
		return !strings.HasPrefix(w.Text, "-") && !strings.HasPrefix(w.Text, "+") && !inDevOrProc(w.Text)
	})
	return !named && len(s.Reads) == 0 && len(s.Heredocs) == 0
}

func (s *Simple) behindXargs() bool {
	return slices.ContainsFunc(s.Prefix, func(w Word) bool { return baseName(w.Text) == "xargs" })
}

func inDevOrProc(path string) bool {
	return strings.HasPrefix(path, "/dev/") || strings.HasPrefix(path, "/proc/")
}

// UsedAgain reports whether a file that writer writes may be used by another command of simples: its
// name stands in one of their words, sources or heredocs, or a glob, a variable, a substitution, xargs
// or its directory may give it. Only a plain literal target can be told.
func UsedAgain(target Word, writer *Simple, simples []*Simple, deadline time.Time) (bool, error) {
	if target.Expanded || strings.ContainsAny(target.Text, "$`*?[{") || inDevOrProc(target.Text) {
		return target.Text != "/dev/null", nil
	}
	path := normPath(target.Text)
	name := baseName(path)
	holds := func(w Word) bool { return strings.Contains(w.Text, name) }
	for _, other := range simples {
		if expired(deadline) {
			return false, ErrOutOfTime
		}
		if other == writer {
			continue
		}
		if slices.ContainsFunc(other.Argv, holds) || slices.ContainsFunc(other.Reads, holds) ||
			slices.ContainsFunc(other.Env, func(a Assignment) bool { return holds(a.Value) }) ||
			slices.ContainsFunc(other.Heredocs, func(text string) bool { return strings.Contains(text, name) }) ||
			other.behindXargs() {
			return true, nil
		}
		switch other.Prog() {
		case "cd", "pushd", "mkdir", "echo", "printf":
			continue
		}
		for _, words := range [][]Word{other.Argv, other.Reads} {
			for _, word := range words {
				if may, err := mayName(word, path, name, deadline); may || err != nil {
					return may, err
				}
			}
		}
	}
	return false, nil
}

// mayName reports whether word may stand for the file name at path: a word the shell expands, a
// directory above it, or a glob its name matches.
func mayName(word Word, path, name string, deadline time.Time) (bool, error) {
	if word.Expanded || strings.ContainsAny(word.Text, "$`{") || slices.Contains([]string{".", "./", "..", "/"}, word.Text) {
		return true, nil
	}
	if below, ok := strings.CutPrefix(path, normPath(cmp.Or(word.Text, "-"))); ok && strings.HasPrefix(below, "/") {
		return true, nil
	}
	if !strings.ContainsAny(word.Text, "*?[") {
		return false, nil
	}
	for _, part := range strings.FieldsFunc(word.Text, func(r rune) bool { return isSpace(r) || strings.ContainsRune(`/=:,'"`, r) }) {
		if strings.ContainsAny(part, "*?[") {
			if matches, err := globMatches(name, part, deadline); matches || err != nil {
				return matches, err
			}
		}
	}
	return false, nil
}

// scriptsFed returns the heredoc bodies of docs that a shell among simples runs, or may run. A body is
// only text when no shell waits for a script from elsewhere, the command it is given to is known and
// names no shell, and no file that command names is used again.
func scriptsFed(docs []Heredoc, simples []*Simple, deadline time.Time) ([]string, error) {
	shell, waits := false, false
	for _, simple := range simples {
		if simple.runsStdin() {
			shell = true
			waits = waits || simple.waitsForScript()
		}
	}
	if !shell {
		return nil, nil
	}
	isText := map[string]bool{} // for each body, whether every command given it takes it as text
	for _, simple := range simples {
		if waits || len(simple.Heredocs) == 0 {
			continue
		}
		takes, err := simple.takesText(simples, deadline)
		if err != nil {
			return nil, err
		}
		for _, body := range simple.Heredocs {
			before, given := isText[body]
			isText[body] = takes && (before || !given)
		}
	}
	var fed []string
	for _, doc := range docs {
		if !isText[doc.Body] {
			fed = append(fed, doc.Body)
		}
	}
	return fed, nil
}

// takesText reports whether a heredoc given to s is never run.
func (s *Simple) takesText(simples []*Simple, deadline time.Time) (bool, error) {
	if expired(deadline) {
		return false, ErrOutOfTime
	}
	namesShell := func(w Word) bool { return IsShell(baseName(w.Text)) }
	if s.Prog() == "" || s.runsStdin() || slices.ContainsFunc(s.Argv, namesShell) || slices.ContainsFunc(s.Prefix, namesShell) {
		return false, nil
	}
	for i, words := range [][]Word{s.Writes, s.Argv[1:]} {
		for _, target := range words {
			if i == 1 && strings.HasPrefix(target.Text, "-") {
				continue
			}
			if again, err := UsedAgain(target, s, simples, deadline); again || err != nil {
				return false, err
			}
		}
	}
	return true, nil
}
