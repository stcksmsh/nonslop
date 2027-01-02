// Package shell reads a shell command line the way a guard needs to: which programs run, with which
// arguments. It is the Go port of plugin/tools/slopstop/shellcmd.py and answers as that file does,
// its quirks included; tests/test_go_shell_parity.py compares the two.
//
// Text is UTF-8 in which a lone surrogate, which Python's JSON decoder lets through, is encoded like
// any other code point (Python's "surrogatepass").
package shell

import (
	"errors"
	"slices"
	"strings"
	"time"
)

// ErrOutOfTime means that the command was not fully read, because the deadline
// passed or because it nests too deeply.
var ErrOutOfTime = errors.New("the command was not fully read: out of time, or nested too deeply")

// Word is one word of a command. Expanded marks a word that held a substitution, whose output is not
// in Text: `$(pwd)/x` reads `/x`.
type Word struct {
	Text     string
	Expanded bool
}

// Texts returns the text of each word.
func Texts(words []Word) []string {
	texts := make([]string, len(words))
	for i, word := range words {
		texts[i] = word.Text
	}
	return texts
}

// Assignment is the `A=1` in front of a command.
type Assignment struct {
	Name  string
	Value Word
}

// Simple is one simple command: `A=1 prog arg ... > out`.
type Simple struct {
	Argv     []Word
	Env      []Assignment // each name once, in the order the names first came
	Writes   []Word       // targets of output redirections
	Reads    []Word       // targets of input redirections
	Heredocs []string     // bodies of `<<` fed to its stdin
	Prefix   []Word       // the keywords and wrappers taken off Argv

	envAt map[string]int // where each name stands in Env: a command can set a hundred thousand
}

// Prog is the program's name without its directory, "" when there is none.
func (s *Simple) Prog() string {
	if len(s.Argv) == 0 {
		return ""
	}
	return baseName(s.Argv[0].Text)
}

func (s *Simple) setEnv(name string, value Word) {
	if at, ok := s.envAt[name]; ok {
		s.Env[at].Value = value
		return
	}
	if s.envAt == nil {
		s.envAt = map[string]int{}
	}
	s.envAt[name] = len(s.Env)
	s.Env = append(s.Env, Assignment{name, value})
}

// Parse returns every simple command in command, including those in substitutions and `sh -c` bodies,
// after those around them. keywords reads each command from behind the shell keywords in front of it.
// It returns ErrOutOfTime for a script nested too deeply, rather than leave it unread.
func Parse(command Word, keywords bool) ([]*Simple, error) {
	return ParseBefore(command, keywords, time.Now().Add(24*time.Hour)) // no deadline
}

// ParseBefore is Parse with a deadline: past it, it returns ErrOutOfTime.
func ParseBefore(command Word, keywords bool, deadline time.Time) ([]*Simple, error) {
	return parse(command, 0, keywords, deadline)
}

func parse(command Word, depth int, keywords bool, deadline time.Time) ([]*Simple, error) {
	if depth > 2*maxDepth || expired(deadline) {
		return nil, ErrOutOfTime
	}
	tokens, subs, bodies := lex(command)
	var out []*Simple
	current := &Simple{}
	end := func() {
		if len(current.Argv)+len(current.Env)+len(current.Writes)+len(current.Reads)+len(current.Heredocs) > 0 {
			current.unwrap(keywords)
			out = append(out, current)
		}
		current = &Simple{}
	}
	pending := "" // a redirection operator waiting for its target
	for index, tok := range tokens {
		for len(bodies) > 0 && bodies[0].at == index { // given to the command that token is in
			current.Heredocs = append(current.Heredocs, bodies[0].text)
			bodies = bodies[1:]
		}
		if tok.Op {
			if IsSeparator(tok.Text) {
				end()
				pending = ""
			} else {
				pending = tok.Text
			}
			continue
		}
		if pending != "" {
			if slices.Contains(outRedirects, pending) {
				current.Writes = append(current.Writes, tok.Word)
			} else if pending == "<" {
				current.Reads = append(current.Reads, tok.Word)
			}
			pending = ""
			continue
		}
		if len(current.Argv) == 0 {
			if name, value, ok := assignment(tok.Text); ok {
				current.setEnv(name, Word{value, tok.Expanded})
				continue
			}
		}
		current.Argv = append(current.Argv, tok.Word)
	}
	for _, b := range bodies { // a `<<` at the very end
		current.Heredocs = append(current.Heredocs, b.text)
	}
	end()

	var inner []Word
	for _, simple := range out {
		if script, ok := simple.ShellBody(); ok {
			inner = append(inner, script)
		}
	}
	for _, sub := range subs {
		inner = append(inner, Word{sub, command.Expanded})
	}
	for _, script := range inner {
		found, err := parse(script, depth+1, keywords, deadline)
		if err != nil {
			return nil, err
		}
		out = append(out, found...)
	}
	return out, nil
}

// unwrap moves what stands in front of the program that does the work from Argv to Prefix.
func (s *Simple) unwrap(keywords bool) {
	words := s.Argv
	rest := s.pastWrappers(words)
	if keywords {
		rest = s.pastKeywords(rest)
	}
	cut := len(words) - len(rest)
	// capped, so that appending to Prefix cannot write over Argv
	s.Prefix, s.Argv = words[:cut:cut], rest
}

// PastWrappers parts a command, without the assignments in front of it, into its runner prefixes and the program with
// its arguments.
func PastWrappers(argv []string) (prefix, program []string) {
	for len(argv) > 0 {
		if _, _, assigns := assignment(argv[0]); !assigns {
			break
		}
		argv = argv[1:]
	}
	words := make([]Word, len(argv))
	for i, text := range argv {
		words[i].Text = text
	}
	cut := len(argv) - len(new(Simple).pastWrappers(words))
	return argv[:cut], argv[cut:]
}

// pastWrappers drops the runner prefixes of argv: `env`, `sudo`, `timeout`, ...
func (s *Simple) pastWrappers(argv []Word) []Word {
	for len(argv) > 0 {
		name := baseName(argv[0].Text)
		at := slices.IndexFunc(wrappers, func(w program) bool { return w.name == name })
		if at < 0 {
			return argv
		}
		i := 1
	arguments:
		for ; i < len(argv); i++ {
			arg := argv[i].Text
			key, value, assigns := assignment(arg)
			switch {
			case name == "env" && assigns:
				// Unmarked also when argv[i] is Expanded, as in the Python reader.
				s.setEnv(key, Word{Text: value})
			case strings.HasPrefix(arg, "-") && arg != "-":
				if slices.Contains(wrappers[at].takesValue, arg) {
					i++
				}
			case name == "timeout" && isDuration(arg):
			default:
				break arguments
			}
		}
		argv = argv[min(i, len(argv)):]
	}
	return argv
}

// pastKeywords drops the shell keywords in front of a command, what may follow them, and the
// wrappers behind them. argv has no wrapper in front.
func (s *Simple) pastKeywords(argv []Word) []Word {
	for len(argv) > 0 {
		first := argv[0]
		name, value, assigns := assignment(first.Text)
		switch {
		case first.Text == "function", first.Text == "coproc" && len(argv) > 2 && argv[2].Text == "{":
			argv = argv[min(2, len(argv)):] // `function name {`, `coproc name {`
		case assigns:
			s.setEnv(name, Word{value, first.Expanded})
			argv = argv[1:]
		case IsKeyword(first.Text):
			argv = argv[1:]
		default:
			return argv
		}
		argv = s.pastWrappers(argv)
	}
	return argv
}

// ShellArgv returns the argv of a shell call (`bash ...`, `fish ...`, also `busybox sh ...`), nil for
// any other command.
func (s *Simple) ShellArgv() []Word {
	if IsShell(s.Prog()) {
		return s.Argv
	}
	if s.Prog() == "busybox" && len(s.Argv) > 1 && slices.Contains(busyboxShells, s.Argv[1].Text) {
		return s.Argv[1:]
	}
	return nil
}

// ShellBody returns the script of `bash -c '<script>'` or `eval <script>`; ok is false when there is
// none.
func (s *Simple) ShellBody() (script Word, ok bool) {
	if s.Prog() == "eval" {
		return Joined(s.Argv, 1), true
	}
	argv := s.ShellArgv()
	for i := 1; i < len(argv)-1; i++ {
		if isScriptFlag(argv[i].Text) {
			at := i + 1
			if argv[at].Text == "--" && at+1 < len(argv) {
				at++
			}
			return argv[at], true
		}
	}
	return Word{}, false
}

func baseName(path string) string {
	return path[strings.LastIndexByte(path, '/')+1:]
}

// Joined is the words from index from on with spaces between them, Expanded when any of words is.
func Joined(words []Word, from int) (line Word) {
	texts := make([]string, len(words))
	for i, word := range words {
		texts[i] = word.Text
		line.Expanded = line.Expanded || word.Expanded
	}
	line.Text = strings.Join(texts[from:], " ")
	return line
}
