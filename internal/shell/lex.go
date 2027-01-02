package shell

import "strings"

// Token is a word, or an operator when Op is set.
type Token struct {
	Word
	Op bool
	At int // where the first character of a word's Text stands in the command; means nothing for an empty word
}

// body is a heredoc's text with the index of the token after its `<<`.
type body struct {
	at   int
	text string
}

// heredoc is a `<<` whose body has not started yet.
type heredoc struct {
	delimiter string
	stripTabs bool
	at        int
}

// lexer reads byte by byte. Every character it looks for is ASCII, and no byte of a longer UTF-8
// sequence is, so a multi-byte character goes through whole, one plain byte after the other.
type lexer struct {
	text     string
	outside  bool // the text itself came from a substitution, so each of its words did
	tokens   []Token
	subs     []string
	bodies   []body
	word     []byte
	wordAt   int // where the first byte of word stands in text
	inWord   bool
	expanded bool
	heredocs []heredoc
}

// Lex splits command into tokens and the bodies of its command substitutions.
func Lex(command string) (tokens []Token, subs []string) {
	tokens, subs, _ = lex(Word{Text: command})
	return tokens, subs
}

// lex splits command into tokens, the bodies of its command substitutions and the bodies of its
// heredocs. It never fails: an unterminated quote runs to the end.
func lex(command Word) (tokens []Token, subs []string, bodies []body) {
	l := lexer{text: command.Text, outside: command.Expanded, expanded: command.Expanded}
	l.run()
	return l.tokens, l.subs, l.bodies
}

func (l *lexer) run() {
	text, n := l.text, len(l.text)
	for i := 0; i < n; {
		c, rest := text[i], text[i:]
		switch {
		case c == '\n':
			l.flush()
			l.operator("\n")
			i = l.readHeredocs(i + 1)
		case c == ' ' || c == '\t':
			l.flush()
			i++
		case c == '#' && !l.inWord:
			i = indexFrom(text, '\n', i)
		case c == '\\':
			if strings.HasPrefix(rest, "\\\n") {
				i += 2
				continue
			}
			if i+1 < n {
				l.add(i+1, i+2)
			}
			l.inWord = true
			i += 2
		case c == '\'':
			end := indexFrom(text, '\'', i+1)
			l.add(i+1, end)
			l.inWord = true
			i = end + 1
		case c == '"':
			i = l.doubleQuoted(i + 1)
		case c == '`':
			i = l.backtick(i)
		case strings.HasPrefix(rest, "$("), strings.HasPrefix(rest, "<("), strings.HasPrefix(rest, ">("):
			i = l.substitution(i + 1)
		case strings.HasPrefix(rest, "<<") && !strings.HasPrefix(rest, "<<<"):
			i = l.heredocStart(i + 2)
		default:
			op := operatorAt(rest)
			if op == "" {
				l.add(i, i+1)
				l.inWord = true
				i++
				continue
			}
			if takesDescriptor(op) && l.inWord && allDigits(string(l.word)) {
				// The fd number of `2>file`. As in the Python reader, `expanded` stays as it is, so the
				// 2 of `$(x)2>file` marks the word after it.
				l.word = l.word[:0]
				l.inWord = false
			}
			l.flush()
			l.operator(op)
			i += len(op)
		}
	}
	l.flush()
}

// add appends text[from:to] to the word being read.
func (l *lexer) add(from, to int) {
	if len(l.word) == 0 {
		l.wordAt = from
	}
	l.word = append(l.word, l.text[from:to]...)
}

// flush ends the word being read, if there is one.
func (l *lexer) flush() {
	if l.inWord {
		l.tokens = append(l.tokens, Token{Word: Word{string(l.word), l.expanded}, At: l.wordAt})
		l.word = l.word[:0]
		l.inWord, l.expanded = false, l.outside
	}
}

func (l *lexer) operator(op string) {
	l.tokens = append(l.tokens, Token{Word: Word{Text: op}, Op: true})
}

// substitution records the body of the substitution whose `(` stands at j and returns the index
// after its `)`.
func (l *lexer) substitution(j int) int {
	end := matchingParen(l.text, j+1)
	l.subs = append(l.subs, l.text[j+1:end])
	l.inWord, l.expanded = true, true
	return end + 1
}

// backtick is substitution for the one that opens with the backtick at i.
func (l *lexer) backtick(i int) int {
	end := indexFrom(l.text, '`', i+1)
	l.subs = append(l.subs, l.text[i+1:end])
	l.inWord, l.expanded = true, true
	return end + 1
}

// doubleQuoted reads a "..." from the character after its opening quote and returns the index after
// the closing one.
func (l *lexer) doubleQuoted(i int) int {
	text, n := l.text, len(l.text)
	l.inWord = true
	for i < n && text[i] != '"' {
		switch {
		case text[i] == '\\' && i+1 < n:
			l.add(i+1, i+2)
			i += 2
		case strings.HasPrefix(text[i:], "$("):
			i = l.substitution(i + 1)
		case text[i] == '`':
			i = l.backtick(i)
		default:
			l.add(i, i+1)
			i++
		}
	}
	return i + 1
}

// heredocStart reads what follows a `<<` and returns the index after the delimiter. Without a
// delimiter it can read, the `<<` is dropped and no body is taken.
func (l *lexer) heredocStart(i int) int {
	l.flush()
	stripTabs := strings.HasPrefix(l.text[i:], "-")
	if stripTabs {
		i++
	}
	if delimiter, size := heredocDelimiter(l.text[i:]); size > 0 {
		l.heredocs = append(l.heredocs, heredoc{strings.TrimLeft(delimiter, `\`), stripTabs, len(l.tokens)})
		i += size
	}
	return i
}

// readHeredocs takes the bodies of the waiting heredocs, which start at i, and returns where the
// commands go on.
func (l *lexer) readHeredocs(i int) int {
	n := len(l.text)
	for _, h := range l.heredocs {
		start, stop := i, i
		for i < n {
			end := indexFrom(l.text, '\n', i)
			line := l.text[i:end]
			i = min(end+1, n)
			if h.stripTabs {
				line = strings.TrimLeft(line, "\t")
			}
			if line == h.delimiter {
				break
			}
			stop = end
		}
		l.bodies = append(l.bodies, body{h.at, l.text[start:stop]})
	}
	l.heredocs = l.heredocs[:0]
	return i
}

// matchingParen returns where the `)` stands that closes the `(` before start, else the end of text.
func matchingParen(text string, start int) int {
	depth := 1
	var quote byte
	for j := start; j < len(text); j++ {
		c := text[j]
		switch {
		case quote != 0:
			if c == '\\' && quote == '"' {
				j++
			} else if c == quote {
				quote = 0
			}
		case c == '\'' || c == '"':
			quote = c
		case c == '\\':
			j++
		case c == '(':
			depth++
		case c == ')':
			depth--
			if depth == 0 {
				return j
			}
		}
	}
	return len(text)
}

// indexFrom returns where c stands in text at or after i, else the end of text.
func indexFrom(text string, c byte, i int) int {
	if at := strings.IndexByte(text[i:], c); at >= 0 {
		return i + at
	}
	return len(text)
}

// operatorAt returns the operator text starts with, "" for none. `<<` is not one: heredocStart reads it.
func operatorAt(text string) string {
	if strings.IndexByte("&<|>;()", text[0]) < 0 {
		return ""
	}
	for _, op := range [...]string{"&>>", "<<<", "&&", "||", "|&", "&>", ">>", ">|", ">&", "<&",
		";", "|", "&", "(", ")", ">", "<"} {
		if strings.HasPrefix(text, op) {
			return op
		}
	}
	return ""
}

// takesDescriptor reports whether a number right before op is a file descriptor.
func takesDescriptor(op string) bool {
	switch op {
	case ">", ">>", ">|", ">&", "<", "<&":
		return true
	}
	return false
}
