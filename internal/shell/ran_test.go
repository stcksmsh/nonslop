package shell

import (
	"errors"
	"strings"
	"testing"
	"time"
)

// ran returns the folders where each part of command surely runs in start, `-` for a part without one. The parts of a command
// in a command (`eval x`, `bash -c x`) come last.
func ran(t *testing.T, command, start string) string {
	t.Helper()
	command = strings.ReplaceAll(command, "START", start)
	found, err := Commands(command, later())
	if err != nil {
		t.Fatal(command, err)
	}
	folders, err := Ran(command, start, found.Simples, later())
	if err != nil {
		t.Fatal(command, err)
	}
	var out []string
	for _, each := range folders {
		out = append(out, strings.Join(append(each, "-")[:max(1, len(each))], " "))
	}
	return strings.NewReplacer(start+"/", "", start, ".").Replace(strings.Join(out, " | "))
}

func TestRan(t *testing.T) {
	start := tree(t)
	for command, want := range map[string]string{
		"": "", "x": ".", "x y; z": ". | .", "x\n\nz": ". | .", "\nx": ".",
		"cd a && x": ". | a", "cd a; x": ". | a", "cd a\nx": ". | a", "cd START/a && x": ". | a", "cd a && cd b && x": ". | a | a/b", "pushd a && x": ". | a", "cd link && x": ". | link", "cd \"it's\" && x": ". | it's",
		// a move that may not have happened
		"cd none && x": ". | -", "cd file && x": ". | -", "cd $Q && x": ". | -", "cd a || x": ". | a", "x || cd a && y": ". | . | -", "cd a | x; y": ". | - | -", "x | cd a; y": ". | . | -", "x |& cd a; y": ". | . | -", "cd a & x": ". | -",
		"x && cd a; y": ". | . | -", "x && cd a && y; z": ". | . | a | -", "x && y; z": ". | . | .", "x && cd .; y": ". | . | .", "cd a && cd ../b; x": ". | a | -",
		"x &&\ncd a; y": ". | . | -", "cd a |& x; y": ". | - | -",
		"eval x; y": ". | - | .", "popd; y": ". | -", "cd -; x": ". | -",
		// branches
		"if x; then cd a; fi; y": ". | . | - | -", "while x; do cd a; done; y": ". | . | - | -", "if x; then y; fi; z": ". | . | - | .", "! x; cd a; y": ". | . | a", "time cd a; y": ". | a", "for f in b; do x; done; cd a; y": "- | . | - | . | -",
		// subshells
		"(cd a; x); y": ". | a | .", "(cd a && x) && y": ". | a | .", "x && (cd a; y); z": ". | . | a | .", "(x && cd a); y": ". | . | .", "((x)); y": ". | .", "cd a; (cd b; x); y": ". | a | a/b | a",
		// what runs another command
		"bash -c 'cd a; x'; y": ". | . | . | a", "sh -c x": ". | .", "env -C a x; x y": "- | .", "env --chdir=a x": "-", "sudo -D a x": "-", "env x": ".", "x -C a": ".", "x > f": ".", "x > f; cd a > f; y": ". | . | a",
		// the same words in two places
		"x; cd a; x": ". a | . | . a", "x; cd none; x": ". | . | .",
		// a function runs where it is called, so nothing is sure
		"function f { cd a; }; x": "- | - | -", "f() { cd a; }; x": "- | - | - | -", "y; f() { cd a; }; x": "- | - | - | - | -",
		// another repository than the folder's
		"GIT_DIR=b x": "-", "export GIT_WORK_TREE=b; x": "- | -", "git --git-dir=b x": "-", "git --git-dir b x": "-", "git --work-tree=b x; y": "- | -", "GIT_COMMON_DIR=b x": "-", "git rev-parse --git-dir": ".", "git rev-parse --git-dir; x": ". | .", "git rev-parse --git-dir --show-toplevel": ".",
		"x " + strings.Repeat("y", maxTracked): "-",
	} {
		if got := ran(t, command, start); got != want {
			t.Errorf("%.80q: got %s, want %s", command, got, want)
		}
	}
}

// A shell inside a shell is followed to maxDepth.
func TestRanInNestedShells(t *testing.T) {
	r := runs{later(), map[string][]string{}}
	if err := errors.Join(r.walk("x", "/", maxDepth), r.walk("y", "/", maxDepth+1)); err != nil || len(r.at) != 1 {
		t.Errorf("got %v, %v", r.at, err)
	}
}

func TestRanPastTheDeadline(t *testing.T) {
	for _, command := range []string{"x", "cd a; x"} {
		if _, err := Ran(command, t.TempDir(), nil, time.Now().Add(-time.Second)); !errors.Is(err, ErrOutOfTime) {
			t.Errorf("%q: got %v", command, err)
		}
	}
}
