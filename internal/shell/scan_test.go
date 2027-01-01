package shell

import "testing"

func TestAssignment(t *testing.T) {
	for _, c := range []struct {
		word, name, value string
		ok                bool
	}{
		{"A=1", "A", "1", true}, {"_a9=x=y", "_a9", "x=y", true}, {"A=", "A", "", true},
		{"A=1\n", "A", "1\n", true}, {"A=\xed\xa0\x80", "A", "\xed\xa0\x80", true},
		{"", "", "", false}, {"A", "", "", false}, {"=1", "", "", false}, {"9A=1", "", "", false},
		{"A-B=1", "", "", false}, {"é=1", "", "", false}, {"A٣=1", "", "", false}, {"A\n=1", "", "", false},
	} {
		name, value, ok := assignment(c.word)
		if name != c.name || value != c.value || ok != c.ok {
			t.Errorf("assignment(%q) = %q, %q, %v", c.word, name, value, ok)
		}
	}
}

func TestHeredocDelimiter(t *testing.T) {
	for _, c := range []struct {
		text, delimiter string
		size            int
	}{
		{"E", "E", 1}, {" \t E\nx", "E", 4}, {"'E' x", "E", 3}, {`"E"x`, "E", 3}, {`\E;`, `\E`, 2},
		{"E'F'", "E", 1}, {"é²\u00a0x", "é²", 4}, {"E\x1cF", "E", 1}, {"E\x85F", "E\x85F", 3},
		{"E\u0085F", "E", 1}, {"E\u3000F", "E", 1}, {"E\x00F", "E\x00F", 3}, {"E\r\n", "E", 1},
		{"E\xed\xa0\x80", "E\xed\xa0\x80", 4}, {"E\u200bF", "E\u200bF", 5},
		{"", "", 0}, {"  ", "", 0}, {"\nE", "", 0}, {"\rE", "", 0}, {"''", "", 0}, {"'E", "", 0},
		{`'E"`, "", 0}, {"'E F'", "", 0}, {"(x)", "", 0}, {"$(x)", "$", 1},
	} {
		if delimiter, size := heredocDelimiter(c.text); delimiter != c.delimiter || size != c.size {
			t.Errorf("heredocDelimiter(%q) = %q, %d, want %q, %d", c.text, delimiter, size, c.delimiter, c.size)
		}
	}
}

func TestYesNoScanners(t *testing.T) {
	for _, c := range []struct {
		name    string
		scan    func(string) bool
		yes, no []string
	}{
		{"isDuration", isDuration,
			[]string{"10", "1.5m", "...", ".s", "٣h", "𝟙"}, []string{"", "s", "10ms", "10\n", "10x", "²", "-1", "10 s"}},
		{"isScriptFlag", isScriptFlag,
			[]string{"-c", "-lc", "-cl", "-xcX"}, []string{"", "c", "-", "-l", "--c", "-c1", "-c\n", "-éc", "-C"}},
		{"allDigits", allDigits,
			[]string{"0", "29", "٣", "²", "①", "1²٣", "\U0001f10a"}, []string{"", "1a", "½", "一", "-1", "1\n", "\xed\xa0\x80"}},
	} {
		for _, word := range c.yes {
			if !c.scan(word) {
				t.Errorf("%s(%q) = false", c.name, word)
			}
		}
		for _, word := range c.no {
			if c.scan(word) {
				t.Errorf("%s(%q) = true", c.name, word)
			}
		}
	}
}

func TestMatchingParen(t *testing.T) {
	for _, c := range []struct {
		text string
		want int
	}{
		{"a)b", 1}, {"(a)b)", 4}, {"')')", 3}, {`")")`, 3}, {`"\")")`, 5}, {`\))`, 2}, {`'\')`, 3},
		{"", 0}, {"(a)", 3}, {"'a)", 3}, {`\`, 1},
	} {
		if got := matchingParen(c.text, 0); got != c.want {
			t.Errorf("matchingParen(%q) = %d, want %d", c.text, got, c.want)
		}
	}
}

func TestOperatorAt(t *testing.T) {
	for text, want := range map[string]string{
		"&>>x": "&>>", "&>x": "&>", "&&x": "&&", "&x": "&", "|&": "|&", "||": "||", "|": "|", ">|": ">|", ">>": ">>",
		">&1": ">&", "> ": ">", "<<<x": "<<<", "<&0": "<&", "<x": "<", ";;": ";", "(": "(", ")": ")", "x>": "", "é": "",
	} {
		if got := operatorAt(text); got != want {
			t.Errorf("operatorAt(%q) = %q, want %q", text, got, want)
		}
	}
}
