package guard

import (
	"os"
	"path/filepath"
	"slices"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
	records "github.com/stcksmsh/nonslop/internal/slices"
)

const (
	gitCall = 20 * time.Second // the limit of one git call about a worktree
	logCall = 40 * time.Second // that of reading the whole line of the default branch
)

// Git runs git in a folder, as config.Git does.
type Git func(limit time.Duration, cwd string, args ...string) (out string, ok bool)

// removals refuses to take away a worktree with unsaved work, and the slice records while a slice is open.
type removals struct {
	command  string   // it holds the text of each script that it runs
	ends     []string // where its last cd may have led
	here     func() (*Project, error)
	deadline time.Time
	git      Git
	listed   map[string][]string // the worktrees that git knows in a folder
}

// RemovalReason returns the rule that a removal in the command breaks, and why. It is exported for cmd/removaldump.
func RemovalReason(command string, found shell.Found, walk shell.Walk, here func() (*Project, error), deadline time.Time, git Git) (rule, reason string, err error) {
	return eachPart(found, walk, deadline, removalsOf(command, walk, here, deadline, git))
}

func removalsOf(command string, walk shell.Walk, here func() (*Project, error), deadline time.Time, git Git) judge {
	if !config.GitDeadline.IsZero() {
		deadline = config.GitDeadline // after it every git call fails, which must not read as a worktree without changes
	}
	r := &removals{command, walk.Ends, here, deadline, git, map[string][]string{}}
	return r.of
}

// of returns how to judge what part takes away, nil when that is nothing.
func (r *removals) of(part *shell.Simple) visit {
	if call := part.GitCall(); call != nil && call.Sub.Text == "worktree" {
		_, _, words := shell.Options(call.Args, "")
		if len(words) == 0 || words[0].Text != "remove" {
			return nil
		}
		return func(place shell.Place) (string, string, error) {
			base := pypath.Join(place.Folder, call.Directory.Text)
			for _, word := range words[1:] {
				if hit, err := r.unsaved(word.Text, pypath.Join(base, word.Text)); hit != "" || err != nil {
					return "destructive-git", hit, err
				}
			}
			return "", "", nil
		}
	}
	paths := part.Removed()
	unseen := part.RemovesUnseen() && strings.Contains(r.command, shell.Trees)
	if len(paths) == 0 && !unseen {
		return nil
	}
	return func(place shell.Place) (string, string, error) {
		for _, path := range paths {
			if hit, err := r.worktrees(part.Prog(), path, place.Folder); hit != "" || err != nil {
				return "destructive-git", hit, err
			}
		}
		if unseen {
			if hit, err := r.hidden(part.Prog(), place.Folder); hit != "" || err != nil {
				return "destructive-git", hit, err
			}
		}
		hit, err := r.records(part, paths, place.Folder)
		return "path-guard", hit, err
	}
}

// worktrees returns why the worktrees at or below path may not be removed.
func (r *removals) worktrees(prog, path, cwd string) (string, error) {
	trees, err := r.under(path, cwd)
	if err != nil {
		return "", err
	}
	for _, tree := range trees {
		if prog == "find" && inside(realPath("", cwd), tree) {
			continue // deleting files in the worktree where it runs does not remove that worktree
		}
		if hit, err := r.unsaved(tree, tree); hit != "" || err != nil {
			return hit, err
		}
	}
	return "", nil
}

// hidden returns why a removal may not run whose paths the words of the command do not show, when it names the folder of
// the worktrees: it may take any of them.
func (r *removals) hidden(prog, cwd string) (string, error) {
	p, err := r.here()
	if err != nil {
		return "", err
	}
	trees, err := r.under(pypath.Join(p.main, shell.Trees), cwd)
	if err != nil {
		return "", err
	}
	named := shell.TreesNamed(r.command)
	for _, tree := range trees {
		// `cd .../.claude/worktrees/w && find . | xargs rm`: the one mention is the cd into the worktree where the command
		// ends up, so it removes files of that worktree only
		if len(named) == 1 && named[filepath.Base(tree)] &&
			!slices.ContainsFunc(r.ends, func(end string) bool { return !inside(realPath("", end), tree) }) {
			continue
		}
		if hit, err := r.unsaved(tree, tree); hit != "" || err != nil {
			return "`" + prog + "` here takes its paths from xargs or a variable, in a command that names .claude/worktrees, and " +
				hit + " Name the paths literally.", err
		}
	}
	return "", nil
}

// unsaved returns why the worktree at path, which the command calls name, may not be removed: its work would be lost.
func (r *removals) unsaved(name, path string) (string, error) {
	if dir, err := config.IsDir(path); err != nil || !dir {
		return "", err
	}
	if changes, ok := r.git(gitCall, path, "status", "--porcelain"); ok && changes != "" {
		return "worktree `" + name + "` has uncommitted changes; removing it deletes them. Commit and push them from that " +
			"worktree.", nil
	}
	ahead, ok := r.git(gitCall, path, "log", "--oneline", "HEAD", "--not", "--remotes", "-n", "1")
	if ok && ahead != "" && !r.onDefault(path) {
		return "worktree `" + name + "` has commits that are on no remote; removing it can strand them. Push its branch first.", nil
	}
	if time.Now().After(r.deadline) { // git may have failed for want of time
		return "checking worktree `" + name + "` took too long, so it was not checked. Remove one worktree per call.", nil
	}
	return "", nil
}

// onDefault reports whether the content of the worktree at path is that of a commit on origin's default branch, as after
// a squash merge. Such merges are on the first-parent line. When git does not answer in time it is not.
func (r *removals) onDefault(path string) bool {
	tree, ok := r.git(gitCall, path, "rev-parse", "HEAD^{tree}")
	if !ok || tree == "" {
		return false
	}
	branch, err := config.DefaultBranch(path)
	if err != nil {
		return false
	}
	line, ok := r.git(min(logCall, time.Until(r.deadline)), path, "log", "--first-parent", "--format=%T", "origin/"+branch)
	return ok && slices.Contains(strings.Split(line, "\n"), tree)
}

// under returns the worktrees at or below path, which may be a glob: those that git lists in cwd, and path itself when it
// is a worktree of any repository.
func (r *removals) under(path, cwd string) (found []string, err error) {
	paths, err := r.expand(path, cwd)
	if err != nil {
		return nil, err
	}
	var folders []string
	for _, path := range paths {
		if dir, err := config.IsDir(path); err != nil {
			return nil, err
		} else if !dir {
			continue
		}
		folder := realPath("", path)
		folders = append(folders, folder)
		if linked, err := config.IsFile(pypath.Join(folder, ".git")); err != nil {
			return nil, err
		} else if linked {
			found = append(found, folder)
		}
	}
	if folders == nil {
		return nil, nil
	}
	if _, asked := r.listed[cwd]; !asked {
		r.listed[cwd] = nil
		lines, _ := r.git(gitCall, cwd, "worktree", "list", "--porcelain")
		if time.Now().After(r.deadline) {
			return nil, shell.ErrOutOfTime
		}
		for line := range strings.SplitSeq(lines, "\n") {
			if tree, ok := strings.CutPrefix(line, "worktree "); ok {
				r.listed[cwd] = append(r.listed[cwd], realPath("", tree))
			}
		}
	}
	for _, tree := range r.listed[cwd] {
		if !slices.Contains(found, tree) && slices.ContainsFunc(folders, func(folder string) bool { return inside(tree, folder) }) {
			found = append(found, tree)
		}
	}
	return found, nil
}

// expand returns the paths that a word of the command stands for in cwd. As in the shell, a pattern that nothing matches
// stands for itself: the folder of the project may have a name with a `[`.
func (r *removals) expand(word, cwd string) ([]string, error) {
	path := pypath.Join(cwd, pypath.ExpandHome(word))
	if shell.IsGlob(path) {
		if strings.ContainsRune(path, 0) { // the shell drops it, so what the pattern matches is not known
			crash("ValueError", "embedded null character in path")
		}
		if found, err := shell.Glob(path, r.deadline); found != nil || err != nil {
			return found, err
		}
	}
	return []string{path}, nil
}

// records returns why `rm -r` or `mv` may not take away the slice records: a slice is still open.
func (r *removals) records(part *shell.Simple, paths []string, cwd string) (string, error) {
	shorts, longs, _ := shell.Options(part.Argv[1:], "")
	if prog := part.Prog(); prog != "mv" && (prog != "rm" || !shorts["r"] && !shorts["R"] && !shell.HasLong(longs, "--recursive", 3)) {
		return "", nil
	}
	p, err := r.here()
	if err != nil {
		return "", err
	}
	if dir, err := config.IsDir(p.records); err != nil || !dir { // it is "" outside a repository
		return "", err
	}
	folder := realPath("", p.records)
	for _, raw := range paths {
		names, err := r.expand(raw, cwd)
		if err != nil {
			return "", err
		}
		for _, name := range names {
			info, err := os.Lstat(name)
			link := err == nil && info.Mode()&os.ModeSymlink != 0 // then the link goes, not what it points at; not so for `link/`
			if !link && inside(folder, realPath("", name)) && records.AnyOpen(folder) {
				return "`" + raw + "` holds nonslop's slice records, and a slice is still open. Delete what you made in scratch with " +
					"`nonslop scratch rm <path>`, and finished slices' leftovers with `nonslop clean`.", nil
			}
		}
	}
	return "", nil
}
