package pypath

import (
	"os"
	"path/filepath"
	"testing"
)

func TestReal(t *testing.T) {
	root, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(root+"/sub", 0o700); err != nil {
		t.Fatal(err)
	}
	for name, target := range map[string]string{"link": "sub/target", "chain": "sub/../link", "absolute": root + "/link",
		"loop": "other", "other": "loop", "up": "sub"} {
		if err := os.Symlink(target, root+"/"+name); err != nil {
			t.Fatal(err)
		}
	}
	for path, want := range map[string]string{
		"/link": "/sub/target", "/chain": "/sub/target", "/absolute": "/sub/target", "/up/": "/sub", "/up/../x": "/x", "/up/../up/x": "/sub/x",
		"/no/such/../file": "/no/file", "/loop": "/loop", "//sub/./x": "/sub/x",
	} {
		if got, err := Real(root + path); err != nil || got != root+want {
			t.Errorf("Real(%q) = %q, %v, want %q", path, got, err, want)
		}
	}
}

func TestExpand(t *testing.T) {
	t.Setenv("HOME", "/h")
	for path, want := range map[string]string{"": "", "~": "/h", "~/a": "/h/a", "a~": "a~", "~no-such-user/a": "~no-such-user/a",
		"$HOME/a": "$HOME/a"} {
		if got := ExpandUser(path); got != want {
			t.Errorf("ExpandUser(%q) = %q, want %q", path, got, want)
		}
	}
	for path, want := range map[string]string{"$HOME/a": "/h/a", "${HOME}/a": "/h/a", "$HOMEX/a": "$HOMEX/a", "~/a": "/h/a"} {
		if got := ExpandHome(path); got != want {
			t.Errorf("ExpandHome(%q) = %q, want %q", path, got, want)
		}
	}
}

func TestJoin(t *testing.T) {
	for _, c := range [][3]string{{"/a", "b", "/a/b"}, {"/a", "/b", "/b"}, {"", "b", "b"}, {"/", "b", "/b"}} {
		if got := Join(c[0], c[1]); got != c[2] {
			t.Errorf("Join(%q, %q) = %q, want %q", c[0], c[1], got, c[2])
		}
	}
}
