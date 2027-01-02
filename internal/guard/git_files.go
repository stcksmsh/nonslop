package guard

import (
	"cmp"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// writesCheckout are the subcommands that change the files or the branch of the checkout they run in.
var writesCheckout = strings.Fields(`add am apply bisect checkout checkout-index cherry-pick clean commit filter-branch merge mv
	pull read-tree rebase reset restore revert rm sparse-checkout stash switch update-index`)

// readForms are the forms of those that only read, by the first argument.
var readForms = map[string][]string{"stash": {"list", "show"}, "bisect": {"log", "view", "visualize"}, "sparse-checkout": {"list"}}

// options of a git call, as shell.Options returns them.
type options struct {
	shorts map[string]bool
	longs  []string
	words  []shell.Word
}

func (o options) long(name string) bool                 { return slices.Contains(o.longs, name) }
func (o options) hasLong(name string, minimum int) bool { return shell.HasLong(o.longs, name, minimum) }

// stands returns whether the part surely runs in the place where it is judged, and whether any such place is known.
func (g *gitCalls) stands() (sure, placed bool, err error) {
	if g.index < 0 || g.index >= len(g.parts) {
		return false, false, nil
	}
	ran, err := g.ran()
	if err != nil {
		return false, false, err
	}
	return !g.at.Unknown && slices.Contains(ran[g.index], g.at.Folder), len(ran[g.index]) > 0, nil
}

// scratchFile refuses a `git add` or `git commit` that takes a file under the scratch directory into git.
func (g *gitCalls) scratchFile(call *shell.Git, o options, place shell.Place) (string, error) {
	sub := call.Sub.Text
	if sub != "add" && sub != "commit" {
		return "", nil
	}
	where := pypath.Join(place.Folder, call.Directory.Text)
	type file struct{ name, base string }
	var files []file
	top := func() (string, error) {
		top, _, err := Roots(where)
		return cmp.Or(top, where), err
	}
	for _, word := range o.words {
		name, base := word.Text, where
		if rest, ok := strings.CutPrefix(name, ":/"); ok {
			from, err := top()
			if err != nil {
				return "", err
			}
			name, base = rest, from
		}
		files = append(files, file{name, base})
	}
	if there, err := config.IsDir(where); err != nil {
		return "", err
	} else if there && sub == "commit" {
		// what is staged goes in too, and with -a every tracked change
		asked := [][]string{{"diff", "--cached", "--name-only", "-z"}}
		if o.shorts["a"] || o.hasLong("--all", 4) {
			asked = append(asked, []string{"diff", "--name-only", "-z"})
		}
		for _, args := range asked {
			out, ok, err := config.GitAnswer(gitCall, where, args...)
			if err != nil {
				return "", err
			}
			if !ok || out == "" {
				continue
			}
			from, err := top()
			if err != nil {
				return "", err
			}
			for _, name := range strings.Split(out, "\x00") {
				if name != "" {
					files = append(files, file{name, from})
				}
			}
		}
	}
	// most calls name nothing like a scratch file: they need no question about the project
	files = slices.DeleteFunc(files, func(f file) bool {
		written := shell.NormPath(pypath.Join(f.base, pypath.ExpandHome(f.name)))
		return !strings.Contains(written+"/\n"+realPath("", written)+"/", "/"+g.scratch+"/")
	})
	if len(files) == 0 {
		return "", nil
	}
	p, err := g.here()
	if err != nil {
		return "", err
	}
	hit := slices.IndexFunc(files, func(f file) bool { return p.inScratch(f.name, f.base) })
	if hit < 0 {
		return "", nil
	}
	if own, err := g.throwaway(p, where, place.Folder); own || err != nil {
		return "", err // git adds to that repository, never to the project's
	}
	return "`" + files[hit].name + "` is in the scratch directory `" + g.scratch + "/`, which never goes into git. Scratch holds only " +
		"what can be deleted at any time: keep what must survive in the repo or the state file, unstage " +
		"the file (`git restore --staged <path>`), and delete scratch with `nonslop scratch rm <path>`.", nil
}

// throwaway reports whether where is in a repository made under the scratch directory: not the project's, nor one of its
// worktrees; or one that an earlier part of the command makes there.
func (g *gitCalls) throwaway(p *Project, where, cwd string) (bool, error) {
	if !p.inScratch(where, cwd) {
		return false, nil
	}
	top, mine, err := Roots(where)
	if err != nil {
		return false, err
	}
	if top != "" && p.inScratch(top, cwd) {
		_, project, err := Roots(p.root)
		return mine != "" && project != "" && realPath("", mine) != realPath("", project), err
	}
	return g.madeHere(p, where, cwd), nil
}

// madeHere reports whether where is in a repository that an earlier `git init` or `git clone` of this command makes under
// the scratch directory.
func (g *gitCalls) madeHere(p *Project, where, cwd string) bool {
	// the directory of this part, or the session's: a `cd` may stand on either side of the `init`
	bases := []string{cwd, g.cwd}
	if !there(g.final) { // `mkdir x && cd x`: x is not there yet
		bases = append(bases, g.final)
	}
	return slices.ContainsFunc(g.makers(), func(call *shell.Git) bool {
		_, _, words := shell.Options(call.Args, "bcjou", "--template", "--separate-git-dir", "--initial-branch", "--object-format",
			"--branch", "--depth", "--origin", "--config", "--reference")
		target := "."
		switch {
		case call.Sub.Text == "init" && len(words) > 0:
			target = words[0].Text
		case call.Sub.Text == "clone" && len(words) > 1:
			target = words[1].Text
		case call.Sub.Text == "clone" && len(words) == 1:
			from := strings.TrimRight(words[0].Text, "/")
			target = strings.TrimSuffix(from[strings.LastIndexAny(from, "/:")+1:], ".git")
		}
		return slices.ContainsFunc(bases, func(base string) bool {
			made := pypath.Join(pypath.Join(base, call.Directory.Text), pypath.ExpandHome(target))
			return p.inScratch(made, base) && inside(realPath("", where), realPath("", made))
		})
	})
}

// makers returns the calls in the parts before this one that make a repository.
func (g *gitCalls) makers() (calls []*shell.Git) {
	for _, part := range g.parts[:max(g.index, 0)] {
		if call := part.GitCall(); call != nil && (call.Sub.Text == "init" || call.Sub.Text == "clone") {
			calls = append(calls, call)
		}
	}
	return calls
}

func there(path string) bool {
	_, err := os.Stat(path)
	return err == nil
}

// mainCheckout refuses a call from a linked worktree that writes into the main checkout (`git -C`, or after a `cd`), as a file
// write there is refused. unsure is why it is refused, unless a rule with a better reason does, where git cannot tell whether it
// is such a call.
func (g *gitCalls) mainCheckout(call *shell.Git, o options, place shell.Place) (hit, unsure string, err error) {
	sub := call.Sub.Text
	if !slices.Contains(writesCheckout, sub) || o.shorts["h"] || o.long("--dry-run") || o.long("--help") || o.long("--show-current-patch") ||
		o.shorts["n"] && slices.Contains([]string{"add", "clean", "mv", "rm"}, sub) ||
		len(o.words) > 0 && slices.Contains(readForms[sub], o.words[0].Text) ||
		sub == "apply" && !o.long("--apply") && (o.long("--check") || o.long("--stat") || o.long("--numstat") || o.long("--summary")) {
		return "", "", nil
	}
	where := pypath.Join(place.Folder, pypath.ExpandHome(call.Directory.Text))
	if realPath("", where) == realPath("", g.cwd) { // its own checkout: nothing to ask git
		return "", "", nil
	}
	const open = 5 // read and enter
	if dir, err := config.IsDir(where); err != nil || !dir || syscall.Access(where, open) != nil || len(g.makers()) > 0 {
		return "", "", err
	}
	if sure, _, err := g.stands(); err != nil || !sure {
		return "", "", err
	}
	p, err := g.here()
	if err != nil || p.main != "" && p.top == p.main {
		return "", "", err
	}
	raw := cmp.Or(call.Directory.Text, place.Folder)
	top, main, err := Roots(where)
	if err != nil {
		return "", "", err
	}
	if p.main != "" {
		if top != "" && realPath("", top) == p.main {
			return p.inMain(raw), "", nil
		}
		return "", "", nil
	}
	// git names no checkout for the session, which may be in a linked worktree of the one that the call writes to
	folder, outside := g.unread()
	if outside || folder != "" && (top == "" || realPath("", top) != realPath("", main)) {
		return "", "", nil
	}
	return "", unreadable(folder) + "so `git " + sub + "` in `" + raw + "` may change the main checkout of this one.", nil
}

// unread returns the folder nearest to the session that holds a .git, for a session where git names no checkout, "" when git
// does not work at all. The session is surely outside every repository when git works and there is no such folder; otherwise it
// may be in a linked worktree.
func (g *gitCalls) unread() (folder string, outside bool) {
	if len(g.ownNames()) == 0 {
		return "", false
	}
	for folder = realPath("", g.cwd); ; folder = filepath.Dir(folder) {
		if _, err := os.Lstat(filepath.Join(folder, ".git")); err == nil || !errors.Is(err, fs.ErrNotExist) {
			return folder, false
		}
		if folder == filepath.Dir(folder) {
			return "", true
		}
	}
}

// unreadable is the start of a refusal for a session where git names no checkout.
func unreadable(folder string) string {
	if folder == "" {
		return "git does not answer, "
	}
	return "git cannot read `" + filepath.Join(folder, ".git") + "` (the repository may have pruned this worktree), "
}

// wide refuses a call that takes more than files by name: one that discards the changes in a directory, or one that adds
// everything. Not in a throwaway repository under scratch.
func (g *gitCalls) wide(call *shell.Git, o options, place shell.Place) (string, error) {
	sub := call.Sub.Text
	adds := sub == "add" || sub == "stage"
	if !adds && sub != "restore" && sub != "checkout" {
		return "", nil
	}
	if adds && (o.shorts["n"] || o.long("--dry-run")) || sub == "restore" && (o.shorts["S"] || o.hasLong("--staged", 4)) &&
		!o.shorts["W"] && !o.hasLong("--worktree", 3) {
		return "", nil
	}
	paths := o.words
	cut := slices.IndexFunc(call.Args, func(arg shell.Word) bool { return arg.Text == "--" })
	if cut >= 0 {
		paths = call.Args[cut+1:]
	}
	if len(paths) == 0 && !adds || sub == "checkout" && cut < 0 && (o.shorts["b"] || o.shorts["B"] || o.hasLong("--orphan", 4)) {
		return "", nil
	}
	sure, placed, err := g.stands()
	// Python is not sure of any place after `a && git switch b;`, and then judges the call in each
	if err != nil || placed && !sure && !g.ranBefore("git", "switch", "checkout") {
		return "", err
	}
	folder := place.Folder
	// after `mkdir x && cd x`, x is not there yet
	if !placed && !there(g.final) && g.ranBefore("mkdir") && g.ranBefore("cd") {
		folder = g.final
	}
	where := shell.NormPath(pypath.Join(folder, pypath.ExpandHome(call.Directory.Text)))
	hit, found := "", false
	for i, word := range paths {
		if word.Expanded { // a substitution may name anything
			continue
		}
		wide, err := isWide(word.Text, where, adds)
		if err != nil {
			return "", err
		}
		if !wide {
			continue
		}
		if i == 0 && sub == "checkout" && cut < 0 {
			if _, ok := g.git(gitCall, where, "rev-parse", "--verify", "-q", word.Text+"^{commit}"); ok {
				continue // a branch, not a path
			}
		}
		hit, found = word.Text, true
		break
	}
	if adds && len(paths) == 0 && (o.shorts["A"] || o.hasLong("--all", 3) || o.hasLong("--no-ignore-removal", 6)) {
		hit, found = "-A", true
	}
	if !found {
		return "", nil
	}
	p, err := g.here()
	if err != nil {
		return "", err
	}
	if own, err := g.throwaway(p, where, place.Folder); own || err != nil {
		return "", err
	}
	if adds {
		return "`git " + sub + " " + hit + "` adds everything, also what is not yours. Add the files you changed by name.", nil
	}
	return "`git " + sub + "` of `" + hit + "` discards every change in it. Restore the specific files by name.", nil
}

// ranBefore reports whether a part before this one runs prog, with one of subs when prog is git.
func (g *gitCalls) ranBefore(prog string, subs ...string) bool {
	return slices.ContainsFunc(g.parts[:max(g.index, 0)], func(part *shell.Simple) bool {
		if call := part.GitCall(); call != nil {
			return slices.Contains(subs, call.Sub.Text)
		}
		return part.Prog() == prog
	})
}

// isWide reports whether raw, a path for git in the folder where, takes more than a file by name: for adds everything in where,
// otherwise a directory, or a pattern.
func isWide(raw, where string, adds bool) (bool, error) {
	if adds && raw == "*" {
		return true, nil
	}
	path, top := strings.CutPrefix(raw, ":/")
	if !top {
		path, top = strings.CutPrefix(raw, ":(top)")
	}
	base := where
	if top {
		root, _, err := Roots(where)
		if err != nil {
			return false, err
		}
		base = cmp.Or(root, where)
	}
	if strings.HasPrefix(path, ":") { // git's other magic
		return true, nil
	}
	path = shell.NormPath(pypath.Join(base, pypath.ExpandHome(path)))
	if adds {
		return inside(where, path), nil
	}
	dir, err := config.IsDir(path)
	if err != nil {
		return false, err
	}
	if dir {
		info, err := os.Lstat(path)
		return err == nil && info.Mode()&fs.ModeSymlink == 0, nil
	}
	return strings.ContainsAny(raw, "*?[") && !there(path), nil
}
