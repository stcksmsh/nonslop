package secret

import (
	"fmt"
	"os"
	"reflect"
	"slices"
	"testing"

	"github.com/stcksmsh/nonslop/internal/shell"
)

func TestRecursiveSearch(t *testing.T) {
	cwd := grow(t, map[string]string{"d/a": "", "e/a": "", "file": ""})
	t.Setenv("HOME", cwd+"/d")
	if err := os.Symlink("gone", cwd+"/broken"); err != nil {
		t.Fatal(err)
	}
	here := []string{"."}
	for command, want := range map[string][]string{
		"grep x d": nil, "grep -r x": here, "grep -nR x d": {"d"}, "grep -rn x d e": {"d", "e"}, "egrep -r x file": {},
		"grep -d recurse x d": {"d"}, "grep -d read x d": nil, "grep --directories=recurse x d": {"d"}, "grep --directories recurse x d": {"d"},
		"grep --recursive x": here, "grep --dereference-recursive x": here, "grep -e -r x": nil, "grep -r --version": nil, "cat -r x": nil,
		"rg x": here, "rg -m 1 X": here, "rg x d": {"d"}, "rg x broken": {}, "rg x no/thing": {}, "rg x 'no*'": {}, "rg x nothing": here, "rg x ~": {"~"},
		"rg x < f": nil, "rg x <<E\nE": nil, "grep -r x < f": here, "rg --files": nil, "rg -e --files": here, "ag x": here, "ag -g x": nil, "ag -G x y": here,
	} {
		got, err := RecursiveSearch(first(t, command), cwd, false, soon())
		if err != nil || (got == nil) != (want == nil) || got != nil && !reflect.DeepEqual(got.Tops, want) {
			t.Errorf("RecursiveSearch(%q) = %v, %v, want %q", command, got, err, want)
		}
	}
	for command, want := range map[string]string{"grep -r x": "--exclude={}", "rg x d": "-g '!{}'", "ag x d": "--ignore {}"} {
		if got, err := RecursiveSearch(first(t, command), cwd, command[0] != 'r', soon()); err != nil || got == nil || got.LeaveOut != want {
			t.Errorf("RecursiveSearch(%q) = %v, %v", command, got, err)
		}
	}
	for command, want := range map[string][]string{ // ag's number may be read as the pattern, and then file as the option's
		"ag -A ² file": {"."}, "ag -A ² d": {"d", "."}, "ag -A 2 file x": here, "ag -A 2 x file": {}, "ag -A a² x file": {}, "rg -A ² x file": {},
	} {
		if got, err := RecursiveSearch(first(t, command), cwd, false, soon()); err != nil || got == nil || !slices.Equal(got.Tops, want) {
			t.Errorf("RecursiveSearch(%q) = %v, %v, want %q", command, got, err, want)
		}
	}
	if got, _ := RecursiveSearch(first(t, "rg x"), cwd, true, soon()); got != nil {
		t.Errorf("a piped rg searches %v", got)
	}
}

// judges checks what a judge says of each text.
func judges(t *testing.T, judge func(string) bool, cases map[string]bool) {
	t.Helper()
	for text, want := range cases {
		if got := judge(text); got != want {
			t.Errorf("%q: %v", text, got)
		}
	}
}

func TestReadsIgnored(t *testing.T) {
	judges(t, func(command string) bool { return ReadsIgnored(first(t, command)) }, map[string]bool{
		"grep x": true, "egrep x": true, "rg x": false, "rg -u x": true, "rg -U x": false, "rg --no-ignore x": true, "rg -e --no-ignore": false,
		"rg --no-ignore-vcs x": true, "rg --unrestricted x": true, "ag x": false, "ag -U x": true, "ag -a x": true, "ag -u x": true,
		"ag --skip-vcs-ignores x": true, "ag --all-types x": true,
	})
}

func TestIsTranslation(t *testing.T) {
	judges(t, IsTranslation, map[string]bool{"credentials_en.json": true, "credentials-pt_BR.json": true, "credentials.json": false,
		"credentials_xx.json": false, "credentials_en.json\n": false})
}

func TestSearchSkips(t *testing.T) {
	for command, want := range map[string]bool{
		"grep -r x": false, "grep -r --exclude=.env x": true, "grep -r --exclude .env x": true, "grep -r --exclude='.[!a]nv' x": true,
		"grep -r --exclude='.[^a]nv' x": false, "grep -r --exclude-dir=d x": true, "grep -r --exclude-dir=d/ x": true, "grep -r --exclude-dir=e x": false,
		"grep -r --include='*.py' x": true, "grep -r --include='*.py' --include='.e*' x": false, "grep -r --exclude='d*v' x": true,
		"rg -g '!.env' x": true, "rg -g .env x": false, "rg -g '*.py' x": true, "rg --iglob '!**/.env' x": true, "rg --glob=!.env x": true,
		"rg -g '!*.py' x": false, "rg -t py x": true, "rg --type=py x": true, "ag -t x": false, "ag --ignore .env x": true, "ag --type py x": false,
		"grep -r --exclude='[z-a!-~]*' x": false, "grep -r --include='[z-a]' x": false, "grep -r --exclude='.[e' x": false, "grep -r --exclude='[!- ]env' x": true, "rg --exclude=.env x": false,
		"rg --include='*.py' x": false, "rg --exclude-dir=d x": false,
	} {
		if got, err := SearchSkips(first(t, command), ".env", "d/.env", soon()); got != want || err != nil {
			t.Errorf("SearchSkips(%q) = %v, %v", command, got, err)
		}
	}
	for glob, name := range map[string]string{"*a*b": "xaxab", "a**": "a", "?": "é", "[]]": "]", "[!a]": "!"} {
		one, err := shell.GlobMatches(name, glob, soon())
		longer, longErr := shell.GlobMatches(name+"\n", glob, soon())
		if !one || longer && glob != "a**" || err != nil || longErr != nil {
			t.Errorf("GlobMatches(%q, %q)", name, glob)
		}
	}
}

func TestSecretsBelow(t *testing.T) {
	top := grow(t, map[string]string{".env": "", "b/.env": "", "b/.envrc": "", "a/id_rsa": "", "a/b/.env": "", ".git/.env": "", "c/x.pem": public,
		"shut/.env": "", "z.key": private})
	for link, target := range map[string]string{"b": "link", ".env": "c/.netrc"} {
		if err := os.Symlink(link, top+"/"+target); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.Mkdir(top+"/.npmrc", 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(top+"/shut", 0); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Chmod(top+"/shut", 0o700) }) // so that the folder can be removed
	want := []string{".env", "z.key", "c/.netrc", "b/.env", "b/.envrc", "a/id_rsa"}
	if os.Geteuid() == 0 { // which reads every folder
		want = slices.Insert(want, 2, "shut/.env")
	}
	for i := range want {
		want[i] = top + "/" + want[i]
	}
	got, err := SecretsBelow(top, true, soon())
	if os.Geteuid() == 0 && !slices.Contains(got, top+"/shut/.env") { // a root without its rights
		want = slices.Delete(want, 2, 3)
	}
	if !slices.Equal(got, want) || err != nil {
		t.Errorf("found %q, %v\nwant %q", got, err, want)
	}
	if got, _ = SecretsBelow(top, false, soon()); !slices.Contains(got, top+"/c/x.pem") {
		t.Errorf("a public file passes where none may: %q", got)
	}
	if got, err = SecretsBelow(top+"/none", true, soon()); len(got) > 0 || err != nil {
		t.Errorf("a missing folder: %q, %v", got, err)
	}
	full := map[string]string{"z.key": ""}
	for i := range maxScan - 1 {
		full[fmt.Sprintf("a%04d", i)] = ""
	}
	if got, _ = SecretsBelow(grow(t, full), true, soon()); len(got) != 1 {
		t.Errorf("the last entry that is looked at: %q", got)
	}
	full["b"] = ""
	if got, _ = SecretsBelow(grow(t, full), true, soon()); len(got) != 0 {
		t.Errorf("an entry past the limit: %q", got)
	}
}

func TestPipedArgvs(t *testing.T) {
	for command, want := range map[string][][]string{
		"rg x": {}, "a | rg x": {{"rg", "x"}}, "a |& rg x": {{"rg", "x"}}, "a || rg x": {}, "rg x <<< y": {{"rg", "x"}}, "rg x < f": {},
		"a | (rg x; rg y)": {{"rg", "x"}}, "a | { rg x; }": {{"rg", "x"}}, "a | b { c": {{"b", "{", "c"}}, "{ rg x; }": {}, "a | A=1 B= rg x > f y": {{"rg", "x", "y"}},
		"(a; rg x)": {}, "echo $(a | rg x)": {{"rg", "x"}}, "echo $(echo $(a | b))": {{"b"}}, "a | r'g' x | rg x | rg x": {{"rg", "x"}, {"rg", "x"}, {"rg", "x"}},
		"a | A=1": {}, "a | b (c": {{"b"}},
	} {
		if got, err := PipedArgvs([]string{command}, soon()); !reflect.DeepEqual(got, want) || err != nil {
			t.Errorf("PipedArgvs(%q) = %q, %v, want %q", command, got, err, want)
		}
	}
}
