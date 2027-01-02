package secret

import (
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

var public, private = pem("CERTIFICATE"), pem("PRIVATE KEY")

func pem(label string) string {
	return "-----BEGIN " + label + "-----\nmade up\n"
}

func grow(t *testing.T, files map[string]string) string {
	t.Helper()
	folder := t.TempDir()
	for name, text := range files {
		if err := os.MkdirAll(filepath.Dir(folder+"/"+name), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(folder+"/"+name, []byte(text), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	return folder
}

func TestIsSecret(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public, "private.pem": private, "both.pem": public + private,
		"large.pem": public + strings.Repeat("x", maxPEM), "folder.pem/x": "", ".ssh/id": "", ".ssh/keys/id": ""})
	t.Setenv("HOME", base)
	if err := syscall.Mkfifo(base+"/pipe.pem", 0o600); err != nil { // reading it would hang
		t.Fatal(err)
	}
	for name, want := range map[string]bool{
		"": false, "notes.txt": false, ".env": true, ".ENV": true, ".env.local": true, ".env.": false, ".env.example": false,
		".env/": true, "sub/.env": true, "ſecrets.yml": true, "a.tfvars": true, ".tfvars": false,
		"public.pem": false, "$HOME/public.pem": false, "private.pem": true, "both.pem": true, "large.pem": true,
		"missing.pem": true, "folder.pem": true, "pipe.pem": true, "x.pem.pub": false,
		"~/.ssh/id": true, ".ssh/keys": false, ".ssh/known_hosts": false, ".ssh/config": false, ".ssh/authorized_keys": false,
		".ssh/": false, ".ssh/i*": false, "x.ssh/id": false, "$HOME/.aws/credentials": true, ".aws/config": false,
	} {
		if got := IsSecret(name, base, true); got != want {
			t.Errorf("IsSecret(%q) = %v", name, got)
		}
	}
	if !IsSecret("public.pem", base, false) {
		t.Error("a public file passes where none may")
	}
	if !IsSecret("public.pem", "", true) {
		t.Error("a relative name without a base was looked up")
	}
}

func TestNamesSecret(t *testing.T) {
	base := grow(t, map[string]string{"public.pem": public})
	for word, want := range map[string]bool{
		"": false, "*": false, "notes.txt": false, ".env": true, "public.pem": false, "{a,.env}": true, "{a,b}": false,
		"{public,a}.pem": true, ".e*": true, "sub/.e*": true, "*.pem": true, ".env.example": false, "[.]env": true,
	} {
		if got := NamesSecret(word, base, true); got != want {
			t.Errorf("NamesSecret(%q) = %v", word, got)
		}
	}
}

func TestFirstSecret(t *testing.T) {
	checkTable(t, map[string]string{"": "", "x": "", "x .env": ".env", ".env key.pem": ".env", "x .en* .env": ".en*", "* x/.env": "x/.env"},
		func(text string) (string, error) { return FirstSecret(strings.Fields(text), true, soon()) })
	if got, err := FirstSecret([]string{".env"}, true, time.Now().Add(-time.Second)); got != "" || !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("past the deadline: %q, %v", got, err)
	}
}

func TestBraces(t *testing.T) {
	for word, want := range map[string][]string{
		"a": {"a"}, "{a,b}c": {"bc", "ac"}, "{a,{b,c}}": {"c", "b", "a"}, "{a,b": {"{a,b"}, "{a}": {"{a}"},
		"{{a,b}{c,d}": {"{bd", "{bc", "{ad", "{ac"},
	} {
		if got := Braces(word); !slices.Equal(got, want) {
			t.Errorf("Braces(%q) = %q, want %q", word, got, want)
		}
	}
	if got := Braces(strings.Repeat("{a,b}", 9)); len(got) != maxBraces {
		t.Errorf("%d words, want %d", len(got), maxBraces)
	}
}

func TestGlobSecret(t *testing.T) {
	for pattern, want := range map[string]bool{
		"*.py": false, "*.pe?": true, ".e*": true, ".?nv": true, "[.]env": true, "[!a]env": false, "x[!a]env": false,
		"id_[rd]sa": true, ".env.ex*": true, "*.pem.example": false, ".E[N]V": true, ".env.d\u0130st": true,
		".env.sam[p-q]le": true, ".env.s[`-a]mple": true, ".env.sam[p]le": false,
		strings.Repeat("?", maxGlob+1): true,
	} {
		if got := GlobSecret(pattern); got != want {
			t.Errorf("GlobSecret(%q) = %v", pattern, got)
		}
	}
}
