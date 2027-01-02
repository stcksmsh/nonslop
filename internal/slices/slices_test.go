package slices

import (
	"os"
	"testing"
)

func TestAnyOpen(t *testing.T) {
	for record, want := range map[string]bool{
		`{"branch": "a", "status": "open"}`: true, `{"branch": "a", "status": "blocked"}`: true, `{"branch": "a", "status": "released"}`: true, `{"branch": "a", "status": "open", "n": 1e999}`: true,
		`{"branch": "a", "status": "merged"}`: false, `{"branch": "a", "status": "closed"}`: false, `{"branch": "a"}`: false, `{"branch": "a", "status": null}`: false, `{"branch": "a", "status": ["open"]}`: false,
		`{"status": "open"}`: false, `{"branch": "", "status": "open"}`: false, `{"branch": null, "status": "open"}`: false, `{"branch": 1, "status": "open"}`: true,
		`{"branch": "a", "status": "open"`: false, `["open"]`: false, `null`: false, ``: false,
		"{\"branch\": \"\xff\", \"status\": \"merged\"}": true, "\xff": true,
	} {
		folder := t.TempDir()
		if err := os.WriteFile(folder+"/a.json", []byte(record), 0o600); err != nil {
			t.Fatal(err)
		}
		if got := AnyOpen(folder); got != want {
			t.Errorf("%s: got %v", record, got)
		}
	}
}

// Only a file in the folder itself whose name ends in .json is a record, and one open record among others is enough.
func TestAnyOpenOfMoreFiles(t *testing.T) {
	folder := t.TempDir()
	if AnyOpen(folder) || AnyOpen(folder+"/none") {
		t.Error("a slice is open in a folder without records")
	}
	open := []byte(`{"branch": "a", "status": "open"}`)
	for _, name := range []string{"a.txt", "a.json.lock", "a.json"} {
		if AnyOpen(folder) {
			t.Errorf("open before %s", name)
		}
		if err := os.WriteFile(folder+"/"+name, open, 0o600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(folder+"/0.json", []byte("{"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if !AnyOpen(folder) {
		t.Error("the open slice is not found")
	}
}
