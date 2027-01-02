package guard

import (
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	ownPEM   = "`own.pem` holds secrets; its contents must not enter the conversation. "
	keyPEM   = "`key.pem` holds secrets; "
	dotEnv   = "`.env` holds secrets; "
	tokenOut = "print the GitHub token, a secret"
)

// secretive returns a repository where own.pem is public at the top, a private key in the folder a, and in b there is
// none; key.pem is the other way round. BASE in a command is the repository.
func secretive(t *testing.T) (top string, folders *strings.Replacer) {
	t.Helper()
	top = wired(t, "")
	machineToml(t, "")
	home := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("CDPATH", "")
	write(t, home+"/rings/id_rsa", "x", 0o600)
	pem := func(label string) string { return "-----BEGIN " + label + "-----\nmade up\n" }
	public, private := pem("CERTIFICATE"), pem("PRIVATE KEY")
	for name, text := range map[string]string{
		"own.pem": public, "a/own.pem": private, "key.pem": private, "a/key.pem": public, "b/x": "x", "src/x.py": "x", ".gitignore": ".env\n",
		"a/self.key": public, "ign/.env": "made up", "ign/x": "x", "tracked/id_rsa": private, "deep/sub/id_rsa": private, "open/x.pem": public, "text/credentials_fr.json": "{}",
	} {
		write(t, top+"/"+name, text, 0o600)
	}
	link(t, "a", top+"/to-a")
	git(t, top, "init", "-q")
	git(t, top, "add", ".")
	return top, strings.NewReplacer("BASE", top)
}

// A public file may be read only where it is known that the read is of this file.
func TestSecretAfterAMove(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"": "", "cat own.pem": "", "cat key.pem": keyPEM, "cat nowhere.pem": "`nowhere.pem` holds secrets", "cat a/own.pem": "`a/own.pem` holds secrets",
		"cd a && cat own.pem": ownPEM, "cd a; cat own.pem": ownPEM, "(cd a); cat own.pem": ownPEM, "cd \"$D\"; cat own.pem": ownPEM, "cd -; cat own.pem": ownPEM,
		"pushd a; popd; cat own.pem": ownPEM, "cd none; cat own.pem": ownPEM, "cd to-a; cat own.pem": ownPEM, "cd b; cat own.pem": ownPEM, "pushd a; cat key.pem": keyPEM,
		"cd a; ls": "", "cd src; cat x.py": "", "cd BASE; cat own.pem": ownPEM, "cd a; cat BASE/own.pem": "/own.pem` holds secrets", "bash -c 'cd a; cat own.pem'": ownPEM, "bash -c 'cat own.pem'": ownPEM,
		"for d in a b; do cd $d; cat own.pem; done": ownPEM, "for f in own.pem; do cat $f; done": "", "for f in own.p; do cat ${f}em; done": "", "for f in key.p; do cat ${f}em; done": keyPEM, "for f in a/own.pem; do cat $f; done": "`a/own.pem` holds secrets",
		"cat a/key.pem": "", "cat to-a/key.pem": "", "cp x own.pem; cat own.pem": ownPEM, "cat .env": dotEnv, "cat .env.example": "",
		"# " + strings.Repeat("x", 17_000) + "\ncat .env": dotEnv, "cat .env # " + strings.Repeat("x", 17_000): dotEnv,
	})
	expectBash(t, top+"/a", folders, map[string]string{"cat own.pem": ownPEM, "cat key.pem": "", "cat ../own.pem": "", "cd ..; cat own.pem": ownPEM})
}

func TestSecretInCode(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"python3 -c 'self.key'": "", "python3 -c 'd.key'": "", "cd a; python3 -c 'self.key'": "`self.key` holds secrets", "python3 -c \"open('key.pem')\"": keyPEM,
		// a script may be given a name that is no file, when nothing in the command makes one and the folder is known
		"python3 x.py own.pem": ownPEM, "python3 x.py new.pem": "", "cd a; python3 x.py new.pem": "", "cd a; python3 x.py self.key": "`self.key` holds secrets",
		"python3 x.py new.pem; python3 y.py new.pem": "`new.pem` holds secrets", "rm x; python3 x.py new.pem": "`new.pem` holds secrets", "cd \"$D\"; python3 x.py new.pem": "`new.pem` holds secrets",
		"python3 <<'E'\nopen('.env')\nE": dotEnv, "python3 <<'E'\nopen('own.pem')\nE": ownPEM, "python3 <<'E'\ncat new.pem\nE": "", "cd a; python3 <<'E'\ncat new.pem\nE": "`new.pem` holds secrets",
		"rm x; python3 <<'E'\nself.key\nE": "", "rm x; python3 - <<'E'\nself.key\nE": "", "rm x; python <<'E'\nself.key\nE": "", "rm x; python3 <<E\nself.key\nE": "`self.key` holds secrets",
		"sh <<'E'\nself.key\nE": "`self.key` holds secrets", "rm x; python3 x.py <<'E'\nself.key\nE": "`self.key` holds secrets",
		"python3 x <<'E'; python3 <<'E'\nself.key\nE\nself.key\nE": "`self.key` holds secrets",
		"sh <<E\ncat .env\nE": dotEnv, "cat <<E | sh\ncat .env\nE": dotEnv, "cat <<E\ncat .env\nE": "", "cat <<'E' > x\n.env\nE": "",
	})
}

// A command that is only a tee prints what it was given.
func TestSecretTee(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"echo a | tee .env": "", "printf 'a b' \"c\" | tee -a .env": "", "tee .env": "", " echo a | tee .env\n": "", "echo é² | tee .env": "",
		"echo a | tee .env; ls": dotEnv, "ls; echo a | tee .env": dotEnv, "echo $A | tee .env": dotEnv, "echo \"$A\" | tee .env": dotEnv, "cat x | tee .env": dotEnv,
		"tee .env < x": dotEnv, "echo a | tee .env | cat": dotEnv,
	})
}

func TestSecretByGitAndOthers(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"gh auth token": tokenOut, "gh auth status -t": tokenOut, "gh auth status --show-token": tokenOut, "echo $(gh auth token)": tokenOut,
		"gh auth": "", "gh auth status": "", "gh auth -t": "", "gh pr token": "", "gh": "",
		"exec 3>>.env": dotEnv, "exec 3>>x": "", "echo a 3>>.env": "", "> .env": "", "exec cat x 3>>.env": "",
		"git diff --no-index .env x": dotEnv, "git diff --no-index -- x .env": dotEnv, "git diff .env x": "", "git diff --no-index a x": "", "git diff --no-index --.env x": "",
		"git show HEAD:.env": "`HEAD:.env` holds secrets", "git show HEAD:x": "", "f=.env; cat $f": dotEnv, "cat $(a)nv": "`.*nv` holds secrets",
	})
}

func TestSecretSearches(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"grep -r x ign": "`grep` searches `ign` recursively and would read `ign/.env`, which holds secrets. Add `--exclude=.env`, or name only the directories you mean to search.",
		"rg x ign":      "", "ag x ign": "", "rg -u x ign": "Add `-g '!.env'`,", "ag -u x ign": "Add `--ignore .env`,", "rg --no-ignore x ign": "`ign/.env`",
		"rg x tracked": "`tracked/id_rsa`", "ag x tracked": "`tracked/id_rsa`", "grep -r x tracked": "`tracked/id_rsa`", "rg x": "`.` recursively", "rg x ign tracked": "`tracked/id_rsa`",
		"rg -g '!id_rsa' x tracked": "", "grep -r --exclude=.env x ign": "", "grep x ign": "", "grep -r x src text": "", "rg -e --no-ignore ign": "",
		"rg -g '!sub/id_rsa' x deep": "", "rg -g '!deep/id_rsa' x deep": "`deep/sub/id_rsa`", "rg x ~/rings": "`~/rings` recursively", "grep -r x open": "", "rm x; grep -r x open": "`open/x.pem`", "a | ag x; ag x": "`.` recursively",
		"rg x $(a)":  "a computed path",
		"a | rg x":   "",
		"a | rg x .": "`.` recursively", "a | rg x; rg x": "`.` recursively", "a | rg x; a | rg x": "", "a | rg y; rg x": "`.` recursively", "a | rg x; rg x src": "",
		"cd src; rg x": "`key.pem`", "cd src; rg x ../tracked": "`../tracked/id_rsa`", "cd \"$D\"; rg x tracked": "`tracked/id_rsa`",
		// git does not start in a folder that is not there, so what it ignores is not known
		"cd none; rg x BASE/ign": "/ign/.env`, which", "cd src; rg x BASE/ign": "",
	})
}

// Only `secret_read = false` turns the rule off; Python takes 0 for it too.
func TestSecretSetting(t *testing.T) {
	machineToml(t, "")
	for setting, want := range map[string]string{
		"": dotEnv, "secret_read = true": dotEnv, "secret_read = 0": dotEnv, "secret_read = \"false\"": dotEnv, "secret_read = false": "",
	} {
		expectBash(t, wired(t, "[guard]\n"+setting), strings.NewReplacer(), map[string]string{"cat .env": want, "sh <<E\ncat .env\nE": want, "f=.env; cat $f": want})
	}
}

// A heredoc is judged for its secrets before its writes, and both before a secret that the command names.
func TestSecretOrder(t *testing.T) {
	top, folders := secretive(t)
	expectBash(t, top, folders, map[string]string{
		"rm key.pem; cat key.pem; cat": keyPEM,
		"cat key.pem .env":             keyPEM,
		"cat key.pem; f=.env; cat $f":  dotEnv,
	})
	tree, folders := project(t)
	expectBash(t, tree, folders, map[string]string{
		"python3 <<E\nopen('.env'); open('MAIN/a', 'w')\nE":   dotEnv,
		"f=.env; cat $f; python3 <<E\nopen('MAIN/a', 'w')\nE": checkout,
		"cat .env >MAIN/a":       checkout,
		"cat .env; touch MAIN/a": dotEnv,
	})
}

// Every step stops at the deadline, and says so.
func TestSecretPastTheDeadline(t *testing.T) {
	top, _ := secretive(t)
	passed := time.Now().Add(-time.Second)
	read := func(command string) shell.Found {
		found, err := shell.Commands(command, time.Now().Add(time.Minute))
		if err != nil {
			t.Fatal(err)
		}
		return found
	}
	if _, err := secretsOf("cat x", top, read("cat x"), passed, config.Git); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("the segments: %v", err)
	}
	part := func(s *secrets) (string, string, error) {
		return s.of(s.found.Simples[len(s.found.Simples)-1])(shell.Place{Folder: top})
	}
	for name, test := range map[string]struct {
		command string
		step    func(s *secrets) (string, string, error)
	}{
		"a heredoc":             {"sh <<E\ncat .env\nE", (*secrets).heredocs},
		"a heredoc of python":   {"python3 <<'E'\nself.key\nE", (*secrets).heredocs},
		"a variable":            {"f=.env; cat $f", (*secrets).named},
		"a substitution":        {"cat $(a)nv", (*secrets).named},
		"a reader":              {"cat .env", part},
		"a revision":            {"git show HEAD:.env", part},
		"a diff":                {"git diff --no-index .env x", part},
		"a search":              {"grep -r x tracked", part},
		"a search after a pipe": {"a | rg x", part},
		"a program":             {"python3 -c 'self.key'", part},
	} {
		s, err := secretsOf(test.command, top, read(test.command), passed.Add(time.Hour), config.Git)
		if err != nil {
			t.Fatal(err)
		}
		s.deadline = passed
		if _, hit, err := test.step(s); hit != "" || !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s: %q, %v", name, hit, err)
		}
	}
}

// The guard refuses what the rule does not finish.
func TestSecretOutOfTime(t *testing.T) {
	top, _ := secretive(t)
	defer func(limit time.Duration) { checkLimit, follow = limit, shell.Follow }(checkLimit)
	checkLimit = 300 * time.Millisecond
	follow = func(command, cwd string, parts []*shell.Simple, deadline time.Time) (shell.Walk, error) {
		walk, err := shell.Follow(command, cwd, parts, deadline)
		time.Sleep(time.Until(deadline))
		return walk, err
	}
	for _, command := range []string{"ls", "cat x", "sh <<E\ncat x\nE"} {
		if got := bashAt(top, command); got != tooSlow {
			t.Errorf("%q: %q", command, got)
		}
	}
}

// No command here has a secret, so git has to answer only for the search that meets an ignored one.
func TestSecretStartsNoGit(t *testing.T) {
	top, _ := secretive(t)
	for command, want := range map[string]string{
		"grep -rn x src": "", "rg x src": "", "rg x text": "", "cat own.pem": "", "git show HEAD:x": "", "rg -g '!.env' x ign": "", "rg x ign": "call\n", "ag x ign": "call\n",
	} {
		calls := fakeGit(t, "exit 0")
		if got := bashAt(top, command); got != "" {
			t.Errorf("%q is refused: %q", command, got)
		}
		if text, _ := os.ReadFile(calls); string(text) != want {
			t.Errorf("%q: git calls %q, want %q", command, text, want)
		}
	}
}

// Each part may run in each folder before it, and none is a reason to ask the files again and again.
func TestSecretOfManyParts(t *testing.T) {
	top, _ := secretive(t)
	start := time.Now()
	if got := bashAt(top, strings.Repeat("cd b; ls; ", 1_000)+"cat own.pem"); got != tooSlow && !strings.Contains(got, ownPEM) {
		t.Errorf("2,000 parts: %q", got)
	}
	if took := time.Since(start); took > 30*time.Second {
		t.Errorf("2,000 parts took %v", took)
	}
}
