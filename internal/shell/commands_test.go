package shell

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"testing"
	"time"
)

func later() time.Time { return time.Now().Add(time.Minute) }

func TestCommands(t *testing.T) {
	for _, c := range []struct{ name, command, simples, scripts string }{
		{"empty", "", ``, ``},
		{"behind a keyword", "if a; then git push; fi", `[ "if" ] "a" ; [ "then" ] "git" "push" ; [ "fi" ]`, ``},
		{"runner", "uv run --with x git push", `"uv" "run" "--with" "x" "git" "push" ; "git" "push"`, ``},
		{"runner behind sudo", "sudo npx a >f", `[ "sudo" ] "npx" "a" >"f" ; "a" >"f"`, ``},
		{"runner carries its environment", "A=1 npx env B=2 a", `A="1" "npx" "env" "B=2" "a" ; [ "env" "B=2" ] A="1" B="2" "a"`, ``},
		{"unknown option is read both ways", "npx -z a b", `"npx" "-z" "a" "b" ; "a" "b" ; "b"`, ``},
		{"option with its value attached", "npx --z=a b", `"npx" "--z=a" "b" ; "b"`, ``},
		{"end of options", "uv run -- -a b", `"uv" "run" "--" "-a" "b" ; "-a" "b"`, ``},
		{"subcommand named twice", "npm exec exec a", `"npm" "exec" "exec" "a" ; [ "exec" ] "a" ; "a"`, ``},
		{"npx -c", "npx -c 'a; b'", `"npx" "-c" "a; b" ; "a; b" ; "sh" "-c" "a; b" ; "a" ; "b"`, ``},
		{"--call=", "npx --call='a b'", `"npx" "--call=a b" ; "sh" "-c" "a b" ; "a" "b"`, ``},
		{"runner in a runner", "npx pnpm dlx a", `"npx" "pnpm" "dlx" "a" ; "pnpm" "dlx" "a" ; "a"`, ``},
		{"substitutions of a heredoc", "cat <<E\n'$(a)' `b`\nE", `"cat" <<"'$(a)' ` + "`b`" + `" ; "a" ; "b"`, `"a" "b"`},
		{"quoted heredoc", "cat <<'E'\n$(a)\nE", `"cat" <<"$(a)"`, ``},
		{"heredoc of a shell", "bash <<'E'\na\nE", `"bash" <<"a" ; "a"`, `"a"`},
		{"heredoc beside a shell", "bash b.sh; cat <<'E'\na\nE", `"bash" "b.sh" ; "cat" <<"a"`, ``},
		{"heredoc of a file that a shell runs", "cat >x.sh <<'E'; bash x.sh\na\nE", `"cat" >"x.sh" <<"a" ; "bash" "x.sh" ; "a"`, `"a"`},
		{"heredoc of a file under a glob", "cat >x.sh <<'E'; . *.sh\na\nE", `"cat" >"x.sh" <<"a" ; "." "*.sh"`, ``},
		{"heredoc in a pipe to a shell", "cat <<'E' | sh\na\nE", `"cat" <<"a" ; "sh" ; "a"`, `"a"`},
	} {
		found, err := Commands(c.command, later())
		if got := show(found.Simples); got != c.simples || err != nil {
			t.Errorf("%s: Commands(%q)\n got %s, %v\nwant %s", c.name, c.command, got, err, c.simples)
		}
		if got := quoted(found.Scripts); got != c.scripts {
			t.Errorf("%s: scripts of %q: got %s, want %s", c.name, c.command, got, c.scripts)
		}
	}
}

func quoted(texts []string) string {
	return strings.Trim(fmt.Sprintf("%q", texts), "[]")
}

func TestHeredocs(t *testing.T) {
	for _, c := range []struct {
		name, command string
		want          []Heredoc
	}{
		{"none", "a <<<b", nil},
		{"plain", "a <<E\nb\nE\nc", []Heredoc{{"b", false}}},
		{"empty body", "a <<E\nE", []Heredoc{{"", false}}},
		{"no end", "a <<E\nb\n", []Heredoc{{"b\n", false}}},
		{"tabs", "a <<-E\n\tb\n\t\tE\nc", []Heredoc{{"\tb", false}}},
		{"quoted", "a <<'E' <<\"F\" <<\\G\nb\nE\nc\nF\nd\nG", []Heredoc{{"b", true}, {"c", true}, {"d", true}}},
		{"half quoted", "a <<E'F'\nb\nEF\nc", []Heredoc{{"b\nEF\nc", false}}},
		{"two backslashes", "a <<\\\\E\nb\nE\nc", []Heredoc{{"b\nE\nc", false}}},
		{"empty delimiter", "a <<''\nb\n\nc", []Heredoc{{"b\n\nc", false}}},
		{"in quotes and in a comment", "a '<<E' # <<E\nb", nil},
		{"in a substitution", "a \"$(cat <<E\nb\nE\n)\"", []Heredoc{{"b", false}}},
		{"CRLF", "a <<E\r\nb\r\nE\r\nc", []Heredoc{{"b\r\nE\r\nc", false}}},
	} {
		got, err := Heredocs(c.command, later())
		if !slices.Equal(got, c.want) || err != nil {
			t.Errorf("%s: Heredocs(%q) = %+v, %v, want %+v", c.name, c.command, got, err, c.want)
		}
	}
}

func TestCommandsLimits(t *testing.T) {
	nested := func(n int) string { return strings.Repeat("a $(", n) + "b <<E" + strings.Repeat(")", n) }
	runners := func(n int) string { return strings.Repeat("npx ", n) + "a" }
	options := func(n int) string { return "npx " + strings.Repeat("-z ", n) + "a" }
	scripts := func(n int) string { // a heredoc for a shell in a heredoc for a shell ...
		text := "a"
		for i := range n {
			text = fmt.Sprintf("sh <<E%d\n%s\nE%d", i, text, i)
		}
		return text
	}
	for name, c := range map[string]struct {
		command func(int) string
		limit   int
	}{"runners": {runners, 3}, "options": {options, 16}, "scripts": {scripts, 3}} {
		if _, err := Commands(c.command(c.limit), later()); err != nil {
			t.Errorf("%d %s: %v", c.limit, name, err)
		}
		if found, err := Commands(c.command(c.limit+1), later()); !errors.Is(err, ErrOutOfTime) || found.Simples != nil {
			t.Errorf("%d %s: %d commands, %v", c.limit+1, name, len(found.Simples), err)
		}
	}
	if docs, err := Heredocs(nested(7), later()); err != nil || len(docs) != 1 {
		t.Errorf("a heredoc 7 deep: %+v, %v", docs, err)
	}
	if _, err := Heredocs(nested(8), later()); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("a heredoc 8 deep: %v", err)
	}
	passed := time.Now().Add(-time.Second)
	if _, err := Commands("a", passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("Commands past the deadline: %v", err)
	}
	if _, err := Heredocs("a <<E", passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("Heredocs past the deadline: %v", err)
	}
	if _, err := UsedAgain(Word{Text: "a"}, nil, []*Simple{{}}, passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("UsedAgain past the deadline: %v", err)
	}
	if _, err := substitutions("$(a)", passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("substitutions past the deadline: %v", err)
	}
	simples, _ := Parse(Word{Text: "a -x"}, true)
	if _, err := simples[0].takesText(simples, passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("takesText past the deadline: %v", err)
	}
	if _, err := GlobMatches("ab", "*a", passed); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("GlobMatches past the deadline: %v", err)
	}
}

// TestCommandsOneMegabyte shows that no input takes Commands long: it is read, or given up, within 1.5 s of
// the deadline, which a loaded machine keeps too. Without one of the checks of the deadline, some take far longer.
func TestCommandsOneMegabyte(t *testing.T) {
	const size = 1 << 20
	repeat := func(text string) string { return strings.Repeat(text, size/len(text)) }
	for name, command := range map[string]string{
		"words":                       repeat("abcdefg "),
		"commands":                    repeat("git commit -m x;"),
		"a heredoc":                   "cat <<E\n" + repeat("line\n"),
		"heredocs":                    repeat("a <<E\nb\nE\n"),
		"heredocs of a shell":         repeat("sh <<E\nb\nE\n"),
		"heredocs on one line":        repeat("a <<E "),
		"<<":                          repeat("<<"),
		"<< apart":                    repeat("<< "),
		"<< in quotes":                "'" + repeat("<<E "),
		"<< in substitutions":         strings.Repeat("$(", 7) + repeat("<<E "),
		"runners":                     repeat("npx "),
		"runners with options":        repeat("npx -p x "),
		"one subcommand":              "npm " + repeat("exec "),
		"scripts of one subcommand":   "npm " + repeat("exec -c "),
		"--call= of one subcommand":   "npm " + repeat("exec --call=a "),
		"runner commands":             repeat("npx a;"),
		"options of one subcommand":   "npm " + repeat("exec -p "),
		"reads of one runner":         "npx " + strings.Repeat("--call=a ", size/18) + strings.Repeat("<x ", size/6),
		"$(":                          repeat("$("),
		"$( in a heredoc":             "cat <<E\n" + repeat("$("),
		"backticks in a heredoc":      "cat <<E\n" + repeat("`"),
		"evals":                       repeat("eval "),
		"assignments behind a runner": repeat("A=1 ") + "npx a",
		"files for a shell":           "sh a; cat <<'E' " + repeat("x "),
		"files, each used by others":  "sh a; " + repeat("cat >x1 <<'E';"),
		// a longer one ends in Heredocs, before the options are read
		"options beside heredocs": "sh a; a " + strings.Repeat("- ", 6000) + strings.Repeat("<<E ", 700) + "\nE\n",
		"globs":                   "sh a; cat >" + strings.Repeat("a", size/2) + "b <<'E'; b " + strings.Repeat("*a", size/4) + "c\nx\nE",
	} {
		start := time.Now()
		_, err := Commands(command, start.Add(time.Second/2))
		took := time.Since(start)
		t.Logf("%-28s %v %v", name, took.Round(time.Millisecond), err)
		if took > 2*time.Second || err != nil && !errors.Is(err, ErrOutOfTime) {
			t.Errorf("%s: %v, %v", name, took, err)
		}
	}
}

func TestGitCall(t *testing.T) {
	for command, want := range map[string]string{
		"a":                                     "none",
		"git":                                   "none",
		"git -C":                                "none",
		"git --git-dir x":                       "none",
		"/usr/bin/git push -f":                  `push ["-f"] [] ""`,
		"git -C a -C b status":                  `status [] [] "a/b"`,
		"git -C a/ -C /b -C '' status":          `status [] [] "/b"`,
		"git -c Core.X=Y -cA.B=c=D --bare push": `push [] ["core.x=Y" "a.b=c=D"] ""`,
		"git -c a push":                         `push [] ["a="] ""`,
		"git --git-dir x --work-tree=y log":     `log [] [] ""`,
	} {
		simples, _ := Parse(Word{Text: command}, false)
		got := "none"
		if call := simples[0].GitCall(); call != nil {
			args := []string{}
			for _, arg := range call.Args {
				args = append(args, arg.Text)
			}
			got = fmt.Sprintf("%s %q %q %q", call.Sub.Text, args, call.Config, call.Directory.Text)
		}
		if got != want {
			t.Errorf("GitCall of %q: got %s, want %s", command, got, want)
		}
	}
}

func TestOptions(t *testing.T) {
	for args, want := range map[string]string{
		"":                       `map[] [] []`,
		"-ab c":                  `map[a:true b:true] [] [c]`,
		"-am b c":                `map[a:true] [] [c]`,
		"-mab c":                 `map[] [] [c]`,
		"-é -":                   `map[é:true] [] [-]`,
		"--all --message=a b":    `map[] [--all --message] [b]`,
		"--message a b":          `map[] [--message] [b]`,
		"--mes a b":              `map[] [--mes] [b]`,
		"-a -- -b --message c -": `map[a:true] [] [-b --message c -]`,
		"-m":                     `map[] [] []`,
	} {
		var words []Word
		for _, text := range strings.Fields(args) {
			words = append(words, Word{Text: text})
		}
		shorts, longs, positional := Options(words, "m", "--message")
		texts := []string{}
		for _, word := range positional {
			texts = append(texts, word.Text)
		}
		if got := fmt.Sprint(shorts, " ", longs, " ", texts); got != want {
			t.Errorf("Options(%q) = %s, want %s", args, got, want)
		}
	}
	for name, want := range map[string]bool{"--f": false, "--fo": true, "--force": true, "--forced": false, "--all": false} {
		if got := HasLong([]string{"--x", name}, "--force", 4); got != want {
			t.Errorf("HasLong(%q) = %v, want %v", name, got, want)
		}
	}
}

func TestUsedAgain(t *testing.T) {
	for command, want := range map[string]bool{
		"a >f; b":          false,
		"a >f; b f":        true,
		"a >d/../f; b <f":  true,
		"a >d/f; b d":      true,
		"a >f; b $(c)":     true,
		"a >x.sh; b *.sh":  true,
		"a >x.sh; b [!x]*": false,
		"a >x.sh; b [x-":   false,
		"a >x.sh; echo *":  false,
		"a >f; xargs b":    true,
		"a >/dev/null; b":  false,
		"a >/dev/stderr;b": true,
		"a >$(f); b":       true,
	} {
		simples, _ := Parse(Word{Text: command}, true)
		got, err := UsedAgain(simples[0].Writes[0], simples[0], simples, later())
		if got != want || err != nil {
			t.Errorf("UsedAgain in %q: got %v, %v, want %v", command, got, err, want)
		}
	}
}
