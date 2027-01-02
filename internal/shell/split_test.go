package shell

import (
	"strings"
	"testing"
)

// The words are joined with "|", and "-" is for a text that is not read.
func TestSplit(t *testing.T) {
	for text, want := range map[string]string{
		"": "", "  ": "", "a": "a", " a  b ": "a|b", "a\tb\nc\rd": "a|b|c|d", "a\vb\u00a0c": "a\vb\u00a0c",
		"'a b' c": "a b|c", `"a b" c`: "a b|c", "a''b": "ab", "'' a": "|a", `a ""`: "a|", `a'b "c'd`: `ab "cd`, `"it's"`: "it's",
		`a\ b`: "a b", `\'a`: "'a", `"a\"b"`: `a"b`, `"a\\b"`: `a\b`, `"a\b"`: `a\b`, `"a\$b"`: `a\$b`, `'a\b'`: `a\b`, `\\`: `\`,
		"a #b": "a|#b", "$a `b` *": "$a|`b`|*", "a;b": "a;b", "é b": "é|b",
		"'a": "-", `"a`: "-", `a\`: "-", `"a\`: "-", `a "b" '`: "-",
	} {
		words, ok := Split(text)
		got := strings.Join(words, "|")
		if !ok {
			got = "-"
		}
		if got != want {
			t.Errorf("%q: %q, want %q", text, got, want)
		}
	}
}

func TestQuote(t *testing.T) {
	for _, word := range []string{"", "a", "a b", "it's", `"a" $b \`, "a\nb", "'"} {
		if words, ok := Split("x " + Quote(word) + " y"); !ok || len(words) != 3 || words[1] != word {
			t.Errorf("%q: %q, %v", word, words, ok)
		}
	}
}
