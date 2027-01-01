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
)

const maxDepth = 3

// ErrOutOfTime means that the command was not fully read, because it nests too deeply.
var ErrOutOfTime = errors.New("the command was not fully read: out of time, or nested too deeply")

// Word is one word of a command. Expanded marks a word that held a substitution, whose output is not
// in Text: `$(pwd)/x` reads `/x`.
type Word struct {
	Text     string
	Expanded bool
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
	return parse(command, 0, keywords)
}

func parse(command Word, depth int, keywords bool) ([]*Simple, error) {
	if depth > 2*maxDepth {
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
		if tok.op {
			if isSeparator(tok.Text) {
				end()
				pending = ""
			} else {
				pending = tok.Text
			}
			continue
		}
		if pending != "" {
			switch pending {
			case ">", ">>", ">|", "&>", "&>>":
				current.Writes = append(current.Writes, tok.Word)
			case "<":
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
		if script, ok := simple.shellBody(); ok {
			inner = append(inner, script)
		}
	}
	for _, sub := range subs {
		inner = append(inner, Word{sub, command.Expanded})
	}
	for _, script := range inner {
		found, err := parse(script, depth+1, keywords)
		if err != nil {
			return nil, err
		}
		out = append(out, found...)
	}
	return out, nil
}

// isSeparator reports whether op ends a simple command; any other operator is a redirection.
func isSeparator(op string) bool {
	switch op {
	case ";", "&&", "||", "|", "|&", "&", "(", ")", "\n":
		return true
	}
	return false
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

// pastWrappers drops the runner prefixes of argv: `env`, `sudo`, `timeout`, ...
func (s *Simple) pastWrappers(argv []Word) []Word {
	for len(argv) > 0 {
		name := baseName(argv[0].Text)
		takesValue, ok := wrapperOptions(name)
		if !ok {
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
				if slices.Contains(takesValue, arg) {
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
		case isKeyword(first.Text):
			argv = argv[1:]
		default:
			return argv
		}
		argv = s.pastWrappers(argv)
	}
	return argv
}

// wrapperOptions returns the options of a runner prefix that take a value; ok is false for a program
// that is none.
func wrapperOptions(name string) (takesValue []string, ok bool) {
	switch name {
	case "sudo":
		return []string{"-u", "-g", "-C", "-h", "-p", "-U"}, true
	case "env":
		return []string{"-u", "-C", "-S"}, true
	case "nice":
		return []string{"-n"}, true
	case "ionice":
		return []string{"-c", "-n", "-p"}, true
	case "timeout":
		return []string{"-s", "-k"}, true
	case "exec":
		return []string{"-a"}, true
	case "stdbuf":
		return []string{"-i", "-o", "-e"}, true
	case "xargs":
		return []string{"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"}, true
	case "nohup", "time", "command", "builtin", "setsid", "chronic":
		return nil, true
	}
	return nil, false
}

// isKeyword reports whether word is one of the shell's own that a command may stand behind:
// `then git ...`, `{ rm x; }`.
func isKeyword(word string) bool {
	switch word {
	case "if", "then", "elif", "else", "fi", "while", "until", "do", "done", "esac", "{", "}", "!", "coproc", "time":
		return true
	}
	return false
}

// shellArgv returns the argv of a shell call (`bash ...`, `fish ...`, also `busybox sh ...`), nil for
// any other command.
func (s *Simple) shellArgv() []Word {
	switch s.Prog() {
	case "bash", "sh", "zsh", "dash", "ksh", "fish":
		return s.Argv
	case "busybox":
		if len(s.Argv) > 1 {
			switch s.Argv[1].Text {
			case "sh", "ash", "hush":
				return s.Argv[1:]
			}
		}
	}
	return nil
}

// shellBody returns the script of `bash -c '<script>'` or `eval <script>`; ok is false when there is
// none.
func (s *Simple) shellBody() (script Word, ok bool) {
	if s.Prog() == "eval" {
		texts := make([]string, 0, len(s.Argv))
		for _, word := range s.Argv {
			texts = append(texts, word.Text)
			script.Expanded = script.Expanded || word.Expanded
		}
		script.Text = strings.Join(texts[1:], " ")
		return script, true
	}
	argv := s.shellArgv()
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
