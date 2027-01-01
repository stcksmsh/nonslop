package shell

import (
	"strings"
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
