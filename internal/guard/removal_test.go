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

// What the guard says of a worktree.
const (
	changed  = "` has uncommitted changes; removing it deletes them. Commit and push them from that worktree."
	stranded = "` has commits that are on no remote; removing it can strand them. Push its branch first."
	unread   = "` took too long, so it was not checked. Remove one worktree per call."
	kept     = "` holds nonslop's slice records, and a slice is still open. Delete what you made in scratch with `nonslop scratch rm <path>`, and finished slices' leftovers with `nonslop clean`."
)

// committer returns what commits a new empty file in a folder.
func committer(t *testing.T) func(folder, file, message string) {
	return func(folder, file, message string) {
		t.Helper()
		write(t, folder+"/"+file, "", 0o600)
		git(t, folder, "add", file)
		git(t, folder, "commit", "-qm", message)
	}
}

// grove returns a checkout whose origin has its work, with worktrees named after their state, and the folders MAIN, TREES
// and OUT that commands name.
func grove(t *testing.T) (main string, folders *strings.Replacer) {
	t.Helper()
	main, outside := wired(t, ""), t.TempDir()
	trees := main + "/.claude/worktrees"
	machineToml(t, "")
	t.Setenv("HOME", outside+"/home")
	t.Setenv("CDPATH", "")
	t.Setenv("CLAUDE_PLUGIN_ROOT", outside+"/plugin")
	git(t, outside, "init", "-q", "--bare", "-b", "trunk", "origin.git")
	git(t, main, "init", "-q", "-b", "trunk")
	git(t, main, "remote", "add", "origin", outside+"/origin.git")
	write(t, main+"/.gitignore", ".claude\n", 0o600)
	git(t, main, "add", ".")
	git(t, main, "commit", "-qm", "base")
	for _, tree := range []string{"clean", "changed", "untracked", "ahead", "squashed", "pushed", "sub/deep"} {
		git(t, main, "worktree", "add", "-q", "-b", tree, trees+"/"+tree)
	}
	git(t, main, "worktree", "add", "-q", "--detach", trees+"/detached")
	git(t, main, "worktree", "add", "-q", "-b", "beside", outside+"/beside")
	write(t, trees+"/changed/"+config.Name, "[env]\n", 0o600)
	write(t, trees+"/untracked/new", "", 0o600)
	write(t, trees+"/ahead/new", "", 0o600)
	commit := committer(t)
	commit(trees+"/ahead", "new", "work")
	commit(outside+"/beside", "new", "work")
	commit(trees+"/pushed", "work", "work")
	git(t, main, "push", "-q", "origin", "pushed")
	commit(trees+"/squashed", "done", "work")
	commit(main, "done", "the same content, squashed")
	git(t, main, "push", "-q", "origin", "trunk")
	git(t, main, "remote", "set-head", "origin", "trunk")
	commit(main, "later", "the default branch goes on")
	git(t, main, "push", "-q", "origin", "trunk")
	git(t, outside, "init", "-q", "other")
	git(t, outside+"/other", "commit", "-qm", "base", "--allow-empty")
	git(t, outside+"/other", "worktree", "add", "-q", "-b", "a", outside+"/foreign")
	write(t, outside+"/gone/.git", "gitdir: "+outside+"/none\n", 0o600)
	write(t, main+"/build/x", "", 0o600)
	link(t, trees+"/ahead", outside+"/link")
	return main, strings.NewReplacer("MAIN", main, "TREES", trees, "OUT", outside)
}

func TestRemovalOfAWorktree(t *testing.T) {
	main, folders := grove(t)
	ahead, dirty := folders.Replace("worktree `TREES/ahead")+stranded, folders.Replace("worktree `TREES/changed")+changed
	expectBash(t, main, folders, map[string]string{
		"rm -r .claude/worktrees/clean": "", "rm -r .claude/worktrees/squashed": "", "rm -r .claude/worktrees/pushed": "", "rm -r .claude/worktrees/detached": "", "rm -r build": "", "rm build/x": "", "rm -r gone": "", "ls .claude/worktrees/ahead": "",
		"rm -r .claude/worktrees/ahead": ahead, "rm -r .claude/worktrees/changed": dirty, "rm -r .claude/worktrees/untracked": changed, "rmdir .claude/worktrees/ahead": ahead, "mv .claude/worktrees/ahead a": ahead, "mv a .claude/worktrees/ahead": "",
		"rm -rf -- TREES/ahead": ahead, "rm -r /TREES/ahead": ahead, "rm -r build .claude/worktrees/ahead": ahead, "rm -r .claude/worktrees/ahead/": ahead, "rm -r build/../.claude/worktrees/ahead": ahead, "rm -r OUT/link": ahead,
		// a folder above the worktrees, and one in them
		"rm -r .claude": "has ", "rm -r .claude/worktrees": "has ", "rm -r TREES/../..": "has ", "rm -r .claude/worktrees/ahead/new": "", "rm -r .claude/worktrees/sub": "",
		"rm -r .claude/worktrees/a*": ahead, "rm -r .claude/worktrees/c[h]*": dirty, "rm -r .claude/worktrees/*": "has ", "rm -r .claude/worktrees/x*": "", "rm -r *": "",
		// worktrees beside the checkout, and of another repository, which git does not list here
		"rm -r OUT/beside": folders.Replace("OUT/beside") + stranded, "rm -r OUT/foreign": folders.Replace("OUT/foreign") + stranded, "rm -r OUT/gone": "", "rm -r OUT": "has ",
		"mv -t OUT .claude/worktrees/ahead": ahead, "find .claude/worktrees/ahead -name x": "", "find .claude/worktrees/ahead -delete": ahead, "find .claude/worktrees/ahead -exec rm {} +": ahead,
		"cd .claude/worktrees; rm -r ahead": ahead, "cd .claude/worktrees && rm -r ahead": ahead, "cd .claude/worktrees && rm -r clean": "", "cd .claude/worktrees/ahead && rm -r .": ahead, "cd .claude/worktrees/ahead; rm new": "",
		"ls; bash -c 'rm -r .claude/worktrees/ahead'": ahead,
		// git's own command: as the words name it
		"git worktree remove .claude/worktrees/clean": "", "git worktree remove .claude/worktrees/ahead": "worktree `.claude/worktrees/ahead" + stranded, "git worktree remove --force TREES/clean TREES/changed": dirty,
		"git -C .claude worktree remove worktrees/ahead": "worktree `worktrees/ahead" + stranded, "git worktree remove gone": "", "git worktree list": "", "git worktree": "", "git worktree remove": "", "git worktree prune ahead": "",
		"git worktree add .claude/worktrees/ahead": "", "git worktree remove -f OUT/gone": "",
	})
	// find deletes files in the worktree where it runs, rm the worktree itself
	expectBash(t, folders.Replace("TREES/ahead"), folders, map[string]string{
		"find . -name '*.pyc' -delete": "", "find -delete": "", "find TREES/changed -delete": dirty, "rm -r .": ahead, "cd ..; rm -r ahead": ahead,
	})
	t.Setenv("HOME", folders.Replace("TREES"))
	expectBash(t, main, folders, map[string]string{"rm -r ~/ahead": ahead, "rm -r $HOME/ahead": ahead, "rm -r ~/clean": "", "rm -r ~": "has "})
}

// The words of these commands do not show what they remove.
func TestHiddenRemoval(t *testing.T) {
	main, folders := grove(t)
	for _, tree := range []string{"clean", "sub/deep", "detached", "squashed", "pushed"} {
		git(t, main, "worktree", "remove", folders.Replace("TREES/"+tree))
	}
	git(t, main, "worktree", "remove", "--force", folders.Replace("TREES/changed"))
	git(t, main, "worktree", "remove", "--force", folders.Replace("TREES/untracked"))
	refusal := func(prog string) string {
		return folders.Replace("`" + prog + "` here takes its paths from xargs or a variable, in a command that names .claude/worktrees, and worktree `TREES/ahead" + stranded + " Name the paths literally.")
	}
	expectBash(t, main, folders, map[string]string{
		"ls .claude/worktrees | xargs rm -r": refusal("rm"), "W=.claude/worktrees/ahead; rm -r $W": refusal("rm"), "D=.claude/worktrees; mv \"$D/ahead\" a": refusal("mv"), "ls | xargs rm -r": "", "rm -r $W": "", "ls .claude/worktrees | xargs ls": "",
		"cd .claude/worktrees; rm -r $W": refusal("rm"), "bash -c 'rm $W' .claude/worktrees": refusal("rm"),
		// the command ends up in the one worktree that it names
		"cd .claude/worktrees/ahead && ls | xargs rm": "", "cd .claude/worktrees/ahead/; find . | xargs rm": "", "cd .claude/worktrees/ahead && cd .. && ls | xargs rm": refusal("rm"),
		"cd .claude/worktrees/ahead && ls .claude/worktrees/b | xargs rm": refusal("rm"), "ls .claude/worktrees/ahead | xargs rm": refusal("rm"), "cd .claude/worktrees/ahead; git switch b; cd ../..; ls | xargs rm": refusal("rm"),
		"cd .claude/worktrees/ahead; git switch b; cd ../../..; ls | xargs rm": refusal("rm"), "bash <<E\nls .claude/worktrees | xargs rm\nE": refusal("rm"),
	})
	link(t, main, folders.Replace("OUT/main"))
	expectBash(t, folders.Replace("OUT/main"), folders, map[string]string{"cd .claude/worktrees/ahead && ls | xargs rm": "", "ls .claude/worktrees | xargs rm": refusal("rm")})
	expectBash(t, folders.Replace("TREES/ahead"), folders, map[string]string{"ls .claude/worktrees | xargs rm": refusal("rm"), "ls TREES/ahead | xargs rm": ""})
}

// Without git, or with one that fails, nothing is known of a worktree, and the call passes as in the Python guard.
func TestRemovalWithAGitThatFails(t *testing.T) {
	main, folders := grove(t)
	fakeGit(t, "exit 1")
	expectBash(t, main, folders, map[string]string{"rm -r .claude/worktrees/ahead": "", "rm -r .claude/worktrees": ""})
}

// A worktree whose branch has no remote is ahead of it, and one commit that cannot be compared is not merged.
func TestRemovalWithoutARemote(t *testing.T) {
	_, tree := worktree(t)
	machineToml(t, "")
	t.Setenv("HOME", t.TempDir())
	expectBash(t, tree, strings.NewReplacer(), map[string]string{"rm -r ../w": stranded, "git worktree remove .": stranded})
}

// Judging many worktrees asks git once for their list.
func TestRemovalOfManyWorktrees(t *testing.T) {
	main := wired(t, "")
	machineToml(t, "")
	var list []string
	for i := range 50 {
		tree := main + "/.claude/worktrees/" + strings.Repeat("w", i+1)
		write(t, tree+"/.git", "", 0o600)
		list = append(list, "echo 'worktree "+tree+"'")
	}
	calls := fakeGit(t, "case $1 in worktree) "+strings.Join(list, ";")+";; esac")
	if got := bashAt(main, "rm -r .claude/worktrees"); got != "" {
		t.Error(got)
	}
	// the project, the list, and two about each worktree
	if text, _ := os.ReadFile(calls); strings.Count(string(text), "call") != 1+1+2*50 {
		t.Errorf("%d git calls", strings.Count(string(text), "call"))
	}
	// one that is named and listed is judged once
	calls = fakeGit(t, "case $1 in worktree) "+list[0]+";; esac")
	if got := bashAt(main, "rmdir .claude/worktrees/w"); got != "" {
		t.Error(got)
	}
	if text, _ := os.ReadFile(calls); string(text) != strings.Repeat("call\n", 1+1+2) {
		t.Errorf("one worktree: git calls %q", text)
	}
}

// git may know a worktree by a path that leads through a link.
func TestRemovalOfAWorktreeListedByALink(t *testing.T) {
	main, folders := grove(t)
	fakeGit(t, folders.Replace("case $1 in worktree) echo 'worktree OUT/link';; status) echo M;; esac"))
	expectBash(t, main, folders, map[string]string{"rm -r .claude/worktrees": folders.Replace("TREES/ahead") + changed})
}

func TestRemovalOfTheRecords(t *testing.T) {
	main, folders := grove(t)
	records := main + "/.claude/tmp/nonslop/slices"
	write(t, main+"/.claude/tmp/mine/a", "", 0o600)
	// links lets use run with two links in the checkout, which the symlink rule would refuse patterns for
	links := func(use func()) {
		t.Helper()
		link(t, main+"/.claude/tmp", main+"/link")
		link(t, "loop", main+"/loop")
		use()
		if err := errors.Join(os.Remove(main+"/link"), os.Remove(main+"/loop")); err != nil {
			t.Fatal(err)
		}
	}
	commands := map[string]string{
		"rm -r .claude/tmp": kept, "rm -rf .claude/tmp/": kept, "rm -R .claude/tmp/nonslop": kept, "rm --recursive MAIN/.claude/tmp/nonslop/slices": kept, "rm --rec .claude/tmp": kept, "mv .claude/tmp a": kept, "mv -t a .claude/tmp": kept,
		"rm -r .claude/t*": kept, "rm -r .claude/tmp/*": kept, "rm -r build .claude/tmp": kept, "cd .claude; rm -r tmp": kept, "rm -r .claude/tmp/mine/..": kept,
	}
	pass := map[string]string{
		"rm -r .claude/tmp/mine": "", "rm .claude/tmp": "", "rm -f .claude/tmp": "", "rmdir .claude/tmp": "", "mv a .claude/tmp": "", "rm -r .claude/tmp/m*": "", "rm -r .claude/x*": "", "ls -r .claude/tmp": "",
	}
	linked := map[string]string{
		"rm -r link/": kept, "rm -r loop": "", "rm -r loop/x": "goes through the symlink `" + main + "/loop`", "rm -r link": "", "mv link a": "",
	}
	allowed := func() {
		t.Helper()
		links(func() {
			expectBash(t, main, folders, map[string]string{"rm -r link/": "goes through the symlink `" + main + "/link`"})
		})
		none := map[string]string{}
		for command := range commands {
			none[command] = ""
		}
		delete(none, "rm -R .claude/tmp/nonslop") // the state of nonslop, which the path rule holds
		delete(none, "rm --recursive MAIN/.claude/tmp/nonslop/slices")
		delete(none, "rm -r .claude/tmp/*")
		expectBash(t, main, folders, none)
	}
	allowed()
	for _, status := range []string{"open", "blocked", "released"} {
		write(t, records+"/a.json", `{"branch": "a", "status": "`+status+`"}`, 0o600)
		expectBash(t, main, folders, commands)
		expectBash(t, main, folders, pass)
		links(func() { expectBash(t, main, folders, linked) })
	}
	expectBash(t, folders.Replace("TREES/clean"), folders, map[string]string{"rm -r ../../tmp": kept, "rm -r .claude/tmp": ""})
	write(t, records+"/a.json", `{"branch": "a", "status": "merged"}`, 0o600)
	allowed()
	// nobody types a NUL, so a pattern with one is not looked at further: it matches nothing
	if got := bashAt(main, "find .\x00claude/t* -delete"); got != "" {
		t.Errorf("a pattern with a NUL: %q", got)
	}
}

// A cloud session starts in the folder above its one project, outside any repository.
func TestRemovalFromAboveTheProject(t *testing.T) {
	_, folders := grove(t)
	parent := t.TempDir()
	project := parent + "/proj"
	dirty := project + "/.claude/worktrees/dirty"
	write(t, project+"/"+config.Name, "", 0o600)
	write(t, project+"/src/a", "", 0o600)
	write(t, project+"/.claude/tmp/nonslop/slices/a.json", `{"branch": "a", "status": "open"}`, 0o600)
	git(t, project, "init", "-q")
	git(t, project, "commit", "-qm", "base", "--allow-empty")
	git(t, project, "worktree", "add", "-q", "-b", "dirty", dirty)
	write(t, dirty+"/new", "", 0o600)
	refused := "`rm` here takes its paths from xargs or a variable, in a command that names .claude/worktrees, and worktree `" + dirty + changed + " Name the paths literally."
	expectBash(t, parent, folders, map[string]string{
		"cd proj/.claude/worktrees && ls | xargs rm -rf": refused, "cd proj/.claude/worktrees; ls | xargs rm -rf": refused, "cd proj/.claude/worktrees && for d in *; do rm -rf \"$d\"; done": refused,
		"cd proj/.claude/worktrees && W=dirty && rm -rf \"$W\"": refused, "cd proj/src && ls ../.claude/worktrees | xargs rm -rf": refused, "W=proj/.claude/worktrees/dirty; cd proj/src; rm -rf \"../../$W\"": refused,
		"rm -r proj/.claude/worktrees/dirty": changed, "cd proj/.claude/worktrees/dirty && ls | xargs rm": "", "cd proj/src && ls | xargs rm": "",
	})
	expectBash(t, project+"/src", folders, map[string]string{"ls ../.claude/worktrees | xargs rm -rf": refused, "rm -r ../.claude/tmp": kept, "rm -r ../src": ""})
}

// A child that git leaves behind may hold its output open for longer than the guard waits. What git said counts.
func TestRemovalWithAGitThatLeavesAChild(t *testing.T) {
	main, folders := grove(t)
	fakeGit(t, "case $1 in status) echo M; sleep 3 & ;; esac")
	expectBash(t, main, folders, map[string]string{"rm -r .claude/worktrees/ahead": changed})
}

// The records are in the scratch folder of the config, which may be a link, and the path of the project may look like a
// pattern.
func TestRemovalOfTheRecordsElsewhere(t *testing.T) {
	machineToml(t, "")
	t.Setenv("HOME", t.TempDir())
	main := t.TempDir() + "/a[b]"
	write(t, main+"/"+config.Name, "[env]\nscratch = \"tmp\"\n", 0o600)
	git(t, main, "init", "-q")
	write(t, main+"/real/slices/a.json", `{"branch": "a", "status": "open"}`, 0o600)
	write(t, main+"/tmp/mine", "", 0o600)
	link(t, main+"/real", main+"/tmp/nonslop")
	expectBash(t, main, strings.NewReplacer("MAIN", main), map[string]string{"rm -r real": kept, "rm -r MAIN/real": kept, "rm -r tmp": "", "rm -r .claude/tmp": "", "mv real a": kept})
	// whether there are records cannot be told
	write(t, main+"/"+config.Name, "[env]\nscratch = \""+strings.Repeat("x", 300)+"\"\n", 0o600)
	if got := crashOf(func() { bashAt(main, "rm -r a") }); !strings.Contains(got, "File name too long") {
		t.Errorf("a scratch folder whose name is too long: %q", got)
	}
}

// Each step past the deadline refuses the call.
func TestRemovalPastTheDeadline(t *testing.T) {
	main, folders := grove(t)
	before := time.Now().Add(-time.Second)
	asked := func(time.Duration, string, ...string) (string, bool) { return "", false }
	here := func() (*Project, error) { return &Project{main: main}, nil }
	r := removals{"rm " + shell.Trees, []string{main}, here, before, asked, map[string][]string{}}
	if hit, err := r.unsaved("x", main); hit != "checking worktree `x"+unread || err != nil {
		t.Errorf("unsaved: %q, %v", hit, err)
	}
	for step, run := range map[string]func() (string, error){
		"a list that git gives too late": func() (string, error) { return r.worktrees("rm", ".claude/worktrees", main) },
		"a pattern":                      func() (string, error) { return r.worktrees("rm", "*", main) },
		"hidden":                         func() (string, error) { return r.hidden("rm", main) },
	} {
		clear(r.listed)
		if hit, err := run(); hit != "" || !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s: %q, %v", step, hit, err)
		}
	}
	found, err := shell.Commands("rm -r .claude/worktrees/ahead", time.Now().Add(time.Minute))
	if err != nil {
		t.Fatal(err)
	}
	walk := shell.Walk{Places: []shell.Place{{Folder: main}}}
	if _, _, err := RemovalReason("", found, walk, here, before, asked); !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("the next place: %v", err)
	}
	judged := func(*shell.Simple) visit {
		return func(shell.Place) (string, string, error) { return "rule", "judged after the deadline", nil }
	}
	if _, hit, err := eachPart(found, walk, before, judged); hit != "" || !errors.Is(err, shell.ErrOutOfTime) {
		t.Errorf("a place: %q, %v", hit, err)
	}
	// the time of all git calls ends while git is asked about the worktree
	defer func(old time.Duration) { gitLimit = old }(gitLimit)
	gitLimit = time.Second
	fakeGit(t, "case $1 in status) exec sleep 60;; rev-parse) echo /x/.git; echo /x;; esac")
	if got := bashAt(main, "rm -r .claude/worktrees/ahead"); got != folders.Replace("checking worktree `TREES/ahead")+unread {
		t.Errorf("git hangs: %q", got)
	}
}

// The line of the default branch may take as long as is left, and without an answer of git the work is not merged.
func TestOnDefault(t *testing.T) {
	_, folders := grove(t)
	config.GitDeadline = time.Time{}
	for unanswered, want := range map[string]bool{"": true, "rev-parse": false, "log": false} {
		var last time.Duration
		r := removals{deadline: time.Now().Add(10 * time.Second), git: func(limit time.Duration, cwd string, args ...string) (string, bool) {
			last = limit
			out, ok := config.Git(limit, cwd, args...)
			return out, ok && args[0] != unanswered
		}}
		if got := r.onDefault(folders.Replace("TREES/squashed")); got != want {
			t.Errorf("without %q: %v", unanswered, got)
		}
		if unanswered != "rev-parse" && last > 10*time.Second {
			t.Errorf("without %q: a limit of %v", unanswered, last)
		}
	}
}

// Only the first-parent line of origin's branch has merged work: a commit that a merge brought along does not count, nor
// one of the local branch that is not pushed.
func TestNotOnDefault(t *testing.T) {
	main, folders := grove(t)
	commit := committer(t)
	twin := func(name, file string) string {
		git(t, main, "worktree", "add", "-q", "-b", name, folders.Replace("TREES/"+name))
		commit(folders.Replace("TREES/"+name), file, "the same content")
		return folders.Replace("worktree `TREES/"+name) + stranded
	}
	merged := twin("merged", "side")
	git(t, main, "switch", "-q", "-c", "side")
	commit(main, "side", "work")
	git(t, main, "switch", "-q", "trunk")
	commit(main, "other", "the default branch goes on")
	git(t, main, "merge", "-q", "--no-ff", "-m", "merge", "side")
	git(t, main, "push", "-q", "origin", "trunk")
	local := twin("local", "here")
	commit(main, "here", "not pushed")
	expectBash(t, main, folders, map[string]string{"rm -r TREES/merged": merged, "rm -r TREES/local": local})
}
