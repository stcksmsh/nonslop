package secret

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

// numbered returns count words that no variable test takes for a secret.
func numbered(count int) string {
	words := make([]string, count)
	for i := range words {
		words[i] = fmt.Sprintf("w%d", i)
	}
	return strings.Join(words, " ")
}

// checkTable runs call on each text of a table and compares what it finds.
func checkTable(t *testing.T, table map[string]string, call func(text string) (string, error)) {
	t.Helper()
	for text, want := range table {
		if got, err := call(text); got != want || err != nil {
			t.Errorf("%.80q: %q, %v, want %q", text, got, err, want)
		}
	}
}

func TestAssignedSecret(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public, "private.pem": private, "d.key": private})
	checkTable(t, map[string]string{
		"": "", "f=.env; cat $f": ".env", `f=.env; cat "$f"`: ".env", "f=.env; cat ${f}": ".env", "f=.env; cat ${f:-x}": "", "f=.env; cat ${f": "",
		"export f=.env; cat $f": ".env", "/bin/declare f=.env; cat $f": ".env", "export 1f=.env; cat $1f": "", "echo f=.env; cat $f": "",
		"f=.env; g=$f; cat $g": ".env", "f=.env; export g=$f; cat $g": ".env", "f=.e; cat ${f}nv": ".env", "f=.e; cat $fnv": "", "cat $f; f=.env": "",
		"f=.env; f=a; cat $f": "", "f=a; f=.env; cat $f": ".env", "f=.env cat $f": "", "read f; cat $f": "", "IFS=; cat $IFS": "", "f=; cat .env$f": ".env",
		"f=.env; cat < $f": ".env", "f=.env; cat > $f": "", "f=.env; echo $f": "", "f=.e; g=nv; cat $f$g": ".env", "f=.env; cat $$f": "", "f=.env; cat $$/$f": "$$/.env", "f=.env; cat x $ ${} $f": ".env",
		"cat .env": "", "f=a; cat .env": "", "f=a; cat .env $f": ".env", "f='.e*'; cat \"$f\"": ".e*", "f=é; cat $f.pem": "é.pem", "é=.env; cat $é": "", "f=.env; cat $fé": "", "f=.env\r\ncat $f\x00": "",
		"f=HEAD; git show $f:.env": "HEAD:.env", "f=d.key; python3 -c $f": "d.key", "f=.env; zsh $f": ".env", "f=.env; ksh $f": "", "p=python3; $p x .env": ".env",
		"f=public.pem; cat $f": "", "f=private.pem; cat $f": "private.pem", "f=.env; (cat $f)": ".env",
		"f=a.pem; python3 x.py $f": "", "f=a; ~/.ssh/python3 $f": "", "f=~/.ssh/; cat $fé": "", "typeset f=.env; cat $f": ".env", "local f=.env; cat $f": ".env", "readonly f=.env; cat $f": ".env",
	}, func(command string) (string, error) {
		return AssignedSecret([]string{"ls", command}, base, true, soon())
	})
	if got, err := AssignedSecret([]string{"f=.env", "cat $f"}, base, true, soon()); got != "" || err != nil {
		t.Errorf("a variable of another command: %q, %v", got, err)
	}
	for _, command := range []string{"f=public.pem; cat $f", "f=public.pem; python3 $f"} {
		if got, _ := AssignedSecret([]string{command}, base, false, soon()); got != "public.pem" {
			t.Errorf("%s: a public file passes where none may: %q", command, got)
		}
	}
	if got, err := AssignedSecret([]string{"cat $(a) " + strings.Repeat("$(b ", 9)}, base, true, soon()); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("nested too deeply: %q, %v", got, err)
	}
}

// TestVariablesOutOfTime checks each step that fills in variables, with no time and with no bytes left.
func TestVariablesOutOfTime(t *testing.T) {
	for _, command := range []string{"f=a", "f=a$w", "export f=a", "for f in a", "for f in $v", "cat $v"} {
		for _, set := range []variables{{deadline: time.Now().Add(-time.Second)}, {deadline: soon(), filled: maxFilled}} {
			set.values = map[string][]string{"v": {"a"}}
			if got, err := set.read(first(t, command), "", true); !errors.Is(err, shell.ErrOutOfTime) {
				t.Errorf("%s: %q, %v", command, got, err)
			}
		}
	}
	// the variable is filled in before the deadline, and its value is judged past it
	long := variables{values: map[string][]string{"v": {"{" + strings.Repeat(",", 100_000) + "}" + strings.Repeat("a", 100_000)}}, deadline: time.Now().Add(20 * time.Millisecond)}
	if got, err := long.read(first(t, "cat $v"), "", true); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("a long value: %q, %v", got, err)
	}
	set := variables{values: map[string][]string{}, deadline: soon(), filled: maxFilled}
	if err := set.loop("f", []string{"a"}, ""); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("a loop: %v", err)
	}
}

func TestLoops(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public})
	t.Setenv("HOME", base)
	many := numbered(maxBraces - 1)
	for command, want := range map[string]string{
		"f=.env; for f in; do cat $f; done": "", "for f in a .env; do g=$f; cat $g; done": ".env", "for f in ''; do cat .env$f; done": "", "for f in *; do cat $f.env; done": "",
		"for f in $(ls) " + many + " .env; do cat $f; done": ".env", "for f in $g " + many + " .env; do cat $f; done": ".env",
		"for f in .env a; do cat $f; done": ".env", "for f in a .env; do cat $f; done": ".env", "for f in a b; do cat $f; done": "", "for f in; do cat $f; done": "",
		"for f in *; do cat $f; done": "", "for f in .e*; do cat $f; done": "", "for f in $(ls); do cat $f; done": "", "for f in $(ls) .env; do cat $f; done": ".env",
		"for f in {a,.env}; do cat $f; done": ".env", "for f in {a,*} .env; do cat $f; done": ".env", "for f in '' .env; do cat x$f; done": "", "for f in .env; do echo $f; done": "",
		"for f in .e; do for g in nv; do cat $f$g; done; done": ".env", "g=.env; for f in $g; do cat $f; done": ".env", "f=.env; for f in *; do cat $f; done": "",
		"for é in x.pem; do cat ${é}; done":    "x.pem",
		"for f in public.pem; do cat $f; done": "", "for f in ~/public.pem; do cat $f; done": "", "for f in other.pem; do cat $f; done": "other.pem",
		"for f on .env; do cat $f; done": "", "x for f in .env; do cat $f; done": "", "/bin/for f in .env; do cat $f; done": "",
		"for f in " + many + " .env; do cat $f; done": ".env", "for f in " + many + " a .env; do cat $f; done": "", "for f in * " + many + " .env; do cat $f; done": ".env",
		// the last variable varies fastest, and only the first maxBraces readings count
		"for f in " + many + "; do for g in a .env; do cat $f $g; done; done": ".env", "for f in " + many + "; do for g in a .env; do cat $g $f; done; done": ".env", "for f in " + many + " z; do for g in a .env; do cat $g $f; done; done": "",
	} {
		if got, err := AssignedSecret([]string{command}, base, true, soon()); got != want || err != nil {
			t.Errorf("AssignedSecret(%.80q) = %q, %v, want %q", command, got, err, want)
		}
	}
	for _, name := range []string{"public.pem", "~/public.pem"} { // a loop takes no public file, also where none passes
		if got, err := AssignedSecret([]string{"for f in " + name + "; do cat $f; done"}, base, false, soon()); got != "" || err != nil {
			t.Errorf("a loop over %s: %q, %v", name, got, err)
		}
	}
	t.Chdir(base)
	if got, _ := AssignedSecret([]string{"for f in public.pem; do cat $f; done"}, "", true, soon()); got != "public.pem" {
		t.Errorf("a relative name without a base was looked up: %q", got)
	}
}

func TestReadings(t *testing.T) {
	set := variables{values: map[string][]string{"a": {"1", "2"}, "b": {"3", "4"}}, deadline: soon()}
	var got []string
	if err := set.readings([]string{"$a${b}", "$c$a"}, func(read []string) bool {
		got = append(got, strings.Join(read, " "))
		return len(got) < 3
	}); err != nil || !slices.Equal(got, []string{"13 $c1", "14 $c1", "23 $c2"}) {
		t.Errorf("readings: %q, %v", got, err)
	}
}

func TestInterpreterSecret(t *testing.T) {
	base, home := grow(t, map[string]string{"d.key": private, "public.pem": public, "private.pem": private, "s/x.pem": private, "a b.pem": private}), grow(t, map[string]string{"h.pem": private})
	t.Setenv("HOME", home)
	checkTable(t, map[string]string{
		"python3 'a b.pem'":       "", // no name with a space is judged, as in Python
		"python3 x.py -o ~/h.pem": "~/h.pem", "python3 x.py -o ~/i.pem": "", "~/.ssh/python3 a": "",
		"python3 x.py .env": ".env", "python3 .env": ".env", "python3 x.py a": "", "cat .env": "", "python3": "", "vim .env": "",
		`python3 -c "open('.env')"`: ".env", `node -e 'read(".env")'`: ".env", "node -e 'read(`.env`)'": ".env", "python3 -c 'a|.env'": ".env", "python3 -c 'a\u00a0.env'": ".env", "python3 -c 'a\x1c.env'": ".env",
		"python3 -c 'd.key'": "d.key", "python3 -c 'e.key'": "", "python3 -c \"'e.key'\"": "e.key", "python3 -e \"'e.key'\"": "e.key",
		"python3 x.py -out a.pem": "", "python3 x.py -o a.pem": "", "python3 x.py --out a.pem": "", "python3 x.py --output a.pem": "", "python3 x.py -o s/a.pem": "",
		"python3 x.py -o private.pem": "private.pem", "python3 x.py s/a.pem": "s/a.pem", "python3 x.py -e s/a.pem": "s/a.pem", "python3 x.py s/x.pem": "s/x.pem", "python3 x.py -o 's/a.pem;b'": "s/a.pem", "python3 x.py a.pem": "", "python3 x.py public.pem": "", "python3 x.py private.pem": "private.pem",
		"sh .env": ".env", "bash .env": ".env", "zsh .env": ".env", "dash .env": ".env", "fish .env": ".env", "ksh .env": ".env", "busybox sh .env": ".env", "busybox cat .env": "",
		"python3 .e*": "", "python3 \"'.e*'\"": "", "python3 \"a''.env\"": ".env", "python3 \"'.env\"": ".env",
	}, func(command string) (string, error) {
		return InterpreterSecret(first(t, command), base, base, true, soon())
	})
	if got, _ := InterpreterSecret(first(t, "python3 x.py -o public.pem"), base, base, false, soon()); got != "public.pem" {
		t.Errorf("a public file that is written to passes where none may: %q", got)
	}
}

// TestInterpreterSecretWithoutFolder checks that a name may be a file without a known folder, but a field in code is still one.
// Its last check is of a known folder where no public file may pass, which reads a public file as a missing one.
func TestInterpreterSecretWithoutFolder(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public})
	for command, want := range map[string]string{"python3 x.py a.pem": "a.pem", "python3 x.py -o a.pem": "a.pem", "python3 -c e.key": "", "python3.12 -c e.key": "", "node -e e.key": "",
		"deno -e e.key": "", "bun -e e.key": "", "node -c e.key": "e.key", "python3 -e e.key": "e.key", "ruby -e e.key": "e.key", "ruby '' e.key": "e.key", "python3 x e.key": "e.key"} {
		if got, err := InterpreterSecret(first(t, command), base, "", true, soon()); got != want || err != nil {
			t.Errorf("InterpreterSecret(%q) without a folder = %q, %v, want %q", command, got, err, want)
		}
	}
	if got, _ := InterpreterSecret(first(t, "python3 public.pem"), base, base, false, soon()); got != "public.pem" {
		t.Errorf("a public file passes where none may: %q", got)
	}
}

func TestWithoutCodeKeys(t *testing.T) {
	here := grow(t, map[string]string{"q.key": ""})
	cases := map[string]string{
		"": "", "d.key": "d", "'d.key'": "'d.key'", "q.key": "q.key", "foo.key": "foo.key", "D.key": "D.key", "é.key": "é.key", ".key": ".key", "1.key": "1.key",
		"self.keys": "self.keys", "self.key2": "self.key2", "self.key.x": "self.key.x", "self.key/x": "self.key/x", "self.key-x": "self.key-x", "self.key(": "self(", "self.key'x'": "self.key'x'",
		"x.self.key": "x.self.key", "/self.key": "/self.key", "~self.key": "~self.key", "-self.key": "-self.key", "(self.key": "(self", "éself.key": "éself.key", "'x'self.key": "'x'self.key", "'self.key": "'self.key",
		"a.key b.key 'c.key' d.key": "a b 'c.key' d", "a.key.key": "a.key.key", "a.keya.key": "a.keya.key", "a\n.key": "a\n.key",
	}
	for _, holder := range keyHolders {
		cases[holder+".key"], cases["x"+holder+".key"] = holder, "x"+holder+".key"
	}
	for code, want := range cases {
		if got, err := WithoutCodeKeys(code, here, soon()); got != want || err != nil {
			t.Errorf("WithoutCodeKeys(%q) = %q, %v, want %q", code, got, err, want)
		}
	}
}

func TestStringSpans(t *testing.T) {
	for code, want := range map[string][]string{
		"": nil, "a": nil, `'a' "b" c`: {"a", "b"}, "'a\n'b'": {"b"}, "`a\nb`": {"a\nb"}, "`a": nil, "'''a\n'b' '''": {"a\n'b' "}, `"""a"""'b'`: {"a", "b"}, "'''a": nil, "'''a'": {"a"}, "'''a\n'b'": {"b"}, "```a`": {"", "a"},
		`'a\'b'`: {`a\'b`}, `'a\\'b'`: {`a\\`}, `'a\`: nil, "'a\\\nb'": {"a\\\nb"}, `"a 'b'`: {"b"}, `'a\'b' "c`: {`a\'b`}, "'a\\'b\n'c'": {"c"}, "''''''": {""}, "''": {""}, `"it's" 'b'`: {"it's", "b"},
	} {
		var got []string
		for _, span := range stringSpans(code) {
			got = append(got, code[span[0]:span[1]])
		}
		if !slices.Equal(got, want) {
			t.Errorf("stringSpans(%q) = %q, want %q", code, got, want)
		}
	}
}

func TestHeredocSecret(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public, "private.pem": private})
	checkTable(t, map[string]string{
		"": "", "open('.env')": ".env", "# it's\nopen('.env')": ".env", "x = 'abc\ny = '.env'": ".env", "'''.env'''": ".env", "`.env`": ".env", "a\n.env\r\nb": ".env",
		"'a.pem'": "a.pem", "# it's\nopen('a.pem')": "a.pem", "# it's\nopen('private.pem')": "private.pem", "x = 'abc\ny = 'a.pem'": "a.pem", "'''a\na.pem'''": "a.pem", "`a\na.pem`": "a.pem",
		"a.pem": "", "x\na.pem\ny": "", "public.pem": "", "'public.pem'": "", "private.pem": "private.pem", "d/x.pem": "d/x.pem", ".env.example": "", "-o\n'a.pem'": "a.pem",
	}, func(body string) (string, error) {
		return HeredocSecret([]shell.Heredoc{{Body: "a"}, {Body: body, Quoted: true}}, false, base, true, soon())
	})
	for doc, want := range map[shell.Heredoc]string{
		{Body: ".env $(a)"}: ".env", {Body: ".env `a`"}: ".env", {Body: ".env"}: "", {Body: ".env $(a)", Quoted: true}: "", {Body: ".env $ (a)"}: "",
	} {
		if got, err := HeredocSecret([]shell.Heredoc{doc}, true, base, true, soon()); got != want || err != nil {
			t.Errorf("HeredocSecret(%+v) of text = %q, %v, want %q", doc, got, err, want)
		}
	}
	if got, _ := HeredocSecret([]shell.Heredoc{{Body: "'public.pem'"}}, false, base, false, soon()); got != "public.pem" {
		t.Errorf("a public file passes where none may: %q", got)
	}
}

func TestBracesOutOfTime(t *testing.T) {
	word := strings.Repeat("{", 4_000_000) + strings.Repeat("{a,b}", 300)
	for name, call := range map[string]func(end time.Time) error{
		"names": func(end time.Time) error { _, err := namesSecret(word, "", true, end); return err },
		"loop": func(end time.Time) error {
			return (&variables{values: map[string][]string{}, deadline: end}).loop("f", []string{word}, "")
		},
	} {
		end := time.Now().Add(200 * time.Millisecond)
		if err := call(end); !errors.Is(err, shell.ErrOutOfTime) || time.Since(end) > time.Second {
			t.Errorf("%s: %v, %v past the deadline", name, err, time.Since(end))
		}
	}
}

// TestLongInput checks that no long word, command or body keeps a call running past its deadline, and that a call which
// runs out of time says so.
// All steps together take many seconds here, and none of them gives a name.
func TestLongInput(t *testing.T) {
	const size = 200_000
	base := t.TempDir()
	some := func(text string) string { return strings.Repeat(text, size/len(text)) }
	groups := strings.Repeat("{a,b}", 4000) // these words are expanded many times before they give a first name
	braces := []string{strings.Repeat("{", 180_000) + groups, strings.Repeat("{,", 90_000) + groups, strings.Repeat("{a,", 50_000) + strings.Repeat("}", 50_000)}
	commands := map[string]string{
		"open braces": "cat " + strings.Repeat("{", 120_000) + "/x", "closed braces": "cat " + some("{") + some("}"), "commas and a tail": "cat {" + some(",") + "}" + some("a"),
		"groups": "cat " + some("{a,b}"), "commas in groups": "cat " + some("{a,b}") + "{" + some(",") + "}", "nested": "cat $(a) " + strings.Repeat("$(b ", 9), "quotes": "cat " + some("'"), "odd quotes": "cat " + some("'") + "'",
		"double quotes": "cat " + some(`"`), "backticks": "cat " + some("`"), "doubled": "a=x; " + strings.Repeat("a=$a$a; ", 20_000) + "cat $a", "variables": "a=.; cat " + some("$a"), "names": "a=.; cat $a" + some("${a"),
		"reads": "a=.; cat" + some(" $a"), "loop": "for f in" + some(" a.pem") + "; do cat $f; done", "loop of braces": "for f in {" + some(",") + "}" + some("a") + "; do cat $f; done", "loops": some("for f in a b; do cat $f; done; "),
		"braces before groups": "cat " + braces[0], "loop of braces before groups": "for f in " + braces[0] + "; do cat $f; done",
		"commas before groups": "cat " + braces[1], "loop of commas before groups": "for f in " + braces[1] + "; do cat $f; done",
		"deep groups": "cat " + braces[2], "loop of deep groups": "for f in " + braces[2] + "; do cat $f; done",
		"globs": "cat " + some("?*") + "a", "substitutions": "cat " + some("$(a)"), "marks": "cat" + some(" $(a)b"), "slashes": "a=x; cat " + some("/") + "$a",
	}
	bodies := map[string]string{
		"quotes": some("'"), "double quotes": some(`"`), "mixed quotes": some(`'"`), "backticks": some("`"), "escapes": some(`\'`), "unterminated": some("'a\n"), "escaped quotes": some(`"\"`) + "\n", "keys": some("a.key "), "joined keys": some(".key"),
		"files": some("a/b.env.example "), "names": some("x.pem "), "1 MB": strings.Repeat("x = 'a.pem.pub'  # it's\n", 42_000), "a long word": some("a") + ".pem", "quoted words": some("'a.pem' "), "spaces": some(" "),
	}
	check := func(name string, call func(end time.Time) (string, error)) {
		t.Helper()
		const allowed = 100 * time.Millisecond
		start := time.Now()
		got, err := call(start.Add(allowed))
		if took := time.Since(start); took > allowed+time.Second {
			t.Errorf("%s: %v past its deadline", name, took-allowed)
		} else if took > allowed+100*time.Millisecond && got == "" && !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s: nothing found after %v, %v", name, took, err)
		}
	}
	for name, command := range commands {
		check("AssignedSecret, "+name, func(end time.Time) (string, error) { return AssignedSecret([]string{command}, base, true, end) })
		check("SubstitutedSecret, "+name, func(end time.Time) (string, error) { return SubstitutedSecret([]string{command}, true, end) })
		word := strings.TrimPrefix(command, "cat ")
		simple := &shell.Simple{Argv: toWords([]string{"cat", word})}
		check("ReaderSecret, "+name, func(end time.Time) (string, error) { return ReaderSecret(simple, nil, base, true, end) })
	}
	for name, body := range bodies {
		check("HeredocSecret, "+name, func(end time.Time) (string, error) {
			return HeredocSecret([]shell.Heredoc{{Body: body}}, false, base, true, end)
		})
		check("WithoutCodeKeys, "+name, func(end time.Time) (string, error) { _, err := WithoutCodeKeys(body, base, end); return "-", err })
		check("InterpreterSecret, "+name, func(end time.Time) (string, error) {
			return InterpreterSecret(&shell.Simple{Argv: toWords([]string{"python3", "-c", body})}, base, base, true, end)
		})
	}
	// enough time, but too many bytes
	if got, err := AssignedSecret([]string{commands["doubled"]}, base, true, soon()); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("a doubled variable: %.20q, %v", got, err)
	}
}
