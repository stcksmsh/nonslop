package secret

import (
	"errors"
	"maps"
	"reflect"
	"slices"
	"strconv"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

func soon() time.Time { return time.Now().Add(time.Minute) }

// first returns the first simple command of a command.
func first(t *testing.T, command string) *shell.Simple {
	t.Helper()
	simples, err := shell.Parse(shell.Word{Text: command}, true)
	if err != nil || len(simples) == 0 {
		t.Fatalf("%q: %d commands, %v", command, len(simples), err)
	}
	return simples[0]
}

func TestReaderSecret(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public})
	for command, want := range map[string]string{
		"cat .env": ".env", "cat -- .env": ".env", "cat < .env": ".env", "< .env": ".env", "/bin/cat a .env .envrc": ".env",
		"cat .e*": ".e*", "cat '.n*'": "", "cat .env.example": "", "cat public.pem": "", "rm .env": "", "rm < .env": "",
		"cp .env x": ".env", "cp x .env": "", "cp -t d .env": ".env", "cp --target-directory=d .env": ".env", "cp": "",
		"dd if=.env of=x": ".env", "dd .env of=.env": "", "sed -n 1p .env": ".env", "sed .env x": "",
		"grep x .env": ".env", "grep .env x": "", "grep -e x .env": ".env", "grep -f .env x": ".env", "grep -ex .env": ".env",
		"jq . .env": ".env", "jq --rawfile a .env .": ".env", "jq --arg a .env .": "", "awk -f x .env": ".env",
	} {
		got, err := ReaderSecret(first(t, command), map[string]bool{".n*": true}, base, true, soon())
		if got != want || err != nil {
			t.Errorf("ReaderSecret(%q) = %q, %v, want %q", command, got, err, want)
		}
	}
}

func TestSearchWords(t *testing.T) {
	flag := func(word string) Option { return Option{Word: word} }
	value := func(word, letter, value string) Option { return Option{word, true, letter, true, value} }
	for command, want := range map[string]struct {
		files   []string
		options []Option
	}{
		"grep x a b":                       {[]string{"a", "b"}, nil},
		"grep -rn x -":                     {[]string{"-"}, []Option{flag("-rn")}},
		"grep -nex a -- -b":                {[]string{"a", "-b"}, []Option{value("-nex", "e", "x")}},
		"grep -e":                          {nil, []Option{value("-e", "e", "")}},
		"grep --file=a -fb c":              {[]string{"a", "b", "c"}, []Option{value("--file=a", "f", "a"), value("-fb", "f", "b")}},
		"grep --regexp a b":                {[]string{"b"}, []Option{value("--regexp", "e", "a")}},
		"rg --max-count 1 x a":             {[]string{"a"}, []Option{value("--max-count", "", "1")}},
		"rg --max-count=1 x a":             {[]string{"a"}, []Option{flag("--max-count=1")}},
		"rg --unknown 1 x":                 {[]string{"x"}, []Option{flag("--unknown")}},
		"ag -A 3 x a":                      {[]string{"a"}, []Option{value("-A", "A", "3")}},
		"ag -A x a":                        {[]string{"a"}, []Option{{"-A", true, "A", false, ""}}},
		"ag --context x a":                 {[]string{"a"}, []Option{flag("--context")}},
		"ag --depth 1 x a":                 {[]string{"a"}, []Option{value("--depth", "", "1")}},
		"jq --arg a b . c":                 {[]string{"c"}, nil},
		"/bin/jq --slurpfile a b . c":      {[]string{"b", "c"}, nil},
		"jq --from-file a c --slurpfile x": {[]string{"a", "c"}, []Option{value("--from-file", "f", "a")}},
	} {
		files, options := SearchWords(texts(first(t, command).Argv))
		if !slices.Equal(files, want.files) || !slices.Equal(options, want.options) {
			t.Errorf("SearchWords(%q) = %q, %v", command, files, options)
		}
	}
	if files, options := SearchWords(nil); files != nil || options != nil {
		t.Errorf("no words: %q, %v", files, options)
	}
}

func TestShortFlags(t *testing.T) {
	for arg, want := range map[string]string{"-rn": "rn", "-rex": "r", "--rn": "", "-": "", "rn": "", "-e": ""} {
		if got := ShortFlags(arg, "grep"); got != want {
			t.Errorf("ShortFlags(%q) = %q", arg, got)
		}
	}
}

func TestSubstitutedSecret(t *testing.T) {
	many := strings.Repeat(" a$(b)", 20)
	for command, want := range map[string]string{
		`cat "$(printf .e)nv"`: ".*nv", "cat `a`nv": ".*nv", `cat "$(ls)"`: "", "cat x/$(a).env": "x/.*.env", "cat x/$(a $(b))nv": "x/.*nv",
		"cat .env": "", "rm $(a)nv": "", "cat < .e$(a)": ".e*", "cat .e$(a": "", "cat $(a)/.env": "*/.env", "cat $(a)/": "",
		"cat" + many + " .env": ".env", "cat $(a)nv" + many: ".*nv", "cat $(a)nv" + strings.Repeat(" x$(a)", 8): ".*nv", "cat $(a)d_rsa": "*d_rsa",
	} {
		got, err := SubstitutedSecret([]string{"ls", command}, true, soon())
		if got != want || err != nil {
			t.Errorf("SubstitutedSecret(%q) = %q, %v, want %q", command, got, err, want)
		}
	}
	// the parser gives up on it, and that is not "nothing found"
	if got, err := SubstitutedSecret([]string{"cat $(a) " + strings.Repeat("$(b ", 9)}, true, soon()); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("nested too deeply: %q, %v", got, err)
	}
}

func TestRevisionSecret(t *testing.T) {
	for command, want := range map[string]string{
		"git show HEAD:.env": "HEAD:.env", "git show x:.env.example": "", "git show :/.env": "", "git show -a:.env": "",
		"git show a:b:.env": "a:b:.env", "git show .env": "", "git show a:b.PEM": "", "git diff a:.env": "", "git log": "", "ls": "",
		"git cat-file -p HEAD:a/.env": "HEAD:a/.env", "git cat-file -e HEAD:.env": "", "git cat-file -t a:.env": "",
		"git cat-file -s a:.env": "", "git show -s HEAD:.env": "HEAD:.env",
	} {
		got, err := RevisionSecret(first(t, command).GitCall(), true, soon())
		if got != want || err != nil {
			t.Errorf("RevisionSecret(%q) = %q, %v, want %q", command, got, err, want)
		}
	}
}

func TestQuotedGlobs(t *testing.T) {
	for command, want := range map[string][]string{
		`cat ".e*" '?'`: {".e*", "?"}, "cat .e*": nil, `cat '.e'nv*`: nil, `cat \*a`: {"*a"}, `cat ".e*" .e*`: nil,
		`cat "a" b`: nil, `cat "a* b`: nil, `x --a="b*"`: {"--a=b*"}, `a;"b*"|c`: {"b*"}, "cat '*'#x\ny": {"*"}, "# '*'\n'?'": {"?"},
		`a"*b" *'c'`: {"a*b"}, "a'\"*'": {"a*"}, "a'['": {"a["}, "a'{'": {"a{"},
	} {
		got, err := QuotedGlobs([]string{command}, soon())
		if names := slices.Sorted(maps.Keys(got)); !slices.Equal(names, want) || err != nil {
			t.Errorf("QuotedGlobs(%q) = %q, %v, want %q", command, names, err, want)
		}
	}
	if got, _ := QuotedGlobs([]string{"cat '*'", "cat *"}, soon()); len(got) > 0 {
		t.Errorf("a word that another command does not quote: %v", got)
	}
}

func TestSegments(t *testing.T) {
	for command, want := range map[string]struct {
		segments      [][]string
		reads, script bool
	}{
		"":                              {[][]string{}, true, false},
		"cat a; cat b | wc":             {[][]string{{"cat", "a"}, {"cat", "b"}, {"wc"}}, true, false},
		"cat a; cd b":                   {[][]string{{"cat", "a"}, {"cd", "b"}}, false, false},
		"cat a > b":                     {nil, false, false},
		"cat a 2>&1 >/dev/null <b 2>&-": {[][]string{{"cat", "a"}}, true, false},
		"cat a >& b":                    {nil, false, false},
		"cat $(a)":                      {nil, false, false},
		"cat `a`":                       {nil, false, false},
		"cat <(a)":                      {nil, false, false},
		"cat $'a'":                      {nil, false, false},
		"cat <<'E F'\nE F":              {nil, false, false},
		"cat <<<'E F'":                  {[][]string{{"cat"}}, true, false},
		"cat <<-'E'; cat\nx\nE":         {[][]string{{"cat"}, {"cat"}}, true, false},
		"for f in a b; do cat f; done":  {[][]string{{"for", "f", "in", "a", "b"}, {"do", "cat", "f"}, {"done"}}, true, false},
		"for PATH in a; do cat f; done": {[][]string{{"for", "PATH", "in", "a"}, {"do", "cat", "f"}, {"done"}}, false, false},
		"/bin/cat a":                    {[][]string{{"/bin/cat", "a"}}, false, false},
		"rg --pre=x a":                  {[][]string{{"rg", "--pre=x", "a"}}, false, false},
		"rg --hostname-bin x":           {[][]string{{"rg", "--hostname-bin", "x"}}, false, false},
		"openssl x509 -in a":            {[][]string{{"openssl", "x509", "-in", "a"}}, true, false},
		"openssl x509 -in a --out=b":    {[][]string{{"openssl", "x509", "-in", "a", "--out=b"}}, false, false},
		"openssl x509 -in a -CAkey b":   {[][]string{{"openssl", "x509", "-in", "a", "-CAkey", "b"}}, false, false},
		"openssl x509 a":                {[][]string{{"openssl", "x509", "a"}}, false, false},
		"openssl rsa -in a":             {[][]string{{"openssl", "rsa", "-in", "a"}}, false, false},
		"cd a; /b/python3.12 x.py -o y": {[][]string{{"cd", "a"}, {"/b/python3.12", "x.py", "-o", "y"}}, false, true},
		"python3 - <<E\nE":              {[][]string{{"python3", "-"}}, false, true},
		"python3":                       {[][]string{{"python3"}}, false, true},
		"python3. x.py":                 {[][]string{{"python3.", "x.py"}}, false, false},
		"node -e x a/b":                 {[][]string{{"node", "-e", "x", "a/b"}}, false, true},
		"node -e x -a":                  {[][]string{{"node", "-e", "x", "-a"}}, false, false},
		"node -e x 'a b'":               {[][]string{{"node", "-e", "x", "a b"}}, false, false},
		"node -p":                       {[][]string{{"node", "-p"}}, false, true},
		"python3 -c x ''":               {[][]string{{"python3", "-c", "x", ""}}, false, false},
		"python3 -I x.py":               {[][]string{{"python3", "-I", "x.py"}}, false, false},
		"python3 -Wx.y":                 {[][]string{{"python3", "-Wx.y"}}, false, false},
		"bun run x":                     {[][]string{{"bun", "run", "x"}}, false, false},
		"bash x.sh":                     {[][]string{{"bash", "x.sh"}}, false, false},
		"make":                          {[][]string{{"make"}}, false, false},
		"python3 x.py; python3 y.py":    {[][]string{{"python3", "x.py"}, {"python3", "y.py"}}, false, false},
	} {
		got, err := RawSegments(command, soon())
		if !reflect.DeepEqual(got, want.segments) || err != nil {
			t.Errorf("RawSegments(%q) = %q, %v", command, got, err)
		}
		if reads, script := OnlyReads(got), RunsOneScript(got); reads != want.reads || script != want.script {
			t.Errorf("%q: only reads %v, runs one script %v", command, reads, script)
		}
	}
}

// TestPastDeadline checks that a function out of time says so, and never that it found nothing.
func TestPastDeadline(t *testing.T) {
	past := time.Now().Add(-time.Second)
	folder := t.TempDir()
	simple := first(t, "rg x")
	for name, call := range map[string]func() error{
		"RawSegments":        func() error { _, err := RawSegments("", past); return err },
		"ReaderSecret":       func() error { _, err := ReaderSecret(simple, nil, "", true, past); return err },
		"SubstitutedSecret":  func() error { _, err := SubstitutedSecret([]string{"ls $(a)"}, true, past); return err },
		"SubstitutedSecret0": func() error { _, err := SubstitutedSecret(nil, true, past); return err },
		"RevisionSecret":     func() error { _, err := RevisionSecret(nil, true, past); return err },
		"QuotedGlobs":        func() error { _, err := QuotedGlobs([]string{""}, past); return err },
		"RecursiveSearch":    func() error { _, err := RecursiveSearch(simple, folder, false, past); return err },
		"SearchSkips":        func() error { _, err := SearchSkips(simple, "a", "a", past); return err },
		"SecretsBelow":       func() error { _, err := SecretsBelow(folder, true, past); return err },
		"PipedArgvs":         func() error { _, err := PipedArgvs([]string{""}, past); return err },
		"AssignedSecret":     func() error { _, err := AssignedSecret([]string{"f=a; cat $f"}, "", true, past); return err },
		"AssignedSecret0":    func() error { _, err := AssignedSecret(nil, "", true, past); return err },
		"InterpreterSecret":  func() error { _, err := InterpreterSecret(first(t, "python3 a"), "", "", true, past); return err },
		"InterpreterSecret0": func() error { _, err := InterpreterSecret(simple, "", "", true, past); return err },
		"InterpreterSecret2": func() error { _, err := InterpreterSecret(first(t, "python3 .env"), "", "", true, past); return err },
		"InterpreterSecret1": func() error { _, err := InterpreterSecret(first(t, "python3"), "", "", true, past); return err },
		"HeredocSecret":      func() error { _, err := HeredocSecret([]shell.Heredoc{{Body: "a"}}, false, "", true, past); return err },
		"HeredocSecret0":     func() error { _, err := HeredocSecret(nil, false, "", true, past); return err },
		"WithoutCodeKeys":    func() error { _, err := WithoutCodeKeys("a", "", past); return err },
	} {
		if err := call(); !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s past its deadline returns %v", name, err)
		}
	}
}

// TestDeadlineNeverChangesResult ends the time at many points of one call: it gives the error or its full result.
func TestDeadlineNeverChangesResult(t *testing.T) {
	excludes := slices.Repeat([]shell.Word{{Text: "--exclude=a*b"}}, 2_000)
	excludes[0].Text, excludes[len(excludes)-1].Text = "grep", "--exclude=x"
	substituted := func(command string) func(time.Time) (any, error) {
		return func(end time.Time) (any, error) { return SubstitutedSecret([]string{command}, true, end) }
	}
	for name, call := range map[string]func(time.Time) (any, error){
		"SearchSkips": func(end time.Time) (any, error) {
			return SearchSkips(&shell.Simple{Argv: excludes}, "x", "d/x", end)
		},
		"SearchSkips, nothing left out": func(end time.Time) (any, error) {
			return SearchSkips(&shell.Simple{Argv: excludes}, "y", "d/y", end)
		},
		"SubstitutedSecret, many commands": substituted(strings.Repeat("a b;", 1_000) + "cat $(a)nv"),
		"SubstitutedSecret, many words":    substituted("cat" + strings.Repeat(" a.b", 2_000) + " $(a)nv"),
	} {
		start := time.Now()
		want, err := call(soon())
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		const steps = 50
		step := time.Since(start) / steps
		for i := range steps {
			if got, err := call(time.Now().Add(time.Duration(i) * step)); got != want && err == nil {
				t.Errorf("%s with %d%% of its time is %v, not %v", name, i, got, want)
				break
			}
		}
	}
}

// TestDeadlineOnTheWay checks the loops: each gets so much to do that the time ends inside it.
func TestDeadlineOnTheWay(t *testing.T) {
	names, patterns := make([]string, 200_000), make([]shell.Word, 200_001)
	for i := range names {
		names[i] = "'a*'"
		patterns[i+1].Text = "-ga*b"
	}
	patterns[0].Text = "rg"
	files := &shell.Simple{Argv: slices.Repeat([]shell.Word{{Text: "rg"}}, 200_000)}
	words := slices.Repeat([]shell.Word{{Text: "a.b"}}, 200_000)
	folder := t.TempDir()
	keys := map[string]string{}
	for i := range maxScan {
		keys[strings.Repeat("a", i%100)+strconv.Itoa(i)+".pem"] = ""
	}
	full := grow(t, keys)
	long := &shell.Simple{Argv: toWords([]string{"cat", "{" + strings.Repeat(",", 100_000) + "}" + strings.Repeat("a", 100_000)})}
	for name, call := range map[string]func(time.Time) error{
		"ReaderSecret, one word": func(end time.Time) error { _, err := ReaderSecret(long, nil, "", true, end); return err },
		"SecretsBelow":           func(end time.Time) error { _, err := SecretsBelow(full, true, end); return err },
		"ReaderSecret":           func(end time.Time) error { _, err := ReaderSecret(files, nil, "", true, end); return err },
		"RecursiveSearch":        func(end time.Time) error { _, err := RecursiveSearch(files, folder, false, end); return err },
		"SearchSkips": func(end time.Time) error {
			_, err := SearchSkips(&shell.Simple{Argv: patterns}, "x", "x", end)
			return err
		},
		"RevisionSecret": func(end time.Time) error {
			_, err := RevisionSecret(&shell.Git{Sub: shell.Word{Text: "show"}, Args: words}, true, end)
			return err
		},
		"QuotedGlobs": func(end time.Time) error { _, err := QuotedGlobs(names, end); return err },
		"PipedArgvs":  func(end time.Time) error { _, err := PipedArgvs(names, end); return err },
		"SubstitutedSecret": func(end time.Time) error {
			_, err := SubstitutedSecret([]string{strings.Repeat("$(", 40_000) + strings.Repeat(")", 40_000)}, true, end)
			return err
		},
	} {
		if err := call(time.Now().Add(time.Millisecond)); !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s out of time on the way returns %v", name, err)
		}
	}
}
