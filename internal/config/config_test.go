package config

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// The comparison with the Python reader is in tests/test_go_config_parity.py. These tests need no Python.

func project(t testing.TB, text string) string {
	t.Helper()
	dir := t.TempDir()
	if err := os.WriteFile(filepath.Join(dir, Name), []byte(text), 0o600); err != nil {
		t.Fatal(err)
	}
	return dir
}

func TestReadsValuesInOrder(t *testing.T) {
	dir := project(t, "b = 99999999999999999999\na.z = [1, 2.0, 1979-05-27T07:32:00Z]\na.y = {c = \"\\u00e9'\"}\n")
	table, root, err := Load(dir)
	if err != nil || root != dir {
		t.Fatalf("root %q, error %v", root, err)
	}
	want := `{'b': 99999999999999999999, 'a': {'z': [1, 2.0, ` +
		`datetime.datetime(1979, 5, 27, 7, 32, tzinfo=datetime.timezone.utc)], 'y': {'c': "é'"}}}`
	if got := Repr(table); got != want {
		t.Errorf("got  %s\nwant %s", got, want)
	}
}

// What the library accepts and Python refuses must not pass.
func TestRefusesWhatPythonRefuses(t *testing.T) {
	for _, text := range []string{
		"a = {b = 1,}", "a = {\nb = 1}", "a = {b = 1 # c\n}", `a = "\e"`, `a = "\x41"`, "a = 07:32", "a = 0000-01-01",
		"\ufeffa = 1", "a = 1\rb = 2", "a.b = 1\n[a]", "[a.b.c]\n[a]\nb.c.d = 1", "a = [{}]\n[[a]]", "a = 1\na = 2",
	} {
		table, _, err := Load(project(t, text))
		var wrong *Error
		if !errors.As(err, &wrong) || !strings.HasPrefix(wrong.Text, Name+": ") || table != nil {
			t.Errorf("%q: got %v, %v", text, table, err)
		}
	}
}

// A wrong type is an error of LoadChecked alone, and never a default.
func TestChecksTypesApartFromLoading(t *testing.T) {
	dir := project(t, "[done]\nplain = 'no'\n")
	if table, _, err := Load(dir); err != nil || table == nil {
		t.Errorf("Load: %v, %v", table, err)
	}
	table, _, err := LoadChecked(dir)
	if want := "[done].plain must be true or false, got 'no'"; err == nil || err.Error() != want || table != nil {
		t.Errorf("LoadChecked: %v, %v; want %s", table, err, want)
	}
}

func TestLaysTheProfileOfThisSideOver(t *testing.T) {
	dir := project(t, "[env]\na = 1\nb = 1\n[profile.cloud.env]\nb = 2\n")
	for side, want := range map[string]string{"cloud": "{'a': 1, 'b': 2}", "laptop": "{'a': 1, 'b': 1}"} {
		t.Setenv("NONSLOP_SIDE", side)
		table, _, err := Load(dir)
		if err != nil {
			t.Fatal(err)
		}
		if env, _ := table.Get("env"); Repr(env) != want {
			t.Errorf("%s: got %s, want %s", side, Repr(env), want)
		}
	}
}

func TestStartDirPicksTheOneWiredRepositoryBelow(t *testing.T) {
	home := t.TempDir()
	add := func(name string) string {
		if err := os.MkdirAll(filepath.Join(home, name, ".git"), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(home, name, Name), nil, 0o600); err != nil {
			t.Fatal(err)
		}
		return filepath.Join(home, name)
	}
	one := add("one")
	if got, err := StartDir(home); got != one || err != nil {
		t.Errorf("one repository: got %q, %v; want %q", got, err, one)
	}
	add("two")
	if got, err := StartDir(home); got != home || err != nil {
		t.Errorf("two repositories: got %q, %v; want %q", got, err, home)
	}
}

// One read of this repository's own config, as a hook does it.
func BenchmarkLoadChecked(b *testing.B) {
	text, err := os.ReadFile("../../" + Name)
	if err != nil {
		b.Fatal(err)
	}
	dir := project(b, string(text))
	for b.Loop() {
		if _, _, err := LoadChecked(dir); err != nil {
			b.Fatal(err)
		}
	}
}
