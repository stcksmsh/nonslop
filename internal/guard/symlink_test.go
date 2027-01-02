package guard

import (
	"errors"
	"os"
	"os/exec"
	"path"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

// What the guard says of a deletion behind a link.
const (
	through = "goes through the symlink `"
	holds   = "which the shell expands, while the project holds a symlink at `"
	full    = "entries, too many to check for a symlink, so the guard cannot rule out"
	scratch = "here makes a symlink in the scratch directory (`"
	runs    = "it runs in `"
)

// laid returns a checkout with a few files and the links of the table, each to a folder outside, and the folders MAIN, TREE
// and OUT that commands name. TREE is a worktree beside it.
func laid(t *testing.T, links ...string) (main string, folders *strings.Replacer) {
	t.Helper()
	main, outside := wired(t, ""), t.TempDir()
	machineToml(t, "")
	t.Setenv("HOME", outside+"/home")
	t.Setenv("CDPATH", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", outside+"/plugin")
	git(t, main, "init", "-q")
	git(t, main, "add", ".")
	git(t, main, "commit", "-qm", "base")
	git(t, main, "worktree", "add", "-q", "-b", "tree", outside+"/tree")
	for _, file := range []string{
		main + "/a", main + "/dir/sub/a", main + "/node_modules/pkg/a", main + "/.claude/tmp/a", main + "/.claude/worktrees/x/a", main + "/.git/made/a", outside + "/tree/dir/a", outside + "/target/sub/a", outside + "/home/a",
	} {
		write(t, file, "", 0o600)
	}
	for _, at := range links {
		if err := os.MkdirAll(path.Dir(main+"/"+at), 0o755); err != nil {
			t.Fatal(err)
		}
		link(t, outside+"/target", main+"/"+at)
	}
	return main, strings.NewReplacer("MAIN", main, "TREE", outside+"/tree", "OUT", outside)
}

func TestDeletionThroughALink(t *testing.T) {
	main, folders := laid(t, "link")
	hit := through + main + "/link`: the deletion would follow a symlink and delete in its target. Deleting through a symlink is the owner's call: the owner must run it themselves. Deleting the link itself (`rm <link>`, no trailing slash) is allowed."
	expectBash(t, main, folders, map[string]string{
		"rm link": "", "rm -r link": "", "rm -r ./link": "", "rm -r MAIN/link": "", "mv link b": "", "rm -r dir/sub": "", "rm -r dir/": "", "rm -r link/../dir": hit, "rm -r dir/../link": "", "rm -r none/x": "", "rm a/x": "", "find link -delete": "", "ls link/": "",
		"rm -r link/": "removing `link/` " + hit, "rm -r link/.": hit, "rm -r link/sub": "removing `link/sub` " + hit, "rm -r a link/sub": hit, "rm -r dir/../link/sub": hit, "rm -r MAIN/link/sub": hit, "find link/ -delete": hit, "find link/sub -delete": hit,
		"mv link/a b": hit, "mv -t dir link/a": hit, "mv a link/b": "", "rmdir link/sub": hit, "bash -c 'rm -r link/sub'": hit, "(rm -r link/sub)": hit, "find link/sub -exec rm {} +": hit, "find link/sub -exec grep a {} +": "",
		"find -L . -delete": "`find -L`/`-H`/`-follow` with a deleting action follows symlinks: the deletion would", "find -H dir -delete": "`find -L`", "find dir -follow -delete": "`find -L`", "find -L . -name a": "", "find . -delete": "", "find . -exec rm {} +": "",
		"rm -r TREE/a": "", "rm -r OUT/target/sub": "", "rm -r ~/a": "", "rm -r TREE/../none/a": "",
	})
	link(t, main, folders.Replace("OUT/tomain"))
	expectBash(t, main, folders, map[string]string{"rm -r OUT/tomain/a": "", "rm -r OUT/tomain/link/a": ""}) // outside the project, as written
	t.Setenv("HOME", main)
	expectBash(t, main, folders, map[string]string{"rm -r ~/link/a": hit, "rm -r ~/a": ""})
}

func TestMirrorIntoALink(t *testing.T) {
	main, folders := laid(t, "link")
	into := "`rsync --delete` into `link/` " + through + main + "/link`"
	copies, inside := "`rsync` with `-L`/`--copy-links` and `--delete` copies through symlinks and deletes: the", "`rsync` with `-K`/`--keep-dirlinks` and `--delete` deletes inside symlinked directories: the"
	expectBash(t, main, folders, map[string]string{
		"rsync -a --delete dir/ link/": into, "rsync -a --delete dir/ link": into, "rsync -a --del dir/ link": into, "rsync -a --delete-after dir/ link": into, "rsync -a dir/ link/": "", "rsync -a --delete dir/ b/": "", "rsync -a --delete link": "", "rsync --delete": "",
		"rsync -aL --delete dir/ b": copies, "rsync --copy-links --delete dir/ b": copies, "rsync --copy-unsafe-links --delete dir/ b": copies, "rsync -aL dir/ b": "", "rsync -aK --delete dir/ b": inside, "rsync --keep-dirlinks --del dir/ b": inside, "rsync -aK dir/ b": "",
		"rsync -e L --delete dir/ b": "", "rsync --delete dir/ b -e link": "", "rsync -a --delete dir/ \"$D\"": "`rsync --delete` into `$D/`, " + holds, "rsync -a --delete dir/ $(pwd)/b": "`rsync --delete` into `/b/`, " + holds,
	})
}

// The words of these deletions do not show what they delete.
func TestDeletionOfAnExpandedPath(t *testing.T) {
	main, folders := laid(t, "link")
	hit := holds + main + "/link`, so the guard cannot rule out that the deletion follows a symlink and deletes in its target. Deleting"
	expectBash(t, main, folders, map[string]string{
		"rm -r dir/*": "removing `dir/*`, " + hit, "rm -r \"$D\"": "removing `$D`, " + hit, "rm -r $(pwd)/x": "removing `/x`, " + hit, "rm -r ~other/x": hit, "rm {a,b}": hit, "rm a [ab]": "removing `[ab]`, " + hit, "rm ?": hit, "rm '$D'": hit, "rm 'a`b'": hit, "find * -delete": hit,
		"rm -r a* dir/*": "removing `a*`, " + hit, "ls dir/*": "", "rm -r `pwd`/none": hit, "rm -r link/*": hit, "rm -r TREE/*": hit,
	})
	expectBash(t, folders.Replace("TREE"), folders, map[string]string{"rm -r dir/*": hit, "rm -r dir/a": ""}) // the main checkout counts too
	if err := os.Remove(main + "/link"); err != nil {
		t.Fatal(err)
	}
	link(t, folders.Replace("OUT/target"), folders.Replace("OUT/link"))
	expectBash(t, main, folders, map[string]string{
		"rm -r dir/*": "", "rm -r \"$D\"": "", "rm -r $(pwd)/x": "", "rm {a,b}": "", "cd \"$D\" && rm -r a": "", "find . -delete": "",
		"rm -r OUT/link/*": "", // not in the project: not checked, as in the Python guard
	})
	expectBash(t, folders.Replace("TREE"), folders, map[string]string{"rm -r ../link/*": "removing `../link/*` " + through + folders.Replace("OUT/link`")})
	// a link outside the session's folder that the literal part of the path goes through
	link(t, folders.Replace("OUT/target"), main+"/.claude/tmp/link")
	expectBash(t, main, folders, map[string]string{
		"rm -r .claude/tmp/link/*": holds + main + "/.claude/tmp/link`", "rm -r dir/*": "", "rm -r .claude/tmp/a?": holds,
	})
	link(t, folders.Replace("OUT/target"), folders.Replace("TREE/link"))
	for _, session := range []string{"TREE", "TREE/dir"} {
		expectBash(t, folders.Replace(session), folders, map[string]string{"rm -r dir/*": holds + folders.Replace("TREE/link`"), "rm -r TREE/link/a": through + folders.Replace("TREE/link`")})
	}
}

// A link in a folder that the search leaves out counts only where the path may lead there.
func TestLinkApart(t *testing.T) {
	for _, test := range []struct{ at, near, beside string }{
		{".claude/tmp/link", ".claude/tmp", "dir"}, {".claude/worktrees/x/link", ".claude/worktrees/x", "dir"}, {"node_modules/pkg/link", "node_modules", "dir"}, {"node_modules/pkg/node_modules/q/link", "node_modules/pkg", "dir"},
		{"dir/.venv/link", "dir/.venv", "b"}, {"dir/venv/link", "dir/venv", "b"},
	} {
		main, folders := laid(t, test.at)
		hit := holds + main + "/" + test.at + "`"
		expectBash(t, main, folders, map[string]string{
			"rm -r " + test.beside + "/*": "", "rm -r " + test.beside + "/{a,b}": "", "rm -r " + test.beside + "/a.[ch]": hit, "rm -r " + test.beside + "/.*": hit, "rm -r " + test.beside + "/$D": hit, "rm -r " + test.beside + "/`a`": hit, "rm -r " + test.beside + "/*/../x": hit, "rm -r " + test.beside + "/{a,.b}": hit,
			"rm -r " + test.near + "/a*": hit, "rm -r MAIN/" + test.near + "/*": hit, "rm -r *": hit, "rm -r \"$D\"": hit, "rm -r {dir,/b}/x": hit, "rm -r {a,b}": hit, "rm -r ~other/x": hit, "cd \"$D\"; rm -r a": hit, "rm -r a": "",
		})
	}
	main, folders := laid(t, ".claude/tmp/link")
	hit := holds + main + "/.claude/tmp/link`"
	expectBash(t, main+"/dir", folders, map[string]string{"rm -r {a,/b}/x": hit, "rm -r {a,b}": "", "rm -r '`a`'": hit})
	main, folders = laid(t, ".git/link")
	expectBash(t, main, folders, map[string]string{"rm -r *": "", "rm -r \"$D\"": "", "rm -r .git/link/a": through})
	session, folders := laid(t, "node_modules/pkg/link")
	expectBash(t, session+"/node_modules", folders, map[string]string{"rm -r ../dir/*": holds}) // the session's own folder is searched
}

// What a link points at does not matter.
func TestLinkToNothing(t *testing.T) {
	main, folders := laid(t)
	link(t, "none", main+"/dangling")
	expectBash(t, main, folders, map[string]string{"rm -r dangling/a": through, "rm dangling": "", "rm -r dir/*": holds + main + "/dangling`"})
	if err := os.Remove(main + "/dangling"); err != nil {
		t.Fatal(err)
	}
	link(t, "loop", main+"/loop")
	expectBash(t, main, folders, map[string]string{"rm -r loop/a": through, "rm loop": "", "rm -r dir/*": holds + main + "/loop`"})
}

func TestDeletionAfterACd(t *testing.T) {
	main, folders := laid(t, "link")
	ran := func(folder, link string) string {
		return runs + folder + "`, which a `cd` reached through the symlink `" + link + "`: the deletion would"
	}
	there, hidden := ran(main+"/link", main+"/link"), "removing after `cd $D`, "+holds+main+"/link`"
	expectBash(t, main, folders, map[string]string{
		"cd link && rm a": there, "cd link; rm -r a": there, "cd dir && cd ../link && rm a": there, "(cd link; rm a)": there, "for i in 1 2; do cd link; rm a; done": there, "bash -c 'cd link; rm a'": there, "pushd link; rm a": there, "cd link && ls": "", "rm a; cd link": "",
		"cd link && rm *": "removing `*`, " + holds, "cd link/sub && rm a": ran(main+"/link/sub", main+"/link"), "cd dir && rm sub/a": "", "cd link && cd .. && rm a": there, "cd link && cd - && rm a": there, "cd dir; cd -; rm a": "",
		"cd \"$D\" && rm a": hidden, "pushd \"$D\" && rm a": hidden, "cd \"$D\"; cd dir; rm a": hidden, "cd *; rm a": "removing after `cd *`, " + holds, "cd \"$(a)\"; rm a": "removing after `cd \"$(...)\"`, " + holds, "cd -P $D; rm a": hidden, "cd dir; cd $D; cd $E; rm a": hidden, "cd \"$D\" && ls": "", "rm a; cd $D": "",
		"cd \"$D\"; rm *": hidden, "ls $D; rm a": "", "cd $D dir; rm a": "removing after `cd $D dir`, ", "cd OUT; rm a": "",
	})
	link(t, main, folders.Replace("OUT/tomain"))
	expectBash(t, main, folders, map[string]string{"cd OUT/tomain && rm a": ran(folders.Replace("OUT/tomain"), folders.Replace("OUT/tomain"))})
	// where the session starts counts as chosen by the owner
	expectBash(t, folders.Replace("OUT/tomain"), folders, map[string]string{"rm a": "", "cd dir && rm sub/a": "", "cd link && rm a": runs, "cd .. && rm home/a": ""})
}

func TestLinkIntoScratch(t *testing.T) {
	main, folders := laid(t)
	in := func(prog, folder string) string {
		return "`" + prog + "` " + scratch + folder + "`). Scratch holds no symlinks, so nothing that deletes there can reach a link's target: copy the file instead, or use it where it is."
	}
	expectBash(t, main, folders, map[string]string{
		"ln -s a .claude/tmp/b": in("ln", ".claude/tmp/b"), "ln -s a .claude/tmp": in("ln", ".claude/tmp"), "ln --symbolic a .claude/tmp": in("ln", ".claude/tmp"), "ln --sym a .claude/tmp": in("ln", ".claude/tmp"), "ln -st .claude/tmp a": in("ln", ".claude/tmp"), "ln -s -t .claude/tmp a dir": in("ln", ".claude/tmp"),
		"ln -s --target-directory=.claude/tmp a": in("ln", ".claude/tmp"), "ln -s a MAIN/.claude/tmp/b": in("ln", main+"/.claude/tmp/b"), "ln -s a dir/../.claude/tmp/b": in("ln", "dir/../.claude/tmp/b"), "cd .claude/tmp && ln -s ../a": in("ln", "."), "cd .claude/tmp && ln -s ../a b": in("ln", "b"),
		"cp -s a .claude/tmp": in("cp", ".claude/tmp"), "cp --symbolic-link a .claude/tmp": in("cp", ".claude/tmp"), "cp -rs dir .claude/tmp": in("cp", ".claude/tmp"), "ln -S s -s a .claude/tmp/b": in("ln", ".claude/tmp/b"), "ln -s a dir/../.claude/tmp": in("ln", "dir/../.claude/tmp"),
		"ln a .claude/tmp/b": "", "ln -S s a .claude/tmp/b": "", "ln --s a .claude/tmp/b": "", "cd .claude/tmp && ln --s a b": "", "ln -Ss a .claude/tmp/b": "", "ln -s a b --suffix .claude/tmp": "", "cd .claude/tmp && ln -t -s a": "", "cd .claude/tmp && ln --target-directory -s a": "", "cp a .claude/tmp": "", "cp -r dir .claude/tmp": "", "cp -S s a .claude/tmp": "", "ln -s a b": "", "ln -s a .claude/tmpb": "", "ln -s .claude/tmp/a b": "", "ln -s a": "", "ln -st dir .claude/tmp/a": "", "ls -s a .claude/tmp": "",
	})
	tree := folders.Replace("TREE")
	link(t, main+"/.claude/tmp", folders.Replace("OUT/short"))
	expectBash(t, tree, folders, map[string]string{"ln -s a .claude/tmp/b": in("ln", ".claude/tmp/b"), "ln -s a MAIN/.claude/tmp/b": in("ln", main+"/.claude/tmp/b"), "ln -s a OUT/short/b": in("ln", folders.Replace("OUT/short/b")), "ln -s a dir/b": ""})
	p := Project{worktree: "/at/worktree", checkout: "/at/checkout", top: "/real/worktree", main: "/real/checkout", scratch: "s"}
	for path, want := range map[string]bool{
		"/at/worktree/s/a": true, "/at/checkout/s/a": true, "/real/worktree/s/a": true, "/real/checkout/s": true, "/real/checkout/sa": false, "/real/s/a": false,
	} {
		if p.inScratch(path, "/") != want {
			t.Errorf("%s in scratch: want %v", path, want)
		}
	}
}

// Under scratch the refusal names the command that deletes there.
func TestHintUnderScratch(t *testing.T) {
	const hint = " is allowed. Under scratch, `nonslop scratch rm <path>` deletes without following symlinks."
	main, folders := laid(t, ".claude/tmp/link")
	expectBash(t, main, folders, map[string]string{"rm -r .claude/tmp/link/a": hint, "rm -r .claude/tmp/a*": hint, "rm -r a .claude/tmp/*": hint})
	for _, command := range []string{"rm -r dir/$D", "cd .claude/tmp/link; rm a", "find -L . -delete"} {
		if got := bashAt(main, command); got == "" || strings.Contains(got, hint) {
			t.Errorf("%s: %q", command, got)
		}
	}
}

// A path that cannot be looked at is no path without a link.
func TestPathThatCannotBeChecked(t *testing.T) {
	main, folders := laid(t)
	for command, want := range map[string]string{
		"rm -r " + strings.Repeat("x", 300) + "/a": "File name too long", "rm -r /MAIN/dir/a": "ValueError: a path that starts with two slashes", "rm -r dir/a": "", "rm -r //MAIN/dir/a": "", "rm -r //$(ls)": "", "cd " + strings.Repeat("x", 300) + "/a; rm a": "File name too long",
		"rm " + strings.Repeat("../", 50) + "none/a": "", "rm " + strings.Repeat("../", 50) + "none/../../a": "",
	} {
		if got := crashOf(func() { bashAt(main, folders.Replace(command)) }); want == "" && got != "" || !strings.Contains(got, want) {
			t.Errorf("%.40q: crash %q, want %q", command, got, want)
		}
	}
}

// capped lowers the number of entries that a search may list.
func capped(t *testing.T, most int) {
	old := scanCap
	t.Cleanup(func() { scanCap = old })
	scanCap = most
}

// A project that is too big to search may hold a link.
func TestSearchStopsAtTheCap(t *testing.T) {
	folder := t.TempDir()
	for i := range 9 {
		write(t, folder+"/"+strconv.Itoa(i%3)+"/"+strconv.Itoa(i), "", 0o600)
	}
	for most, want := range map[int]string{12: "", 11: tooMany, 2: tooMany, 0: tooMany} {
		capped(t, most)
		l := &links{deadline: time.Now().Add(time.Minute)}
		if got, err := l.firstLink(false, []string{folder}, ""); got != want || err != nil {
			t.Errorf("12 entries, %d allowed: %q, %v, want %q", most, got, err, want)
		}
	}
	main, folders := laid(t)
	capped(t, 1)
	expectBash(t, main, folders, map[string]string{
		"rm -r \"$D\"": "removing `$D`, which the shell expands, in a project with more than 1 " + full + " that the deletion follows", "cd $D; rm a": "removing after `cd $D`, which the shell expands, in a project with more than 1 " + full, "rm -r a": "",
	})
}

func TestSearchOfAsManyAsTheCap(t *testing.T) {
	folder := t.TempDir()
	search := func() string {
		link, err := (&links{deadline: time.Now().Add(time.Minute)}).firstLink(false, []string{folder}, "")
		if err != nil {
			t.Error(err)
		}
		return link
	}
	for i := range 200_000 {
		file, err := os.Create(folder + "/" + strconv.Itoa(i))
		if err != nil {
			t.Fatal(err)
		}
		file.Close()
	}
	if got := search(); got != "" {
		t.Errorf("200,000 entries: %q", got)
	}
	write(t, folder+"/a", "", 0o600)
	if got := search(); got != tooMany {
		t.Errorf("200,001 entries: %q", got)
	}
}

// Out of time, a search has not shown that there is no link, and a check has not allowed the call.
func TestCheckPastTheDeadline(t *testing.T) {
	main, _ := laid(t)
	here := func() (*Project, error) { return FindProject(main, main, ".claude/tmp") }
	l := &links{here: here, start: main, deadline: time.Now().Add(-time.Second), found: map[string]string{}}
	place := shell.Place{Folder: main}
	if got, err := l.follows("removing", []shell.Word{{Text: "$D"}}, place); err != nil || !strings.Contains(got, full) {
		t.Errorf("the search: %q, %v", got, err)
	}
	if got, err := l.follows("removing", []shell.Word{{Text: "a"}}, place); got != "" || !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("the paths: %q, %v", got, err)
	}
	if got, err := l.intoScratch("ln", []string{"a"}, main); got != "" || !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("the links: %q, %v", got, err)
	}
}

// Without the project no check can be made.
func TestCheckWithoutAProject(t *testing.T) {
	gone, root := errors.New("git is gone"), shell.Place{Folder: "/"}
	l := &links{here: func() (*Project, error) { return nil, gone }, start: "/", deadline: time.Now().Add(time.Minute), found: map[string]string{}}
	for what, run := range map[string]func() (string, error){
		"a pattern":      func() (string, error) { return l.follows("removing", []shell.Word{{Text: "*"}}, root) },
		"a whole path":   func() (string, error) { return l.follows("removing", []shell.Word{{Text: "/a"}}, root) },
		"a refused path": func() (string, error) { return l.refused("removing", "", "a", root) },
		"a new link":     func() (string, error) { return l.intoScratch("ln", []string{"a"}, "/") },
	} {
		if _, err := run(); err != gone {
			t.Errorf("%s: %v", what, err)
		}
	}
}

// One search serves the whole call.
func TestSearchRunsOnce(t *testing.T) {
	main, _ := laid(t, "node_modules/pkg/link")
	here := func() (*Project, error) { return FindProject(main, main, ".claude/tmp") }
	l := &links{here: here, start: main, deadline: time.Now().Add(time.Minute), found: map[string]string{}}
	for range 3 {
		if got, err := l.inProject([]string{main + "/dir"}); got != "" || err != nil {
			t.Errorf("beside the link: %q, %v", got, err)
		}
	}
	scanned := l.scanned
	if got, err := l.inProject([]string{anywhere}); got != main+"/node_modules/pkg/link" || err != nil {
		t.Errorf("anywhere: %q, %v", got, err)
	}
	fresh := &links{deadline: l.deadline}
	if got, err := fresh.firstLink(true, []string{main}, ".claude/tmp"); got != "" || err != nil || fresh.scanned != scanned {
		t.Errorf("%q, %v; three searches list %d entries, one %d", got, err, scanned, fresh.scanned)
	}
}

// What is no folder is not opened: a pipe would hold the search until something writes to it.
func TestSearchPassesAPipe(t *testing.T) {
	main, _ := laid(t)
	if err := syscall.Mkfifo(main+"/dir/pipe", 0o600); err != nil {
		t.Fatal(err)
	}
	done := make(chan string, 1)
	go func() { done <- bashAt(main, `rm -r "$D"`) }()
	select {
	case got := <-done:
		if got != "" {
			t.Error(got)
		}
	case <-time.After(20 * time.Second):
		t.Fatal("the search waits for the pipe")
	}
}

// A folder that cannot be opened is passed over. One whose list breaks off, here a file, may hold a link that is not seen.
func TestSearchOfWhatCannotBeListed(t *testing.T) {
	folder := t.TempDir()
	write(t, folder+"/file", "", 0o600)
	for root, fails := range map[string]bool{"": false, folder + "/gone": false, folder: false, t.TempDir(): false, folder + "/file": true} {
		l := &links{here: func() (*Project, error) { return &Project{checkout: root}, nil }, deadline: time.Now().Add(time.Minute), found: map[string]string{}}
		if got, err := l.inProject([]string{anywhere}); got != "" || err != nil != fails {
			t.Errorf("%s: %q, %v, want an error: %v", root, got, err, fails)
		}
	}
	apart := &links{here: func() (*Project, error) { return &Project{}, nil }, deadline: time.Now().Add(time.Minute), found: map[string]string{}, apart: []string{folder + "/file"}}
	if _, err := apart.inProject([]string{anywhere}); err == nil {
		t.Error("a folder apart whose list breaks off passes")
	}
}

// A command that deletes by plain names asks git no more than it did before this rule, and nothing if it deletes nothing.
func TestPlainDeletionStartsNoMoreGit(t *testing.T) {
	main, _ := laid(t, "link")
	real, err := exec.LookPath("git")
	if err != nil {
		t.Fatal(err)
	}
	calls := fakeGit(t, "exec '"+real+"' \"$@\"")
	for _, test := range []struct {
		command string
		want    int
	}{{"ls", 0}, {"rm a", 1}} { // the one call finds the project, for the rule about git's records
		if got := bashAt(main, test.command); got != "" {
			t.Errorf("%s: %q", test.command, got)
		}
		if text, _ := os.ReadFile(calls); strings.Count(string(text), "call") != test.want {
			t.Errorf("%s: git calls %q, want %d", test.command, text, test.want)
		}
	}
}
