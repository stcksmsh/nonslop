package shell

import (
	"strings"
	"testing"
)

func TestTargets(t *testing.T) {
	for command, want := range map[string]string{
		"": "", "ls a": "", "cat <a": "", "echo touch a": "", "mkdir a": "",
		// redirections
		"a >b": "b", "a >>b": "b", "a >|b": "b", "a 2>b": "b", "a &>b": "b", "a <>b": "b", "a 3>b": "b", "a >\"$F\"": "$F", ">b": "b", "a >b >c d": "b c", "a 2>&1": "",
		// programs that change every file they are given
		"tee a b": "a b", "tee -a b": "b", "mv a b": "a b", "rm -rf a": "a", "truncate -s 0 a": "0 a", "touch a": "a", "chmod +x a": "+x a", "chown b a": "b a",
		"unlink a": "a", "shred a": "a", "patch a": "a", "rmdir a": "a", "/bin/rm a": "a", "sudo rm a": "a", "env A=b rm a": "a",
		// programs that change the last one
		"cp a b c": "c", "ln -s a b": "b", "install -m 644 a b": "b", "rsync -a a b": "b", "scp a b": "b", "cp": "", "cp -r": "", "cp a-t b c": "c",
		// into the folder of an option
		"cp -t d a": "d d/a d", "cp -td a": "d d/a d", "cp -rt d a b/c/": "d d/a d/c d", "cp -rtd a": "d d/a d", "cp --target-directory=d a": "d d/a d",
		"cp --target-directory d a": "d d/a d", "ln -s -t d a": "d d/a d", "install -t d a": "d d/a d", "cp a -t": "a", "cp a --target-directory": "a",
		"mv -t d a": "d d/a d a d", "cp -t d /a -t e b": "d d/a d/e d/b d e", "rsync -t a b": "b", "scp -t a b": "b",
		"cp -St a b": "a a/b", "cp -gt a b": "a a/b", "cp -ot a b": "a a/b", "install -mt a b": "a a/b", // as if the value were a folder
		"cp a -t \"$(b)\"": " a",
		// tar
		"tar xf a -C d": "d", "tar -xC d -f a": "d", "tar -xCd": "d", "tar xC d": "d", "tar xfC a d": "d", "tar xfC a": "", "tar xCf d a": "d", "tar --extract -C d": "d", "tar --get -C d": "d",
		"tar x --directory=d": "d", "tar x --directory d": "d", "tar x --directory": "", "tar x -C": "", "tar cf a -C d": "", "tar -C d": "", "tar x -C \"$(a)\"": "", "tar": "",
		"tar xbC 1 d": "d", "tar xTC a d": "d", "tar xVC a d": "d", "tar xXC a d": "d", "tar xFC a d": "d", "tar xgC a d": "d", "tar xHC a d": "d", "tar xIC a d": "d", "tar xKC a d": "d", "tar xLC a d": "d", "tar xNC a d": "d",
		"tar -zxf a -C d": "d", "tar zxC d": "d", "tar xvC d": "d", "tar -xb C -C d": "d", "tar -xfC d": "", "tar -x --no-C d": "",
		// in place
		"sed -i s/a/b/ c": "s/a/b/ c", "sed -i.bak p c": "p c", "sed -ni p c": "p c", "sed --in-place p c": "p c", "sed --in-place=.b p c": "p c", "sed p c": "", "sed -n p c": "",
		"perl -pi -e 1 c": "1 c", "perl -i.bak 1 c": "1 c", "perl -p c": "", "perl --in-place c": "", "awk -i c": "",
		"dd of=a if=b": "a", "dd if=b": "", "a of=b": "",
		// inline code
		"python3 -c \"open('x','w')\"": "open x w", "python -c \"open('x','w')\"": "open x w", "python3 -c \"open('x')\"": "", "python3 -c": "", "python3": "", "python3 \"open('x','w')\"": "",
		"node -e \"rmSync('/a/b')\"": "rmSync /a/b", "node --eval 'unlink(a)'": "unlink a", "perl -e 'unlink a'": "unlink a", "ruby -e 'remove a'": "remove a", "php -p 'remove a'": "remove a",
		"deno -e 'remove a'": "remove a", "bun -e 'remove a'": "remove a", "bash -c 'remove a'": "", "node -x 'remove a'": "", "python3 -c 'remove é'": "remove é", "python3 -c 'remove @a'": "remove @a", "python3 x -c 'remove a'": "remove a",
		// git
		"git checkout -- a": "a", "git restore a b": "a b", "git rm -r a": "a", "git mv a b": "a b", "git -C d restore a": "d/a", "git -C d restore /a": "/a", "git -C d status a": "", "git add a": "", "git": "",
	} {
		parts, err := Parse(Word{Text: command}, true)
		if err != nil {
			t.Fatal(command, err)
		}
		got := ""
		for _, part := range parts[:min(1, len(parts))] {
			got = strings.Join(part.Targets(), " ")
		}
		if got != want {
			t.Errorf("%q: got %q, want %q", command, got, want)
		}
	}
}

func TestWritesInCode(t *testing.T) {
	for code, want := range map[string]bool{
		"": false, "a": false, "open('a')": false, "open('a', 'r')": false, "open('a', 'w')": true, "open('a',\"a\")": true, "open('a', 'x')": true, "open('a', '+')": true, "open('a',\n'w')": true,
		"open('a',\u00a0'w')": true, "open('a',\v'w')": true, "open('a',\x1c'w')": true, "open('a',\u0085'w')": true, "open('a'),'w'": false, "f.write(a)": true, "xwrite": false, "unlink": true, "xunlink": true, "remove": true, "xremove": false, "rename": true, "xrename": false,
		"a.replace(b": true, "xreplace(b": false, "replace b": false, "shutil": true, "truncate": true, "rmSync": true, "open(F, '>a')": true, "open(F, \"+>a\")": true, "a > 'b'": false, "a '>' b": true, "a '+>b'": true,
		"os.mkdir(a)": true, "xos.mkdir(a)": false, "os.(a)": true, "os.path.join(a)": false, "os.environ": false, "os.getcwd()": false, "os.getenv(a)": false, "os.listdir(a)": false,
		"os.scandir(a)": false, "os.stat(a)": false, "os.walk(a)": false, "os.walker(a)": true, "os.path_x(a)": true, "os.stat(a); os.link(a)": true,
	} {
		if got := writesInCode(code); got != want {
			t.Errorf("%q: %v", code, got)
		}
	}
}

// The paths with a slash in the heredoc below count when a program other than those in textOnly may run it.
func TestCodeTargets(t *testing.T) {
	const writes = "write a /b/c ~/d ${HOME}/e-f @g/h.i é/j"
	const paths = "/b/c ~/d ${HOME}/e-f @g/h.i é/j"
	for command, want := range map[string]string{
		"python3 <<E": paths, "python3 <<'E'": paths, "x <<E": paths, "cat <<E | x": paths, "cat <<E; $(x)": paths, "echo $(x <<E": paths, "xargs cat <<E": paths, "sudo cat <<E": "",
		"cat <<E": "", "tee a <<E": "", "echo <<E": "", "printf <<E": "", "gh <<E": "", "git a <<E": "", "cd a && cat <<E": "", "pushd a; popd; mkdir a; true; : <<E": "", "cat <<E; $(cat)": "", "A=b <<E": "",
	} {
		closing := strings.Repeat(")", strings.Count(command, "(")-strings.Count(command, ")"))
		command += "\n" + writes + "\nE\n" + closing
		found, err := Commands(command, later())
		if err != nil || len(found.Heredocs) != 1 {
			t.Fatalf("%q: %d heredocs, %v", command, len(found.Heredocs), err)
		}
		if got := strings.Join(found.CodeTargets(found.Heredocs[0]), " "); got != want {
			t.Errorf("%q: got %q, want %q", command, got, want)
		}
		if got := found.CodeTargets(Heredoc{Body: "read /b/c"}); len(got) > 0 {
			t.Errorf("%q: code that only reads: %q", command, got)
		}
	}
}
