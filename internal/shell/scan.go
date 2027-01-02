package shell

import (
	"path"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"
)

// The scanners here stand in for the Python reader's regular expressions and for str.isdigit, with
// Python's idea of a digit and a space. Python knows the digits of its own Unicode version and Go
// those of its, so a digit newer than the Python in use is one here only.

// assignment splits `NAME=value` at its first `=`; ok is false for any other word.
// Python: ^[A-Za-z_][A-Za-z0-9_]*=
func assignment(word string) (name, value string, ok bool) {
	name, value, ok = strings.Cut(word, "=")
	if !ok || name == "" || '0' <= name[0] && name[0] <= '9' {
		return "", "", false
	}
	for i := 0; i < len(name); i++ {
		if c := name[i]; c != '_' && !isLetter(c) && (c < '0' || c > '9') {
			return "", "", false
		}
	}
	return name, value, true
}

// heredocDelimiter reads the word after `<<` or `<<-`: the delimiter without its quotes and the
// number of bytes read, 0 when there is no delimiter to read.
// Python: [ \t]*(['"]?)([^\s'"<>|;&()]+)\1
func heredocDelimiter(text string) (delimiter string, size int) {
	word := strings.TrimLeft(text, " \t")
	quote := ""
	if strings.HasPrefix(word, "'") || strings.HasPrefix(word, `"`) {
		quote, word = word[:1], word[1:]
	}
	end := strings.IndexFunc(word, func(r rune) bool { return isSpace(r) || strings.ContainsRune(`'"<>|;&()`, r) })
	if end < 0 {
		end = len(word)
	}
	if end == 0 || !strings.HasPrefix(word[end:], quote) {
		return "", 0
	}
	return word[:end], len(text) - len(word) + end + len(quote)
}

// operator is a `<<` in a line, with the word after it as written.
type operator struct {
	at, end   int
	stripTabs bool
	word      string
}

// heredocOperator returns the first `<<` in line at or after from; ok is false when there is none.
// Python: (?<!<)<<(?!<)(-?)[ \t]*((?:'[^'\n]*'|"[^"\n]*"|[^\s<>|;&()'"])*)
func heredocOperator(line string, from int) (op operator, ok bool) {
	for at := from; ; at++ {
		next := strings.Index(line[at:], "<<")
		if next < 0 {
			return operator{}, false
		}
		at += next
		if at > 0 && line[at-1] == '<' || strings.HasPrefix(line[at+2:], "<") {
			continue
		}
		rest, stripTabs := strings.CutPrefix(line[at+2:], "-")
		rest = strings.TrimLeft(rest, " \t")
		size := 0
		for size < len(rest) {
			c, width := utf8.DecodeRuneInString(rest[size:])
			if c == '\'' || c == '"' {
				end := strings.IndexByte(rest[size+1:], rest[size])
				if end < 0 {
					break
				}
				width = end + 2
			} else if isSpace(c) || strings.ContainsRune("<>|;&()", c) {
				break
			}
			size += width
		}
		return operator{at, len(line) - len(rest) + size, stripTabs, rest[:size]}, true
	}
}

// toldDelimiter returns the delimiter a heredoc's word stands for; ok is false when its quoting is not
// one that the command parser reads as the shell does.
func toldDelimiter(word string) (delimiter string, ok bool) {
	delimiter, size := heredocDelimiter(word)
	if size == 0 || size != len(word) {
		return "", false
	}
	switch word[0] {
	case '\'':
		return delimiter, delimiter[0] != '\\'
	case '"':
		return delimiter, !strings.ContainsAny(delimiter, "\\$`")
	}
	plain := word
	if word[0] == '\\' { // `\E` is quoted, and the E may be any character
		if len(word) == 1 || word[1] == '\\' {
			return "", false
		}
		delimiter = word[1:]
		_, width := runeAt(delimiter)
		plain = delimiter[width:]
	}
	return delimiter, strings.IndexFunc(plain, func(r rune) bool {
		return !unicode.IsLetter(r) && !unicode.IsNumber(r) && !strings.ContainsRune("_.@%+=:,/-", r)
	}) < 0
}

// NormPath is Python's os.path.normpath: path.Clean, but exactly two slashes in front stay.
func NormPath(name string) string {
	clean := path.Clean(name)
	if strings.HasPrefix(name, "//") && !strings.HasPrefix(name, "///") {
		return "/" + clean
	}
	return clean
}

// runeAt decodes the character text starts with. Unlike utf8.DecodeRuneInString it takes a lone
// surrogate as one character, as Python does.
func runeAt(text string) (char rune, size int) {
	char, size = utf8.DecodeRuneInString(text)
	if char == utf8.RuneError && size == 1 && len(text) > 2 && text[0] == 0xed {
		return 0xd000 | rune(text[1]&0x3f)<<6 | rune(text[2]&0x3f), 3
	}
	return char, size
}

// GlobMatches reports whether the glob matches all of name, as Python's fnmatch.fnmatchcase does.
func GlobMatches(name, glob string, deadline time.Time) (bool, error) {
	afterStar, retry := "", "" // the glob behind its last `*`, and the name from where that is tried next
	starred := false
	for name != "" || glob != "" {
		if strings.HasPrefix(glob, "*") {
			glob = glob[1:]
			afterStar, retry, starred = glob, name, true
			continue
		}
		if name != "" && glob != "" {
			char, size := runeAt(name)
			if matches, width := globOne(glob, char); matches {
				name, glob = name[size:], glob[width:]
				continue
			}
		}
		if !starred || retry == "" {
			return false, nil
		}
		if expired(deadline) {
			return false, ErrOutOfTime
		}
		_, size := runeAt(retry)
		retry = retry[size:]
		name, glob = retry, afterStar
	}
	return true, nil
}

// globOne reports whether the first part of glob, which is no `*`, matches char, and that part's size.
func globOne(glob string, char rune) (matches bool, size int) {
	first, size := runeAt(glob)
	if first == '?' {
		return true, size
	}
	set, negated := strings.CutPrefix(glob[1:], "!")
	end := 0
	if first == '[' && set != "" {
		end = strings.IndexByte(set[1:], ']') + 1 // a `]` right at the start is one of the set
	}
	if end == 0 {
		return first == char, size
	}
	size = len(glob) - len(set) + end + 1
	for set = set[:end]; set != ""; {
		low, width := runeAt(set)
		set = set[width:]
		high := low
		if len(set) > 1 && set[0] == '-' {
			high, width = runeAt(set[1:])
			set = set[1+width:]
			if low > high {
				return true, size // no range; the Python reader may read a `!` behind it as a negation
			}
		}
		matches = matches || low <= char && char <= high
	}
	return matches != negated, size
}

// isDuration reports whether word is the time `timeout` takes, such as 10 or 1.5m.
// Python: [\d.]+[smhd]?, on the whole word
func isDuration(word string) bool {
	if word != "" && strings.IndexByte("smhd", word[len(word)-1]) >= 0 {
		word = word[:len(word)-1]
	}
	return word != "" && strings.IndexFunc(word, func(r rune) bool { return r != '.' && !unicode.IsDigit(r) }) < 0
}

// isScriptFlag reports whether word is a group of short options with `c` among them, such as -lc.
// Python: -[A-Za-z]*c[A-Za-z]*, on the whole word
func isScriptFlag(word string) bool {
	if !strings.HasPrefix(word, "-") {
		return false
	}
	for i := 1; i < len(word); i++ {
		if !isLetter(word[i]) {
			return false
		}
	}
	return strings.Contains(word, "c")
}

func isLetter(c byte) bool {
	return 'a' <= c && c <= 'z' || 'A' <= c && c <= 'Z'
}

// isSpace is Python's `\s`: what unicode.IsSpace takes, and the four ASCII separators.
func isSpace(r rune) bool {
	return unicode.IsSpace(r) || 0x1c <= r && r <= 0x1f
}

// allDigits is Python's str.isdigit.
func allDigits(word string) bool {
	return word != "" && strings.IndexFunc(word, func(r rune) bool { return !isDigit(r) }) < 0
}

// isDigit also takes the digits that are no decimals, such as ² and ①, which unicode.IsDigit does not.
func isDigit(r rune) bool {
	if r < utf8.RuneSelf {
		return '0' <= r && r <= '9'
	}
	if unicode.IsDigit(r) {
		return true
	}
	for _, span := range [...][2]rune{
		{0xb2, 0xb3}, {0xb9, 0xb9}, {0x1369, 0x1371}, {0x19da, 0x19da}, {0x2070, 0x2070},
		{0x2074, 0x2079}, {0x2080, 0x2089}, {0x2460, 0x2468}, {0x2474, 0x247c}, {0x2488, 0x2490},
		{0x24ea, 0x24ea}, {0x24f5, 0x24fd}, {0x24ff, 0x24ff}, {0x2776, 0x277e}, {0x2780, 0x2788},
		{0x278a, 0x2792}, {0x10a40, 0x10a43}, {0x10e60, 0x10e68}, {0x11052, 0x1105a}, {0x1f100, 0x1f10a},
	} {
		if span[0] <= r && r <= span[1] {
			return true
		}
	}
	return false
}
