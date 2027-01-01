package config

import (
	"encoding/json"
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

// Empty answers as Python's truth test does, for every JSON type.
func TestEmpty(t *testing.T) {
	for text, want := range map[string]bool{
		`null`: true, `false`: true, `""`: true, `0`: true, `0.0`: true, `-0`: true, `[]`: true, `{}`: true,
		`true`: false, `"0"`: false, `" "`: false, `7`: false, `0.1`: false, `1e999`: false, `[0]`: false, `{"a": 0}`: false,
	} {
		decoder := json.NewDecoder(strings.NewReader(text))
		decoder.UseNumber() // as the hook input is read
		var value any
		if err := decoder.Decode(&value); err != nil {
			t.Fatal(err)
		}
		if got := Empty(value); got != want {
			t.Errorf("Empty(%s) = %v", text, got)
		}
	}
}

func TestReadsValues(t *testing.T) {
	dir := project(t, "b = 9223372036854775807\na.z = [1, 2.0, 1979-05-27T07:32:00Z]\na.y = {c = \"\\u00e9'\"}\n")
	table, root, err := Load(dir)
	if err != nil || root != dir {
		t.Fatalf("root %q, error %v", root, err)
	}
	want := `{'a': {'y': {'c': "é'"}, 'z': [1, 2.0, 1979-05-27T07:32:00Z]}, 'b': 9223372036854775807}`
	if got := Repr(table); got != want {
		t.Errorf("got  %s\nwant %s", got, want)
	}
}

// From the second line on, the library itself gives no error and returns less than the file says.
func TestRefusesAFileItCannotReadWhole(t *testing.T) {
	for _, text := range []string{
		"a = ", "a = 1\na = 2", "[guard]\n[guard]", "a = 1\rb = 2", "a = 9223372036854775808", "a = 1e400",
		"a.b = 1\na = 2", "a.b = 1\na = {c = 2}", "a.b = 1\na = [2]", "a = {b.c = 1, b = 2}", "a = [1]\na.b = 2", "a = [1]\n[a.b]",
		"[[t]]\na.b = 1\na = 2", "a.b = {}\na = []", "[b.a.c]\n[b]\na = [1]", "[c]\na.'' = [[{b = 1}]]",
	} {
		table, _, err := Load(project(t, text))
		var wrong *Error
		if !errors.As(err, &wrong) || !strings.HasPrefix(wrong.Text, Name+": ") || table != nil {
			t.Errorf("%q: got %v, %v", text, table, err)
		}
	}
}

// A table in several places is one table, and the elements of an array do not count as the same key twice.
func TestKeepsEveryPartOfATable(t *testing.T) {
	for text, want := range map[string]string{
		"a.b = 1\n[a]\nc = 2":                      "{'a': {'b': 1, 'c': 2}}",
		"[[t]]\na.b = 1\n[[t]]\na.b = 2":           "{'t': [{'a': {'b': 1}}, {'a': {'b': 2}}]}",
		"t = [{a = 1}, {a = {b = 2}}]\n[u]\n[v.w]": "{'t': [{'a': 1}, {'a': {'b': 2}}], 'u': {}, 'v': {'w': {}}}",
	} {
		if table, _, err := Load(project(t, text)); err != nil || Repr(table) != want {
			t.Errorf("%q: got %s, %v; want %s", text, Repr(table), err, want)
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
		if env := Repr(table["env"]); env != want {
			t.Errorf("%s: got %s, want %s", side, env, want)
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
