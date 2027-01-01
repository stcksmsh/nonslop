package shell

import (
	"errors"
	"fmt"
	"strings"
	"testing"
)

// show writes simple commands on one line: [prefix] NAME=value argv >writes <reads <<heredocs, with *
// after a word that is Expanded.
func show(simples []*Simple) string {
	var lines []string
	for _, s := range simples {
		var parts []string
		add := func(mark string, words []Word) {
			for _, w := range words {
				text := fmt.Sprintf("%s%q", mark, w.Text)
				if w.Expanded {
					text += "*"
				}
				parts = append(parts, text)
			}
		}
		if len(s.Prefix) > 0 {
			parts = append(parts, "[")
			add("", s.Prefix)
			parts = append(parts, "]")
		}
		for _, a := range s.Env {
			add(a.Name+"=", []Word{a.Value})
		}
		add("", s.Argv)
		add(">", s.Writes)
		add("<", s.Reads)
		for _, text := range s.Heredocs {
			add("<<", []Word{{Text: text}})
		}
		lines = append(lines, strings.Join(parts, " "))
	}
	return strings.Join(lines, " ; ")
}

func TestParse(t *testing.T) {
	for _, c := range []struct{ name, command, want string }{
		{"empty", "", ``},
		{"whitespace only", " \t\n ", ``},
		{"words and quotes", `a 'b c' "d\"e" f\ g`, `"a" "b c" "d\"e" "f g"`},
		{"unterminated single quote", `a 'b c`, `"a" "b c"`},
		{"unterminated double quote", `a "b c`, `"a" "b c"`},
		{"unterminated substitution", `a $(b c`, `"a" ""* ; "b" "c"`},
		{"backslash at the end", `a \`, `"a" ""`},
		{"comment", "a # b\nc#d", `"a" ; "c#d"`},
		{"line continuation", "a b\\\nc", `"a" "bc"`},
		{"separators", "a;b&&c||d|e&f", `"a" ; "b" ; "c" ; "d" ; "e" ; "f"`},
		{"substitution in a word", `a "$(pwd)/x" $(b)y`, `"a" "/x"* "y"* ; "pwd" ; "b"`},
		{"backticks", "a `b`", `"a" ""* ; "b"`},
		{"process substitution", "a <(b) >(c)", `"a" ""* ""* ; "b" ; "c"`},
		{"redirections", "a 2>b <c >>d 2>&1 &>e <<<f", `"a" >"b" >"d" >"e" <"c"`},
		{"mark left by a file descriptor", "a $(x)2>f b", `"a" "b" >"f"* ; "x"`},
		{"non-ASCII digit before a redirection", "a ²>f ٣>g é>h", `"a" "é" >"f" >"g" >"h"`},
		{"env order and repeat", "B=1 A=2 B=3 x", `B="3" A="2" "x"`},
		{"marked env", "A=$(b) x", `A=""* "x" ; "b"`},
		{"wrappers", "sudo -u me env A=1 timeout -s 9 1.5m nice git push",
			`[ "sudo" "-u" "me" "env" "A=1" "timeout" "-s" "9" "1.5m" "nice" ] A="1" "git" "push"`},
		{"env option loses the mark", "env A=x$(b) c", `[ "env" "A=x"* ] A="x" "c" ; "b"`},
		{"option without its value", "sudo -u", `[ "sudo" "-u" ]`},
		{"bash -c", "bash -lc -- 'a; b' c", `"bash" "-lc" "--" "a; b" "c" ; "a" ; "b"`},
		{"busybox", "busybox sh -c a", `"busybox" "sh" "-c" "a" ; "a"`},
		{"eval of a substitution", "eval a $(b)", `"eval" "a" ""* ; "a"* ; "b"`},
		{"heredoc", "cat <<E >f\nx\nE\nb", `"cat" >"f" <<"x" ; "b"`},
		{"heredoc with tabs", "cat <<-'E'\n\tx\n\tE\nb", `"cat" <<"\tx" ; "b"`},
		{"two heredocs", "a <<E <<F\n1\nE\n2\nF", `"a" <<"1" <<"2"`},
		{"heredoc without its end", "a <<E\n1\n\n2\n", `"a" <<"1\n\n2"`},
		{"heredoc without a body", "a <<E", `"a"`},
		{"NUL byte", "a\x00b c", `"a\x00b" "c"`},
		{"lone surrogate", "a\\\xed\xa0\x80 \xed\xb0\x80>f", `"a\xed\xa0\x80" "\xed\xb0\x80" >"f"`},
		{"CRLF", "a b\r\nc\r\n", `"a" "b\r" ; "c\r"`},
		{"CRLF heredoc", "a <<E\r\nx\r\nE\r\nb", `"a" "\r" <<"x\r\nE\r\nb"`},
		{"non-ASCII space", "a\u00a0b c\u3000d\x1c", `"a\u00a0b" "c\u3000d\x1c"`},
		{"escaped non-ASCII", "a \\é\"\\é\"", `"a" "éé"`},
	} {
		simples, err := Parse(Word{Text: c.command}, false)
		if got := show(simples); got != c.want || err != nil {
			t.Errorf("%s: Parse(%q)\n got %s, %v\nwant %s", c.name, c.command, got, err, c.want)
		}
	}
}

func TestParseKeywords(t *testing.T) {
	for command, want := range map[string]string{
		"if ! a; then A=1 sudo b; fi":      `[ "if" "!" ] "a" ; [ "then" "A=1" "sudo" ] A="1" "b" ; [ "fi" ]`,
		"function f { a; }":                `[ "function" "f" "{" ] "a" ; [ "}" ]`,
		"coproc N { a; }; coproc b":        `[ "coproc" "N" "{" ] "a" ; [ "}" ] ; [ "coproc" ] "b"`,
		"function":                         `[ "function" ]`,
		"then A=x$(b) c":                   `[ "then" "A=x"* ] A="x"* "c" ; "b"`,
		"for i in 1; do timeout 5 a; done": `"for" "i" "in" "1" ; [ "do" "timeout" "5" ] "a" ; [ "done" ]`,
	} {
		simples, err := Parse(Word{Text: command}, true)
		if got := show(simples); got != want || err != nil {
			t.Errorf("Parse(%q)\n got %s, %v\nwant %s", command, got, err, want)
		}
	}
}

func TestParseExpandedCommand(t *testing.T) {
	simples, err := Parse(Word{"A=1 a $(b) >f", true}, false)
	if got, want := show(simples), `A="1"* "a"* ""* >"f"* ; "b"*`; got != want || err != nil {
		t.Errorf("got %s, %v, want %s", got, err, want)
	}
}

func TestParseDepthLimit(t *testing.T) {
	nested := func(depth int) Word { return Word{Text: strings.Repeat("a $(", depth) + strings.Repeat(")", depth)} }
	if simples, err := Parse(nested(6), false); err != nil || len(simples) != 6 {
		t.Errorf("6 deep: %d commands, %v", len(simples), err)
	}
	if simples, err := Parse(nested(7), false); !errors.Is(err, ErrOutOfTime) || simples != nil {
		t.Errorf("7 deep: %d commands, %v", len(simples), err)
	}
}

func TestParseOneMegabyte(t *testing.T) {
	simples, err := Parse(Word{Text: strings.Repeat("a b;", 1<<18)}, false)
	if err != nil || len(simples) != 1<<18 {
		t.Errorf("%d commands, %v", len(simples), err)
	}
	var names strings.Builder
	for i := range 1 << 17 {
		fmt.Fprintf(&names, "a%d=1 ", i)
	}
	simples, err = Parse(Word{Text: names.String()}, false)
	if err != nil || len(simples) != 1 || len(simples[0].Env) != 1<<17 {
		t.Errorf("%d commands, %v", len(simples), err)
	}
}
