package shell

import "strings"

// Split returns the words of an alias as git splits them: at blanks, with quotes and backslashes read as in a shell, and
// nothing expanded. ok is false when a quote is left open, or a backslash ends the text.
func Split(text string) (words []string, ok bool) {
	var word strings.Builder
	quote, inWord := byte(0), false
	for i := 0; i < len(text); i++ {
		char := text[i]
		switch {
		case quote != 0 && char == quote:
			quote = 0
		case char == '\\' && quote != '\'':
			if i++; i == len(text) {
				return nil, false
			}
			if quote != 0 && text[i] != '"' && text[i] != '\\' { // between double quotes it is only special before these
				word.WriteByte('\\')
			}
			word.WriteByte(text[i])
			inWord = true
		case quote == 0 && (char == '\'' || char == '"'):
			quote, inWord = char, true
		case quote == 0 && strings.IndexByte(" \t\r\n", char) >= 0:
			if inWord {
				words = append(words, word.String())
			}
			word.Reset()
			inWord = false
		default:
			word.WriteByte(char)
			inWord = true
		}
	}
	if inWord {
		words = append(words, word.String())
	}
	return words, quote == 0
}

// Quote returns word as the shell reads it back, with nothing in it expanded.
func Quote(word string) string { return "'" + strings.ReplaceAll(word, "'", `'"'"'`) + "'" }
