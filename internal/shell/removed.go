package shell

import (
	"os"
	"slices"
	"strings"
	"time"
)

// Trees is the folder in a checkout that holds its worktrees.
const Trees = ".claude/worktrees"

var (
	removers    = []string{"rm", "rmdir", "unlink", "mv"}
	runActions  = []string{"-exec", "-execdir", "-ok", "-okdir"}
	findOptions = []string{"-H", "-L", "-P"} // these stand before the folders, as do -D and -O
	// findReaders are the programs that find may run without taking away what it found.
	findReaders = []string{"grep", "egrep", "fgrep", "rg", "ls", "cat", "head", "tail", "wc", "file", "stat", "du", "md5sum",
		"sha1sum", "sha256sum", "basename", "dirname", "realpath", "readlink", "echo", "printf"}

	findLevel = lazy(`^-O\d*$`)
)

// Removed returns the paths that s takes away: those of rm, rmdir and unlink, the sources of mv, and the folders where a
// find starts that deletes, or runs anything but a reader.
func (s *Simple) Removed() []string { return Texts(s.RemovedWords()) }

// RemovedWords is Removed with the mark on each path that held a substitution.
func (s *Simple) RemovedWords() []Word {
	prog := s.Prog()
	if prog == "find" {
		return s.searched()
	}
	if !slices.Contains(removers, prog) {
		return nil
	}
	var words []Word
	into := false // the folder that mv moves into is the value of an option
	for i := 1; i < len(s.Argv); i++ {
		arg := s.Argv[i].Text
		switch {
		case arg == "--":
			words = append(words, s.Argv[i+1:]...)
			i = len(s.Argv)
		case prog == "mv" && (arg == "--target-directory" || folderNext().MatchString(arg)):
			into = true
			i++
		case prog == "mv" && (strings.HasPrefix(arg, "--target-directory=") || folderHere().MatchString(arg)):
			into = true
		case arg == "-" || !strings.HasPrefix(arg, "-"):
			words = append(words, s.Argv[i])
		}
	}
	if prog == "mv" && !into {
		words = words[:max(len(words)-1, 0)]
	}
	return words
}

// searched returns the folders where a find starts that takes away what it finds.
func (s *Simple) searched() (starts []Word) {
	deletes := false
	for i, arg := range s.Argv {
		deletes = deletes || arg.Text == "-delete" || slices.Contains(runActions, arg.Text) && i+1 < len(s.Argv) &&
			!slices.Contains(findReaders, baseName(s.Argv[i+1].Text))
	}
	if !deletes {
		return nil
	}
	i := 1
	for ; i < len(s.Argv); i++ {
		arg := s.Argv[i].Text
		if arg == "-D" {
			i++ // its value
		} else if !slices.Contains(findOptions, arg) && !findLevel().MatchString(arg) {
			break
		}
	}
	for ; i < len(s.Argv) && strings.IndexAny(s.Argv[i].Text, "-(!") != 0; i++ {
		starts = append(starts, s.Argv[i])
	}
	if starts == nil {
		return []Word{{Text: "."}}
	}
	return starts
}

// RemovesUnseen reports whether s removes paths that its words do not show: xargs feeds them, or a variable holds them.
func (s *Simple) RemovesUnseen() bool {
	return slices.Contains(removers, s.Prog()) && (s.behindXargs() ||
		slices.ContainsFunc(s.Removed(), func(path string) bool { return strings.Contains(path, "$") }))
}

// TreesNamed returns the names of the worktrees that command mentions by their path below Trees, "" for a mention of
// Trees itself. In a path that leads through several worktrees the last one counts.
func TreesNamed(command string) map[string]bool {
	named := map[string]bool{}
	for {
		_, rest, found := strings.Cut(command, Trees)
		if !found {
			return named
		}
		command = rest
		path := rest
		if end := strings.IndexFunc(rest, func(r rune) bool { return isSpace(r) || strings.ContainsRune(`'";&|)`, r) }); end >= 0 {
			path = rest[:end]
		}
		if !strings.Contains(path, Trees) {
			name := ""
			if below, ok := strings.CutPrefix(path, "/"); ok {
				name, _, _ = strings.Cut(below, "/")
			}
			named[name] = true
		}
	}
}

// IsGlob reports whether path holds a character that the shell expands.
func IsGlob(path string) bool { return strings.ContainsAny(path, "*?[") }

// Glob returns the absolute paths that match pattern, in the order of the folders. It returns ErrOutOfTime past deadline.
func Glob(pattern string, deadline time.Time) (found []string, err error) {
	cut := strings.LastIndexByte(pattern, '/') + 1
	folders, name := []string{pattern[:cut]}, pattern[cut:]
	if IsGlob(folders[0]) {
		if folders, err = Glob(strings.TrimRight(folders[0], "/"), deadline); err != nil {
			return nil, err
		}
	}
	for _, folder := range folders {
		folder = strings.TrimSuffix(folder, "/") + "/"
		names := []string{name}
		if IsGlob(name) {
			if names, err = matching(folder, name, deadline); err != nil {
				return nil, err
			}
		}
		for _, name := range names {
			if _, err := os.Lstat(folder + name); err == nil {
				found = append(found, folder+name)
			}
		}
	}
	return found, nil
}

// matching returns the names in folder that match pattern. A hidden one needs a pattern that starts with a dot.
func matching(folder, pattern string, deadline time.Time) (names []string, err error) {
	handle, err := os.Open(folder)
	if err != nil {
		return nil, nil // no folder, or one that may not be read: nothing in it matches
	}
	defer handle.Close()
	all, _ := handle.Readdirnames(-1)
	for _, name := range all {
		if expired(deadline) {
			return nil, ErrOutOfTime
		}
		if strings.HasPrefix(name, ".") && !strings.HasPrefix(pattern, ".") {
			continue
		}
		matches, err := GlobMatches(name, pattern, deadline)
		if err != nil {
			return nil, err
		}
		if matches {
			names = append(names, name)
		}
	}
	return names, nil
}
