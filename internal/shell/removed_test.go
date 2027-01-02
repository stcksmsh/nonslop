package shell

import (
	"errors"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

// ofFirst compares what read makes of the first part of each command.
func ofFirst(t *testing.T, read func(*Simple) string, want map[string]string) {
	t.Helper()
	for command, want := range want {
		parts, err := Parse(Word{Text: command}, true)
		if err != nil {
			t.Fatal(command, err)
		}
		if got := read(parts[0]); got != want {
			t.Errorf("%q: got %q, want %q", command, got, want)
		}
	}
}

func TestRemoved(t *testing.T) {
	ofFirst(t, func(part *Simple) string { return strings.Join(part.Removed(), " ") }, map[string]string{
		"ls a": "", "cp a b": "", "echo rm a": "", "rm": "", "git rm a": "",
		"rm a": "a", "rm -r a": "a", "rm -fr a b": "a b", "rm -rf -- a -b": "a -b", "rm -- a -- b": "a -- b", "rm a -r b": "a b", "rm - a": "- a", "rm --recursive a": "a", "rm \"$W\"": "$W",
		"rm -t a": "a", "rm -ta b": "b", "rm --target-directory a b": "a b", "rm --target-directory=a b": "b", "/bin/rm a": "a", "sudo rm a": "a", "xargs rm a": "a", "xargs rm": "",
		"rmdir -p a": "a", "unlink a": "a", "rm >f a": "a",
		// mv: all but the folder that it moves into
		"mv a b": "a", "mv a b c": "a b", "mv a": "", "mv": "", "mv -f a b": "a", "mv -- a b": "a", "mv -t d a": "a", "mv -td a": "a", "mv -ft d a b": "a b", "mv -ftd a b": "a b", "mv a b -t d": "a b", "mv a -t": "a",
		"mv --target-directory=d a": "a", "mv --target-directory d a": "a", "mv --target-directory": "", "mv --target a b": "a", "mv -t d -- a b": "a b", "mv - a b": "- a",
		// find
		"find": "", "find a": "", "find a -name b": "", "find a -delete": "a", "find a b -type f -delete": "a b", "find -delete": ".", "find -name a -delete": ".", "find a '(' -name b ')' -delete": "a", "find ! -name a -delete": ".",
		"find -H -D x a -delete": "a", "find -L a -delete": "a", "find -P a -delete": "a", "find -O3 a -delete": "a", "find -O\u0663 a -delete": "a", "find -O a -delete": "a", "find -O3x a -delete": ".", "find -D": "", "find -delete -D": ".", "find a -H b -delete": "a",
		"find . -exec rm {} +": ".", "find a -execdir rm {} ';'": "a", "find a -ok rm {} ';'": "a", "find a -okdir rm {} ';'": "a", "find a -exec /bin/rm {} +": "a", "find a -exec sh -c x ';'": "a",
		"find a -exec": "", "find a -exec /bin/grep b {} +": "", "find a -exec grep b {} + -exec rm {} +": "a", "xfind a -delete": "",
	})
	for _, name := range findReaders {
		ofFirst(t, func(part *Simple) string { return strings.Join(part.Removed(), " ") }, map[string]string{
			"find a -exec " + name + " {} +": "", "find a -exec x" + name + " {} +": "a",
		})
	}
}

func TestRemovesUnseen(t *testing.T) {
	shown := map[bool]string{true: "unseen", false: ""}
	ofFirst(t, func(part *Simple) string { return shown[part.RemovesUnseen()] }, map[string]string{
		"rm a": "", "rm -$X a": "", "mv a $D": "", "ls $D": "", "xargs ls": "", "find $D -delete": "",
		"rm $W": "unseen", "rm a \"$W/b\"": "unseen", "xargs rm": "unseen", "xargs -0 rmdir": "unseen", "xargs unlink": "unseen", "xargs mv -t d": "unseen", "mv $W a": "unseen", "xargs sudo rm -r": "unseen",
	})
}

func TestTreesNamed(t *testing.T) {
	for text, want := range map[string][]string{
		"": {}, "rm a": {}, "rm .claude/worktreesx": {""}, "rm .claude/worktrees": {""}, "rm .claude/worktrees/": {""}, "cd /a/.claude/worktrees/w && x": {"w"}, "cd .claude/worktrees/w/b/c": {"w"},
		"cd '.claude/worktrees/w'": {"w"}, "cd \".claude/worktrees/w\"": {"w"}, "(cd .claude/worktrees/w)": {"w"}, "cd .claude/worktrees/w;x": {"w"}, "cd .claude/worktrees/w&": {"w"}, "cd .claude/worktrees/w|x": {"w"}, "cd .claude/worktrees/w\nx": {"w"},
		".claude/worktrees/v .claude/worktrees/w": {"v", "w"}, ".claude/worktrees .claude/worktrees/w": {"", "w"}, ".claude/worktrees/w .claude/worktrees/w/a": {"w"},
		// one in another: the last one counts
		".claude/worktrees/v/.claude/worktrees/w": {"w"}, ".claude/worktrees/v/a/.claude/worktrees": {""}, ".claude/worktrees//w": {""},
	} {
		got := TreesNamed(text)
		if len(got) != len(want) || slices.ContainsFunc(want, func(name string) bool { return !got[name] }) {
			t.Errorf("%q: got %v, want %q", text, got, want)
		}
	}
}

// foldersIn makes the folders with these names in start.
func foldersIn(t *testing.T, start string, names ...string) {
	t.Helper()
	for _, name := range names {
		if err := os.MkdirAll(start+"/"+name, 0o700); err != nil {
			t.Fatal(err)
		}
	}
}

func TestGlob(t *testing.T) {
	start := t.TempDir()
	foldersIn(t, start, "a/x", "b/x", "b/y", ".h/x", "a[1]")
	if err := os.Symlink("gone", start+"/link"); err != nil {
		t.Fatal(err)
	}
	for pattern, want := range map[string]string{
		"*": "a a[1] b link", "a*": "a a[1]", ".*": ".h", "?": "a b", "[ab]": "a b", "*/x": "a/x b/x", "b/*": "b/x b/y", "*/*": "a/x b/x b/y", "[a]/../b/?": "a/../b/x a/../b/y", ".*/x": ".h/x", "l*": "link", "*/": "a/ a[1]/ b/",
		"*/none": "", "none/*": "", "z*": "", "a[1]": "", "a[[]1]": "a[1]", "*//x": "a/x b/x", "**/x": "a/x b/x",
	} {
		found, err := Glob(start+"/"+pattern, later())
		slices.Sort(found)
		if got := strings.ReplaceAll(strings.Join(found, " "), start+"/", ""); got != want || err != nil {
			t.Errorf("%q: got %q, %v, want %q", pattern, got, err, want)
		}
	}
	for _, pattern := range []string{"/*", "/*/x", "/?"} {
		if _, err := Glob(start+pattern, time.Now().Add(-time.Second)); !errors.Is(err, ErrOutOfTime) {
			t.Errorf("%q past the deadline: %v", pattern, err)
		}
	}
	if found, err := Glob("/et*", later()); err != nil || !slices.Contains(found, "/etc") {
		t.Errorf("below the root: %q, %v", found, err)
	}
}

// Ends are the folders where the last move may have led. As in the Python guard, a cd back to a known folder is no move.
func TestEnds(t *testing.T) {
	start := tree(t)
	for command, want := range map[string]string{
		"x": ".", "cd a": "a", "cd a; cd b": "a/b", "cd a; cd ..": "a", "cd a; x": "a", "cd *": ".", "(cd a); x": "a", "cd a; cd ..; cd a": "a",
		"git switch b": ". .", "cd a; git checkout b": "a a", "git switch b; cd a": "a", "git switch b; cd a; cd ..": "a .",
	} {
		found, err := Commands(command, later())
		if err != nil {
			t.Fatal(err)
		}
		walk, err := Follow(command, start, found.Simples, later())
		got := strings.ReplaceAll(strings.ReplaceAll(strings.Join(walk.Ends, " "), start+"/", ""), start, ".")
		if got != want || err != nil {
			t.Errorf("%q: got %q, %v, want %q", command, got, err, want)
		}
	}
	long := "cd a # " + strings.Repeat("x", maxTracked)
	if walk, err := Follow(long, start, nil, later()); err != nil || !slices.Equal(walk.Ends, []string{start}) {
		t.Errorf("a command that is too long ends in %q, %v", walk.Ends, err)
	}
}
