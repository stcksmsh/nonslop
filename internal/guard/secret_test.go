package guard

import (
	"os"
	"strings"
	"testing"
)

func TestSecretRead(t *testing.T) {
	calls := fakeGit(t, "exit 1")
	on, off := wired(t, ""), wired(t, "[guard]\nsecret_read = false\n")
	for _, root := range []string{on, off} {
		write(t, root+"/notes.txt", "x", 0o600)
		for name, target := range map[string]string{"link": ".env", "own.txt": "notes.txt"} {
			if err := os.Symlink(target, root+"/"+name); err != nil {
				t.Fatal(err)
			}
		}
	}
	type fields = map[string]any
	for _, c := range []struct {
		tool   string
		fields fields
		want   string // in the reason, or "" for allowed
	}{
		{"Read", fields{"file_path": ".env"}, "`.env` holds secrets"},
		{"Read", fields{"file_path": on + "/.env"}, "/.env` holds secrets"},
		{"Read", fields{"file_path": "link"}, on + "/.env` holds secrets"},
		{"Read", fields{"file_path": "x", "path": "id_rsa", "glob": ".env"}, "`id_rsa` holds secrets"},
		{"Read", fields{"file_path": "notes.txt"}, ""},
		{"Read", fields{"file_path": "own.txt"}, ""},
		{"Read", fields{"file_path": ".env.example"}, ""},
		{"Read", fields{"file_path": ".e*"}, ""},
		{"Read", fields{"file_path": 7}, ""},
		{"Read", fields{}, ""},
		{"Grep", fields{"path": ".e*"}, "`.e*` holds secrets"},
		{"Grep", fields{"path": "link"}, on + "/.env` holds secrets"},
		{"Grep", fields{"glob": "{a,.env}"}, "`{a,.env}` holds secrets"},
		{"Grep", fields{"glob": "*.py", "path": ""}, ""},
		{"Glob", fields{"path": ".env"}, ""},
	} {
		got := Check(fields{"cwd": on, "tool_name": c.tool, "tool_input": c.fields})
		if !strings.Contains(got, c.want) || (got == "") != (c.want == "") {
			t.Errorf("%s %v: %q, want %q", c.tool, c.fields, got, c.want)
		}
		if got := Check(fields{"cwd": off, "tool_name": c.tool, "tool_input": c.fields}); got != "" {
			t.Errorf("%s %v with the switch off: %q", c.tool, c.fields, got)
		}
	}
	nul := func() { Check(fields{"cwd": on, "tool_name": "Read", "tool_input": fields{"file_path": "a\x00b"}}) }
	if got := crashOf(nul); got != "ValueError: embedded null byte" {
		t.Errorf("crash %q", got)
	}
	// the log of a refusal asks git for its place; an allowed call must not
	before, _ := os.ReadFile(calls)
	Check(fields{"cwd": on, "tool_name": "Read", "tool_input": fields{"file_path": "notes.txt"}})
	if after, _ := os.ReadFile(calls); string(after) != string(before) {
		t.Error("git was started for an ordinary Read")
	}
}
