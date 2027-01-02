package machine

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

func TestKind(t *testing.T) {
	for want, commands := range map[string][]string{
		"gradle": {"./gradlew test", "gradle", "/opt/gradle/bin/gradle build", "timeout 600 ./gradlew test", "A=1 gradle", "command ./gradlew test",
			"./gradlew --version build", "xargs ./gradlew tasks", "gradle $T"},
		"default": {"mvn package", "xargs -n 1 mvn dependency:tree", "mvn tasks"},
		"cargo":   {"cargo test", "env FOO=1 cargo test", "cargo +nightly test", "cargo --config k=v run", "cargo -C sub nextest run"},
		"": {"", "A=1", "git status", "nonslop heavy -- ./gradlew test", "command -v gradle", "command -pV ./gradlew", "./gradlew --stop",
			"cargo", "cargo fmt", "cargo --explain test", "cargo --config", "gradle tasks", "mvn -q -v", "gradlex build"},
	} {
		for _, command := range commands {
			if got := Kind(strings.Fields(command)); got != want {
				t.Errorf("Kind(%q) = %q, want %q", command, got, want)
			}
		}
	}
}

func TestOnlyReports(t *testing.T) {
	for _, test := range []struct {
		maven bool
		args  string
		want  bool
	}{
		{false, "", false},
		{false, "--stop", true},
		{false, "-q", false},
		{false, "-x --stop", true},
		{false, "--stop build", false},
		{false, "tasks help", true},
		{false, "tasks build", false},
		{false, ":app:dependencies --configuration x", true},
		{false, "--configuration tasks build", false},
		{false, "tasks $T", false},
		{false, "tasks `a`", false},
		{true, "help:effective-pom -pl a", true},
		{true, "dependency:tree dependency:list", true},
		{true, "dependency:get", false},
		{true, "help:a.b", false},
		{true, "tasks", false},
	} {
		if got := onlyReports(test.maven, strings.Fields(test.args)); got != test.want {
			t.Errorf("onlyReports(%v, %q) = %v", test.maven, test.args, got)
		}
	}
}

func TestFindRuns(t *testing.T) {
	for _, test := range []struct{ argv, want []string }{
		{nil, nil},
		{[]string{"ls", "-exec", "a"}, nil},
		{[]string{"find", "."}, nil},
		{[]string{"/bin/find", ".", "-exec", "./gradlew", "a b", ";", "-execdir", "it's", "{}", "+"}, []string{"'./gradlew' 'a b' ", `'it'"'"'s' '{}' `}},
		{[]string{"find", "-ok", "a", ";", "-okdir", "b"}, []string{"'a' ", "'b' "}},
	} {
		if got := findRuns(test.argv); !slices.Equal(got, test.want) {
			t.Errorf("findRuns(%q) = %q, want %q", test.argv, got, test.want)
		}
	}
}

func TestBuilds(t *testing.T) {
	command := `gradle -x a b; command -v cargo test; find . -exec cargo +n test \; ; mvn -pl a c; gradle b; sh -c "timeout 5 ./gradlew"`
	got, err := Builds(command, time.Now().Add(time.Minute))
	if want := []string{"gradle b", "./gradlew", "mvn c", "cargo test"}; err != nil || !slices.Equal(slices.Sorted(slices.Values(got)), slices.Sorted(slices.Values(want))) {
		t.Errorf("Builds(%q) = %q, %v", command, got, err)
	}
	if _, err := Builds("ls", time.Now().Add(-time.Second)); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("past the deadline: %v", err)
	}
}

func TestEnforced(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("NONSLOP_SIDE", "cloud")
	write := func(folder, text string) {
		t.Helper()
		if err := os.MkdirAll(folder+"/nonslop", 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(folder+"/nonslop/machine.toml", []byte(text), 0o644); err != nil {
			t.Fatal(err)
		}
	}
	for text, want := range map[string]bool{
		"enforce = false": false, "": true, "enforce = true": true, "enforce = 0": true, `enforce = "false"`: true, "enforce = false false": true,
		"[a]\nenforce = false": true, "[profile.cloud]\nenforce = false": true, "enforce = false\n[profile.cloud]\nmax = 1": false,
		"enforce = false # \xff": true,
	} {
		folder := t.TempDir()
		write(folder, text)
		t.Setenv("XDG_CONFIG_HOME", folder)
		if got := Enforced(); got != want {
			t.Errorf("with %q Enforced() = %v", text, got)
		}
	}
	// a folder that is no absolute path is ignored
	t.Chdir(home)
	write(home+"/relative", "")
	write(home+"/.config", "enforce = false")
	for _, folder := range []string{"", "relative"} {
		t.Setenv("XDG_CONFIG_HOME", folder)
		if Enforced() {
			t.Errorf("with XDG_CONFIG_HOME=%q ~/.config is not read", folder)
		}
	}
	t.Setenv("XDG_CONFIG_HOME", filepath.Join(home, "missing"))
	if !Enforced() {
		t.Error("a missing file turns the rule off")
	}
}
