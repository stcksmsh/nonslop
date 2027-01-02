package shell

import (
	"regexp"
	"slices"
	"strings"
	"sync"
)

var (
	blockOpens  = []string{"{", "if", "while", "until", "for", "select", "[["}
	blockCloses = []string{"}", "fi", "done"}
	// catReads are the long options of `cat` that leave it reading its input; `--help` is not one.
	catReads = []string{"--", "--number", "--number-nonblank", "--squeeze-blank", "--show-all", "--show-ends", "--show-tabs",
		"--show-nonprinting"}

	// toldWord is a heredoc delimiter that the lexer and a shell read alike. Its classes are Python's `\w` and `\s`.
	toldWord = sync.OnceValue(func() *regexp.Regexp {
		const name = `[\p{L}\p{N}_.-]+`
		return regexp.MustCompile(`^-?[ \t]*(?:\\?` + name + `|'` + name + `'|"` + name + `")(?:[\s\x0b\x1c-\x1f\x{85}\pZ|;&<>)]|$)`)
	})
)

// part is what stands between two separators of a command.
type part struct {
	words []string
	after string // the separator behind it
	fed   bool   // whether its input comes from a pipe, a heredoc or `<`
}

// StdinTables returns the tables of CatWaits, for cmd/heavydump.
func StdinTables() map[string][]string {
	return map[string][]string{"BLOCK_OPENS": blockOpens, "BLOCK_CLOSES": blockCloses, "CAT_READS": catReads}
}

// CatWaits reports whether command has a `cat` at its top level with no file and nothing that feeds its input, so that
// the call hangs until it times out. A group, a substitution or a `sh -c` body may get its input from around it and is
// not judged. It is false wherever that cannot be told.
func CatWaits(command string) bool {
	if unsure(command) {
		return false
	}
	// the added newline records a heredoc whose operator ends the command
	tokens, subs, bodies := lex(Word{Text: command + "\n"})
	// a `)` in the body of a heredoc inside a substitution ends that early
	if slices.ContainsFunc(subs, func(text string) bool { return strings.Contains(text, "<<") }) {
		return false
	}
	depth, waiting := 0, false
	for _, p := range parts(tokens, bodies) {
		change, words := pastBlocks(p.words)
		depth += change
		head := ""
		if len(words) > 0 {
			head, words = words[0], words[1:]
		}
		isCat := head == "cat" || head == "/bin/cat"
		// `case` patterns unbalance the parentheses; `exec <` feeds what follows; `cat` may be a function
		if head == "case" || head == "exec" && p.fed || head == "cat" && p.after == "(" ||
			head == "function" && slices.Equal(words, []string{"cat"}) {
			return false
		}
		if isCat && depth == 0 && !p.fed && !slices.ContainsFunc(words, leavesInput) {
			waiting = true
		}
		depth += one(p.after == "(") - one(p.after == ")")
		if p.after == "&" { // a background list reads /dev/null
			waiting = false
		} else if waiting && (p.after == ";" || p.after == "\n") {
			return true
		}
	}
	return waiting
}

// unsure reports whether the lexer may read command otherwise than a shell does: a `$'...'`, or a heredoc whose
// delimiter is no plain word.
func unsure(command string) bool {
	if strings.Contains(command, "$'") {
		return true
	}
	for rest := command; ; {
		at := strings.IndexByte(rest, '<')
		if at < 0 {
			return false
		}
		behind := strings.TrimLeft(rest[at:], "<")
		if len(rest)-at-len(behind) == len("<<") && !toldWord().MatchString(behind) {
			return true
		}
		rest = behind
	}
}

// leavesInput reports whether `cat` may not read its input with this argument: a file, or an option such as `--help`.
func leavesInput(word string) bool {
	flags, short := strings.CutPrefix(word, "-")
	for i := 0; i < len(flags); i++ {
		short = short && isLetter(flags[i])
	}
	return !short && !slices.Contains(catReads, word)
}

func parts(tokens []Token, bodies []body) (found []part) {
	var words []string
	start, target, fed, piped, last := 0, false, false, false, ""
	for i, token := range append(tokens, Token{Word: Word{Text: "\n"}, Op: true}) {
		if !token.Op || !IsSeparator(token.Text) {
			if token.Op {
				fed = fed || strings.HasPrefix(token.Text, "<")
			} else if !target {
				words = append(words, token.Text)
			}
			target = token.Op
			continue
		}
		if token.Text == "\n" && len(words) == 0 && slices.Contains([]string{"|", "|&", "&&", "||"}, last) {
			continue // the list goes on
		}
		heredoc := slices.ContainsFunc(bodies, func(b body) bool { return start <= b.at && b.at <= i })
		found = append(found, part{words, token.Text, fed || piped || heredoc})
		piped, last = token.Text == "|" || token.Text == "|&", token.Text
		words, start, target, fed = nil, i+1, false, false
	}
	return found
}

// pastBlocks returns how many compound commands the keywords in front of words open (negative: close), and the words
// of the command behind them.
func pastBlocks(words []string) (depth int, rest []string) {
	for len(words) > 0 {
		head := words[0]
		if head == "function" || head == "coproc" { // the next word may be a name, and a coproc reads a pipe
			return depth + one(slices.Contains(words, "{")), words[:min(2, len(words))]
		}
		if _, _, assigns := assignment(head); !assigns && !IsKeyword(head) && !slices.Contains(blockOpens, head) {
			break
		}
		words = words[1:]
		depth += one(slices.Contains(blockOpens, head)) - one(slices.Contains(blockCloses, head))
		if head == "for" || head == "select" || head == "[[" { // what follows is no command
			return depth - one(slices.Contains(words, "]]")), nil
		}
	}
	return depth - one(slices.Contains(words, "]]")), words
}

func one(given bool) int {
	if given {
		return 1
	}
	return 0
}
