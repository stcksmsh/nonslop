package guard

import (
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path"
	"slices"
	"strings"
	"syscall"
	"time"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	shellSigns = "$`*?[{"   // in a path, quoted or not, they may mean that the shell expands it
	tooMany    = "too many" // where a link would be: the project was not searched to the end
	anywhere   = ""         // where an expanded path may lead
)

// scanCap is how many entries of the project one command may list to find a link. A test lowers it.
var scanCap = 200_000

// links refuses to delete through a symlink, and to make one in the scratch folder.
type links struct {
	here     func() (*Project, error)
	start    string // the folder of the call
	deadline time.Time
	cd       string            // the target of the first cd so far that the shell expands
	found    map[string]string // the first link in each folder that was searched, anywhere for the project
	apart    []string          // the folders that the search of the project left out
	scanned  int
}

// SymlinkReason returns why a deletion in the command may follow a symlink, or that it makes one in the scratch folder. It
// is exported for cmd/linkdump.
func SymlinkReason(found shell.Found, walk shell.Walk, here func() (*Project, error), deadline time.Time) (string, error) {
	_, hit, err := eachPart(found, walk, deadline, linksOf(walk, here, deadline))
	return hit, err
}

func linksOf(walk shell.Walk, here func() (*Project, error), deadline time.Time) judge {
	l := &links{here: here, start: walk.Places[0].Folder, deadline: deadline, found: map[string]string{}}
	return l.of
}

// of returns how to judge what part deletes or links, nil when that is nothing.
func (l *links) of(part *shell.Simple) visit {
	prog := part.Prog()
	if l.cd == "" && (prog == "cd" || prog == "pushd") {
		l.cd = expandedCd(part)
	}
	if folders := linkFolders(part); folders != nil {
		return func(place shell.Place) (string, string, error) {
			hit, err := l.intoScratch(prog, folders, place.Folder)
			return "symlink-guard", hit, err
		}
	}
	what, paths := deletion(part)
	if what == "" {
		return nil
	}
	return func(place shell.Place) (string, string, error) {
		hit, err := l.follows(what, paths, place)
		return "symlink-guard", hit, err
	}
}

// expandedCd returns the target of a cd that the shell expands, "" for any other.
func expandedCd(part *shell.Simple) string {
	operands := slices.DeleteFunc(slices.Clone(part.Argv[1:]), func(arg shell.Word) bool { return strings.HasPrefix(arg.Text, "-") })
	if !slices.ContainsFunc(operands, func(arg shell.Word) bool { return arg.Text == "" || expands(arg) }) {
		return ""
	}
	if target := strings.Join(shell.Texts(operands), " "); target != "" {
		return target
	}
	return `"$(...)"`
}

// expands reports whether the shell may make word a path that cannot be read off it. Quotes are not trusted here: a
// misread one would make a pattern look literal.
func expands(word shell.Word) bool {
	path := pypath.ExpandHome(word.Text)
	return word.Expanded || strings.HasPrefix(path, "~") || strings.ContainsAny(path, shellSigns)
}

// linkFolders returns where `ln -s` or `cp -s` makes its links, nil for any other call.
func linkFolders(part *shell.Simple) []string {
	long := map[string]string{"ln": "--symbolic", "cp": "--symbolic-link"}[part.Prog()]
	if long == "" {
		return nil
	}
	shorts, longs, operands := shell.Options(part.Argv[1:], "St", "--suffix", "--target-directory")
	if !shorts["s"] && !shell.HasLong(longs, long, 4) {
		return nil
	}
	if folders := part.OptionFolders(); len(folders) > 0 {
		return folders
	}
	if len(operands) > 1 {
		return []string{operands[len(operands)-1].Text}
	}
	return []string{"."} // with one operand, ln makes the link where it runs
}

func (l *links) intoScratch(prog string, folders []string, cwd string) (string, error) {
	p, err := l.here()
	if err != nil {
		return "", err
	}
	for _, folder := range folders {
		if time.Now().After(l.deadline) {
			return "", shell.ErrOutOfTime
		}
		if p.inScratch(folder, cwd) {
			return "`" + prog + "` here makes a symlink in the scratch directory (`" + folder + "`). Scratch holds no symlinks, so " +
				"nothing that deletes there can reach a link's target: copy the file instead, or use it where it is.", nil
		}
	}
	return "", nil
}

// inScratch reports whether raw, read from cwd, is in the scratch folder of this worktree or the main checkout, as written
// or with its links followed.
func (p *Project) inScratch(raw, cwd string) bool {
	written := shell.NormPath(pypath.Join(cwd, pypath.ExpandHome(raw)))
	real := realPath("", written)
	return slices.ContainsFunc([]string{p.worktree, p.checkout, p.top, p.main}, func(top string) bool {
		return strings.HasPrefix(below(written, top), p.scratch+"/") || strings.HasPrefix(below(real, top), p.scratch+"/")
	})
}

// deletion returns what part deletes: the start of a refusal, and the paths. Without paths, the call follows links
// whatever it deletes. It returns "" for a part that deletes nothing.
func deletion(part *shell.Simple) (what string, paths []shell.Word) {
	switch part.Prog() {
	case "rsync":
		return mirrored(part)
	case "find":
		if paths = part.RemovedWords(); paths != nil && slices.ContainsFunc(part.Argv, func(arg shell.Word) bool {
			return arg.Text == "-L" || arg.Text == "-H" || arg.Text == "-follow"
		}) {
			return "`find -L`/`-H`/`-follow` with a deleting action follows symlinks", nil
		}
	default:
		paths = part.RemovedWords()
	}
	if len(paths) == 0 {
		return "", nil
	}
	return "removing", paths
}

// mirrored is deletion for rsync, which deletes in its destination with any --delete option.
func mirrored(part *shell.Simple) (what string, paths []shell.Word) {
	shorts, longs, operands := shell.Options(part.Argv[1:], "efBTM@")
	has := func(names ...string) bool {
		return slices.ContainsFunc(longs, func(name string) bool { return slices.Contains(names, name) })
	}
	if !has("--del") && !slices.ContainsFunc(longs, func(name string) bool { return strings.HasPrefix(name, "--delete") }) {
		return "", nil
	}
	if shorts["L"] || has("--copy-links", "--copy-unsafe-links") {
		return "`rsync` with `-L`/`--copy-links` and `--delete` copies through symlinks and deletes", nil
	}
	if shorts["K"] || has("--keep-dirlinks") {
		return "`rsync` with `-K`/`--keep-dirlinks` and `--delete` deletes inside symlinked directories", nil
	}
	if len(operands) < 2 {
		return "", nil
	}
	into := operands[len(operands)-1]
	into.Text = strings.TrimRight(into.Text, "/") + "/" // rsync deletes in the folder, also behind a link
	return "`rsync --delete` into", []shell.Word{into}
}

// follows returns why the deletion of paths in place is refused.
func (l *links) follows(what string, paths []shell.Word, place shell.Place) (string, error) {
	const (
		sure   = ": the deletion would follow a symlink and delete in its target"
		unsure = ", so the guard cannot rule out that the deletion follows a symlink and deletes in its target"
	)
	if paths == nil {
		return l.refused(what, sure, "", place)
	}
	hidden, raw, err := l.hidden(paths, place)
	if err != nil {
		return "", err
	}
	if hidden != "" {
		return l.refused(what+" "+hidden, unsure, raw, place)
	}
	from, way := "/", place.Folder
	if within := below(place.Folder, l.start); within != "" {
		from, way = l.start, within
	}
	if link, err := linkOnWay(from, steps(way)); err != nil {
		return "", err
	} else if link != "" {
		return l.refused("it runs in `"+place.Folder+"`, which a `cd` reached through the symlink `"+link+"`", sure, "", place)
	}
	for _, path := range paths {
		if time.Now().After(l.deadline) {
			return "", shell.ErrOutOfTime
		}
		if link, err := l.onPath(path, place.Folder); err != nil {
			return "", err
		} else if link != "" {
			return l.refused(what+" `"+path.Text+"` goes through the symlink `"+link+"`", sure, path.Text, place)
		}
	}
	return "", nil
}

// refused is the whole refusal of a deletion. raw is the path it is about, "" for none.
func (l *links) refused(what, follow, raw string, place shell.Place) (string, error) {
	what += follow + ". Deleting through a symlink is the owner's call: the owner must run it themselves. Deleting the link " +
		"itself (`rm <link>`, no trailing slash) is allowed."
	if raw == "" {
		return what, nil
	}
	p, err := l.here()
	if err == nil && p.inScratch(raw, place.Folder) {
		what += " Under scratch, `nonslop scratch rm <path>` deletes without following symlinks."
	}
	return what, err
}

// hidden returns what the command does not show of the folder or the paths of a deletion while the project holds a link
// that it may follow, and the first such path. It returns "" when nothing is hidden, or no link is there.
func (l *links) hidden(paths []shell.Word, place shell.Place) (why, raw string, err error) {
	var reaches []string
	for _, path := range paths {
		if expands(path) {
			if reaches == nil {
				raw = path.Text
			}
			reaches = append(reaches, reach(path, place.Folder))
		}
	}
	name := "`" + raw + "`"
	if l.cd != "" { // also where place.Unknown: only such a cd leads there
		name, reaches = "after `cd "+l.cd+"`", []string{anywhere}
	}
	if reaches == nil {
		return "", "", nil
	}
	link, err := l.inProject(reaches)
	switch {
	case link == "" || err != nil:
		return "", "", err
	case link == tooMany:
		return fmt.Sprintf("%s, which the shell expands, in a project with more than %d entries, too many to check for a symlink", name, scanCap), raw, nil
	}
	return name + ", which the shell expands, while the project holds a symlink at `" + link + "`", raw, nil
}

// reach returns the folder that the paths which the shell makes of word are in: its literal leading ones. It is anywhere
// when what follows them may climb or start anew.
func reach(word shell.Word, cwd string) string {
	path := pypath.ExpandHome(word.Text)
	sign := strings.IndexAny(path, shellSigns)
	if word.Expanded || strings.HasPrefix(path, "~") || strings.HasPrefix(path, "{") && strings.Contains(path, "/") {
		return anywhere
	}
	cut := strings.LastIndexByte(path[:sign], '/') + 1
	if slices.ContainsFunc(steps(path[cut:]), func(part string) bool {
		return strings.ContainsAny(part, "$`") || part[0] == '.' || strings.Contains(part, ".") && strings.ContainsAny(part, "{[")
	}) {
		return anywhere
	}
	return shell.NormPath(pypath.Join(cwd, path[:cut]))
}

// inProject returns the first link in the main checkout or the folder of the session, "" for none. One in a folder that
// the search leaves out counts only when one of reaches may lead there.
func (l *links) inProject(reaches []string) (string, error) {
	p, err := l.here()
	if err != nil {
		return "", err
	}
	// outside a repository the first two are "", a folder that cannot be read
	if link, err := l.search("", []string{p.checkout, p.worktree, l.start}, p.scratch); link != "" || err != nil {
		return link, err
	}
	for _, apart := range l.apart {
		if slices.ContainsFunc(reaches, func(reach string) bool { return reach == anywhere || inside(reach, apart) || inside(apart, reach) }) {
			if link, err := l.search(apart, []string{apart}, ""); link != "" || err != nil {
				return link, err
			}
		}
	}
	return "", nil
}

// search returns the first link below roots, in no order, and remembers it as key. The search of the project, with the key
// "", leaves out scratch, the worktrees and installed packages, and lists them in l.apart.
func (l *links) search(key string, roots []string, scratch string) (string, error) {
	if link, known := l.found[key]; known {
		return link, nil
	}
	link, err := l.firstLink(key == "", roots, scratch)
	l.found[key] = link
	return link, err
}

func (l *links) firstLink(project bool, roots []string, scratch string) (string, error) {
	apart := func(folder string) bool {
		return slices.ContainsFunc(roots, func(root string) bool {
			return folder == pypath.Join(root, scratch) || folder == pypath.Join(root, shell.Trees)
		}) || slices.Contains([]string{"node_modules", ".venv", "venv"}, path.Base(folder)) && !slices.Contains(roots, folder)
	}
	seen := map[string]bool{}
	for todo := slices.Clone(roots); len(todo) > 0; {
		folder := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		if seen[folder] {
			continue
		}
		seen[folder] = true
		if project && apart(folder) {
			l.apart = append(l.apart, folder)
			continue
		}
		entries, err := entriesOf(folder)
		if err != nil {
			return "", err
		}
		for _, entry := range entries {
			if l.scanned++; l.scanned > scanCap || time.Now().After(l.deadline) {
				return tooMany, nil
			}
			at := pypath.Join(folder, entry.Name())
			if entry.Type()&fs.ModeSymlink != 0 {
				return at, nil
			}
			if entry.IsDir() && entry.Name() != ".git" {
				todo = append(todo, at)
			}
		}
	}
	return "", nil
}

// entriesOf returns what is in folder, in no order, and no more than it takes to be too many. A folder that cannot be
// opened has nothing to show. In one whose list breaks off, a link may be missing.
func entriesOf(folder string) ([]fs.DirEntry, error) {
	handle, err := os.Open(folder)
	if err != nil {
		return nil, nil
	}
	defer handle.Close()
	entries, err := handle.ReadDir(scanCap + 1)
	if err == io.EOF { // an empty folder
		err = nil
	}
	return entries, err
}

// onPath returns the link that a deletion of word in cwd goes through. For a path that the shell expands, its literal
// leading folders count: the search of the project does not see a link outside it. An absolute path outside the worktree
// and the main checkout is not checked.
func (l *links) onPath(word shell.Word, cwd string) (string, error) {
	path := pypath.ExpandHome(word.Text)
	stripped := strings.TrimRight(path, "/")
	parts := steps(stripped)
	if strings.HasPrefix(path, "/") {
		if strings.HasPrefix(stripped, "//") && !strings.HasPrefix(path, "///") {
			crash("ValueError", "a path that starts with two slashes may be anywhere") // as in the Python guard
		}
		p, err := l.here()
		if err != nil {
			return "", err
		}
		whole := "/" + strings.Join(parts, "/")
		if cwd = p.worktree; !inside(whole, cwd) {
			cwd = p.checkout
		}
		// outside both, nothing is left to check
		parts = steps(below(whole, cwd))
	}
	if expands(word) {
		sign := slices.IndexFunc(parts, func(part string) bool { return strings.ContainsAny(part, shellSigns) })
		return linkOnWay(cwd, parts[:max(sign, 0)])
	}
	if stripped == path && !strings.HasSuffix(path, "/.") { // the last one goes, not what it points at
		parts = parts[:max(len(parts)-1, 0)]
	}
	return linkOnWay(cwd, parts)
}

// steps splits path as the kernel walks it.
func steps(path string) []string {
	return slices.DeleteFunc(strings.Split(path, "/"), func(part string) bool { return part == "" || part == "." })
}

// linkOnWay returns the first link on the way from start along parts, "" when there is none. start itself may be one. It
// fails where it cannot tell, as in a folder that may not be searched.
func linkOnWay(start string, parts []string) (string, error) {
	at := start
	for _, part := range parts {
		if part == ".." {
			at = at[:max(strings.LastIndexByte(at, '/'), 1)]
			continue
		}
		at = pypath.Join(at, part)
		info, err := os.Lstat(at)
		if err == nil && info.Mode()&fs.ModeSymlink != 0 {
			return at, nil
		}
		if err != nil && !errors.Is(err, syscall.ENOENT) && !errors.Is(err, syscall.ENOTDIR) && !strings.ContainsRune(at, 0) {
			return "", err
		}
	}
	return "", nil
}
