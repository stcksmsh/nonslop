package secret

import (
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/stcksmsh/nonslop/internal/shell"
)

// The tables are slices, not maps, because a map is built each time the program starts.

// plainReaders only read and print. Not `sort`, `uniq`, `xxd` or `diff`, which can write.
var plainReaders = []string{"cat", "head", "tail", "grep", "egrep", "fgrep", "rg", "cut", "strings", "od", "hexdump",
	"base64", "nl", "tac", "paste", "column", "fold", "rev", "join", "comm", "expand", "unexpand", "fmt", "pr", "cmp",
	"jq", "ls", "wc", "echo"}

// interpreters are those whose script RunsOneScript passes; it refuses a shell.
var interpreters = []string{"python", "python3", "node", "deno", "bun", "ruby", "perl", "php"}

// RawSegments returns the words of each command as written, wrappers and keywords included. They are nil when one
// holds a substitution or a redirect to a file, or when the lexer may read the text otherwise than the shell.
func RawSegments(command string, deadline time.Time) ([][]string, error) {
	if expired(deadline) {
		return nil, shell.ErrOutOfTime
	}
	if strings.Contains(command, "`") || strings.Contains(command, "$(") || unsureLex(command) {
		return nil, nil
	}
	tokens, subs := shell.Lex(command)
	if len(subs) > 0 {
		return nil, nil
	}
	segments, words, redirect := [][]string{}, []string(nil), ""
	for _, token := range append(tokens, shell.Token{Word: shell.Word{Text: "\n"}, Op: true}) {
		switch {
		case token.Op && !shell.IsSeparator(token.Text):
			redirect = token.Text
		case token.Op:
			if words != nil {
				segments = append(segments, words)
			}
			words, redirect = nil, ""
		case redirect == "":
			words = append(words, token.Text)
		default:
			descriptor := redirect == ">&" && (token.Text == "-" || token.Text != "" && strings.TrimFunc(token.Text, unicode.IsDigit) == "")
			if strings.Contains(redirect, ">") && token.Text != "/dev/null" && !descriptor {
				return nil, nil
			}
			redirect = ""
		}
	}
	return segments, nil
}

// unsureLex reports whether command holds text that the lexer may read otherwise than the shell does: `$'...'`, and a
// heredoc whose delimiter is not one plain or quoted word, as it can hide lines.
func unsureLex(command string) bool {
	if strings.Contains(command, "$'") {
		return true
	}
	if !strings.Contains(command, "<<") {
		return false
	}
	plain := regexp.MustCompile(`^-?[ \t]*(\\?[\pL\pN_.-]+|'[\pL\pN_.-]+'|"[\pL\pN_.-]+")([\s|;&<>)]|$)`)
	for from := 0; ; {
		at := strings.Index(command[from:], "<<")
		if at < 0 {
			return false
		}
		end := from + at + 2
		rest := strings.TrimLeft(command[end:], "<")
		if len(rest) == len(command)-end && !plain.MatchString(rest) { // a `<<<` opens no heredoc
			return true
		}
		from = len(command) - len(rest)
	}
}

// OnlyReads reports whether nothing in the call can change a file or the folder: every command in it is a plain
// reader. A file is judged before the call runs, so only then is it the file that gets read. segments are those of
// RawSegments, nil when they are not known.
func OnlyReads(segments [][]string) bool {
	return segments != nil && !slices.ContainsFunc(segments, func(words []string) bool {
		words = inLoop(words)
		return len(words) > 0 && !plainRead(words)
	})
}

// RunsOneScript reports whether the call is one interpreter beside plain readers and `cd`, so that nothing before it
// can make a file. Its script or its inline code must come first: an option in front, or one after the code, may set
// the folder it reads from.
func RunsOneScript(segments [][]string) bool {
	var script []string
	for _, words := range segments {
		if words[0] == "cd" || plainRead(words) {
			continue
		}
		if script != nil {
			return false
		}
		script = words
	}
	if script == nil {
		return false
	}
	prog, args := script[0][strings.LastIndex(script[0], "/")+1:], script[1:]
	if !isInterpreter(prog) {
		return false
	}
	switch {
	case len(args) == 0 || args[0] == "-":
		return true
	case slices.Contains([]string{"-c", "-e", "-p"}, args[0]):
		args = args[min(2, len(args)):]
	case strings.ContainsAny(args[0], "./"):
		args = args[:1]
	default:
		return false // a subcommand (`bun run`), whose options may follow
	}
	return !slices.ContainsFunc(args, func(word string) bool { return !pathLike(word) || word[0] == '-' })
}

func isInterpreter(prog string) bool {
	version, versioned := strings.CutPrefix(prog, "python3.")
	return slices.Contains(interpreters, prog) || versioned && version != "" && strings.TrimFunc(version, unicode.IsDigit) == ""
}

func pathLike(word string) bool {
	return word != "" && !strings.ContainsFunc(word, func(r rune) bool {
		return !inWord(r) && !strings.ContainsRune("./~@+-", r)
	})
}

// inWord reports whether r is what Python's `\w` matches.
func inWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// inLoop returns the command a segment holds behind shell keywords; a `for` header runs none. A loop variable in
// capitals may be `PATH`, so such a header is not passed over.
func inLoop(words []string) []string {
	for len(words) > 0 && shell.IsKeyword(words[0]) {
		words = words[1:]
	}
	if len(words) > 2 && words[0] == "for" && words[2] == "in" && isLower(words[1]) {
		return nil
	}
	return words
}

// isLower reports whether name has a small letter and no capital. Nor any character outside ASCII: no shell variable
// has one.
func isLower(name string) bool {
	return strings.ContainsFunc(name, func(r rune) bool { return 'a' <= r && r <= 'z' }) &&
		!strings.ContainsFunc(name, func(r rune) bool { return 'A' <= r && r <= 'Z' || r > unicode.MaxASCII })
}

// plainRead reports whether one command, as written, only reads: a wrapper or a path to a program is not one.
func plainRead(words []string) bool {
	switch words[0] {
	case "openssl":
		// the `\n?` is for a word with a newline at its end
		writes := regexp.MustCompile(`^--?((out|writerand)(=|\n?$)|CA)`)
		return len(words) > 1 && words[1] == "x509" && slices.Contains(words, "-in") && !slices.ContainsFunc(words, writes.MatchString)
	case "rg": // these options run a program
		if slices.ContainsFunc(words, func(word string) bool {
			return strings.HasPrefix(word, "--pre") || strings.HasPrefix(word, "--hostname-bin")
		}) {
			return false
		}
	}
	return slices.Contains(plainReaders, words[0])
}

func expired(deadline time.Time) bool { return time.Now().After(deadline) }
