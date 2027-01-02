package config

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"iter"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"
)

// GitDeadline is when the git calls of this process must be done. Left unset, each call gets a minute.
var GitDeadline time.Time

// Cwd returns the session's cwd as the hook input has it. An absent or empty one means the folder of this process.
func Cwd(cwd any) (string, error) {
	path, ok := cwd.(string)
	if !ok && !Empty(cwd) {
		return "", &Fault{"TypeError", fmt.Sprintf("cwd must be a string, not %T", cwd)}
	}
	if path == "" {
		var err error
		if path, err = syscall.Getwd(); err != nil { // os.Getwd prefers $PWD, which Python does not read
			return "", osFault(err, "")
		}
	}
	return clean(path), nil
}

// StartDir returns the folder a hook works from: the session's cwd as the hook input has it, or the one wired repository
// directly below it.
//
// A cloud session starts in the home folder with the repository cloned one level down.
func StartDir(cwd any) (string, error) {
	path, err := Cwd(cwd)
	if err != nil {
		return "", err
	}
	child, err := wiredChild(path)
	if err != nil || child == "" {
		return path, err
	}
	return child, nil
}

// Empty reports whether Python reads a decoded JSON value as false.
func Empty(value any) bool {
	switch v := value.(type) {
	case nil:
		return true
	case bool:
		return !v
	case string:
		return v == ""
	case float64:
		return v == 0
	case json.Number:
		number, err := v.Float64()
		return err == nil && number == 0
	case []any:
		return len(v) == 0
	case map[string]any:
		return len(v) == 0
	}
	return false
}

// wiredChild returns the one repository directly below cwd that holds a config, when neither cwd nor a
// folder above it has one or is in a repository. A nonslop checkout beside it does not count when there
// are others; with two or more left, none is picked.
func wiredChild(cwd string) (string, error) {
	if path, err := find(cwd); err != nil || path != "" {
		return "", err
	}
	if top, err := repository(cwd); err != nil || top != "" {
		return "", err
	}
	if strings.ContainsRune(cwd, 0) {
		return "", &Fault{"ValueError", "embedded null character in path"}
	}
	entries, err := os.ReadDir(cwd)
	if err != nil {
		return "", nil
	}
	var wired []string
	for _, entry := range entries {
		child := join(cwd, entry.Name())
		ok, err := IsDir(child)
		if ok && err == nil {
			ok, err = exists(join(child, ".git"))
		}
		if ok && err == nil {
			ok, err = IsFile(join(child, Name))
		}
		if err != nil {
			return "", nil // as in Python, one unreadable folder means no pick
		}
		if ok {
			wired = append(wired, child)
		}
	}
	if len(wired) > 1 {
		var others []string
		for _, child := range wired {
			if !isNonslopCheckout(child) {
				others = append(others, child)
			}
		}
		wired = others
	}
	if len(wired) != 1 {
		return "", nil
	}
	return wired[0], nil
}

func isNonslopCheckout(path string) bool {
	// the manifest sits under plugin/ since 0.2.74, at the root before
	for _, manifest := range []string{"plugin/.claude-plugin/plugin.json", ".claude-plugin/plugin.json"} {
		data, err := os.ReadFile(join(path, manifest))
		if err != nil || !utf8.Valid(data) {
			continue
		}
		var fields map[string]json.RawMessage // raw, so that a number too big for Go is no error
		var name any
		if json.Unmarshal(data, &fields) == nil && json.Unmarshal(fields["name"], &name) == nil && name == "nonslop" {
			return true
		}
	}
	return false
}

// find walks up from start to the nearest config, but not out of the git repository: a repository nested
// in a wired one is not wired by its parent. It returns "" when there is none.
func find(start string) (string, error) {
	for dir := range upward(start) {
		candidate := join(dir, Name)
		if ok, err := IsFile(candidate); err != nil || ok {
			return candidate, err
		}
		if ok, err := exists(join(dir, ".git")); err != nil || ok {
			return "", err
		}
	}
	return "", nil
}

// repository returns the nearest folder with a .git, from start upward, or "".
func repository(start string) (string, error) {
	for dir := range upward(start) {
		if ok, err := exists(join(dir, ".git")); err != nil || ok {
			return dir, err
		}
	}
	return "", nil
}

// WiredElsewhere says where a linked worktree without a config is wired from: its main checkout or
// origin's default branch, whichever has the file. Deleting the worktree's copy must not switch the hooks
// off there. It returns "" outside a linked worktree, and then makes no git call.
func WiredElsewhere(start string) (string, error) {
	start = clean(start)
	top, err := repository(start)
	if err != nil || top == "" {
		return "", err
	}
	if linked, err := IsFile(join(top, ".git")); err != nil || !linked {
		return "", err
	}
	if strings.ContainsRune(start, 0) { // git cannot start there, and Python does not take that for a failed git
		return "", &Fault{"ValueError", "embedded null byte"}
	}
	main, err := mainRoot(start)
	if err != nil {
		return "", err
	}
	if main != "" {
		if ok, err := IsFile(join(main, Name)); err != nil {
			return "", err
		} else if ok {
			return "the main checkout `" + main + "`", nil
		}
	}
	name, err := DefaultBranch(start)
	if err != nil {
		return "", err
	}
	branch := "origin/" + name
	if _, ok, err := git(start, "cat-file", "-e", branch+":"+Name); err != nil || !ok {
		return "", err
	}
	return "`" + branch + "`", nil
}

// mainRoot returns the main checkout that cwd belongs to, also from inside a linked worktree, or "".
func mainRoot(cwd string) (string, error) {
	common, ok, err := git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
	if err != nil || !ok || common == "" {
		return "", err
	}
	return checkoutOf(common), nil
}

// checkoutOf returns the main checkout of a repository's common git folder: a bare repository is its own.
func checkoutOf(common string) string {
	main := clean(common)
	if strings.HasSuffix(main, "/.git") {
		main = parent(main)
	}
	return main
}

// Roots returns the worktree that cwd is in and the main checkout it belongs to, "" for one there is not.
func Roots(cwd string) (top, main string, err error) {
	// In a bare repository, and in a .git folder, git fails at the worktree when it has printed the other.
	out, ok, err := git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel")
	if err != nil || out == "" {
		return "", "", err
	}
	if !ok {
		return "", checkoutOf(out), nil
	}
	if common, top, _ := strings.Cut(out, "\n"); !strings.Contains(top, "\n") {
		return clean(strings.TrimSpace(top)), checkoutOf(strings.TrimSpace(common)), nil
	}
	// a name with a newline in it: which line belongs to which answer cannot be told
	if main, err = mainRoot(cwd); err != nil {
		return "", "", err
	}
	if top, ok, err = git(cwd, "rev-parse", "--show-toplevel"); err != nil || !ok || top == "" {
		return "", main, err
	}
	return clean(top), main, nil
}

// StateRoot returns the folder whose scratch keeps what must outlive a worktree: the main checkout, or cwd
// itself outside a repository.
func StateRoot(cwd string) (string, error) {
	if main, err := mainRoot(cwd); err != nil || main != "" {
		return main, err
	}
	top, ok, err := git(cwd, "rev-parse", "--show-toplevel")
	if ok && top != "" {
		return top, nil
	}
	return cwd, err
}

// IsMainConfig reports whether target, read from start, is the config that covers start, in the main checkout.
func IsMainConfig(start, target string) (bool, error) {
	path, err := find(start)
	if err != nil || path == "" {
		return false, err
	}
	if !strings.HasPrefix(target, "/") {
		target = join(start, target)
	}
	named, err := filepath.EvalSymlinks(clean(target))
	if err != nil {
		return false, nil
	}
	if real, err := filepath.EvalSymlinks(path); err != nil || named != real {
		return false, nil
	}
	folder, err := filepath.EvalSymlinks(parent(path))
	if err != nil {
		return false, nil
	}
	main, err := mainRoot(start)
	return main == folder, err
}

// DefaultBranch returns the name of origin's default branch, "main" when git cannot tell.
func DefaultBranch(cwd string) (string, error) {
	ref, ok, err := git(cwd, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
	if err != nil {
		return "", err
	}
	if name, found := strings.CutPrefix(ref, "origin/"); ok && found {
		return name, nil
	}
	for _, name := range []string{"main", "master"} {
		if _, ok, err := git(cwd, "rev-parse", "--verify", "-q", "origin/"+name); err != nil || ok {
			return name, err
		}
	}
	return "main", nil
}

// git returns the trimmed output of a git command and whether it succeeded. A git that cannot run reads as
// a failure. One that is not done by the deadline is an error: what it would have said is not known.
func git(cwd string, args ...string) (string, bool, error) {
	return gitWithin(time.Minute, cwd, args...)
}

// Git returns the trimmed output of a git command, and whether it succeeded within limit and by the deadline.
func Git(limit time.Duration, cwd string, args ...string) (string, bool) {
	out, ok, err := gitWithin(limit, cwd, args...)
	return out, ok && err == nil
}

// gitWithin is git, with a limit of its own when that ends before the deadline.
func gitWithin(limit time.Duration, cwd string, args ...string) (string, bool, error) {
	out, ok, err := GitAnswer(limit, cwd, args...)
	if fault, _ := err.(*Fault); fault != nil && fault.Kind != "TimeoutExpired" {
		return "", false, nil
	}
	return out, ok, err
}

// GitAnswer is Git for a question whose answer must be known: a git that cannot be started is an error too.
func GitAnswer(limit time.Duration, cwd string, args ...string) (string, bool, error) {
	deadline := time.Now().Add(limit)
	if !GitDeadline.IsZero() && GitDeadline.Before(deadline) {
		deadline = GitDeadline
	}
	ctx, cancel := context.WithDeadline(context.Background(), deadline)
	defer cancel()
	command := exec.CommandContext(ctx, "git", args...)
	command.Dir = cwd
	command.WaitDelay = time.Second // a child that git left behind may hold the pipe open
	out, err := command.Output()
	if ctx.Err() != nil {
		return "", false, &Fault{"TimeoutExpired", "git took too long"}
	}
	// with ErrWaitDelay git itself succeeded, and all that it said is read
	done := err == nil || errors.Is(err, exec.ErrWaitDelay)
	if _, answered := err.(*exec.ExitError); !done && !answered {
		return "", false, osFault(err, "git")
	}
	return strings.TrimSpace(string(out)), done, nil
}

// The paths below behave as Python's pathlib: "." and empty parts are dropped, ".." stays, and the folders
// above a path are found in its text. filepath.Clean would remove "..", which leads elsewhere behind a symlink.

func clean(path string) string {
	root := ""
	if strings.HasPrefix(path, "/") {
		root = "/"
		if strings.HasPrefix(path, "//") && !strings.HasPrefix(path, "///") {
			root = "//" // POSIX leaves the meaning of exactly two slashes open
		}
	}
	var parts []string
	for part := range strings.SplitSeq(path, "/") {
		if part != "" && part != "." {
			parts = append(parts, part)
		}
	}
	if cleaned := root + strings.Join(parts, "/"); cleaned != "" {
		return cleaned
	}
	return "."
}

func join(dir, name string) string {
	if dir == "." {
		return name
	}
	return strings.TrimSuffix(dir, "/") + "/" + name
}

// parent returns the folder a clean path is in; "/" and "." are their own.
func parent(path string) string {
	name := strings.TrimLeft(path, "/")
	root := path[:len(path)-len(name)]
	if cut := strings.LastIndex(name, "/"); cut >= 0 {
		return root + name[:cut]
	}
	if root == "" {
		return "."
	}
	return root
}

// upward yields start and every folder above it.
func upward(start string) iter.Seq[string] {
	return func(yield func(string) bool) {
		dir := clean(start)
		for yield(dir) {
			above := parent(dir)
			if above == dir {
				return
			}
			dir = above
		}
	}
}

// IsFile reports whether path is a regular file. It fails when that cannot be told.
func IsFile(path string) (bool, error) {
	info, err := stat(path)
	return info != nil && info.Mode().IsRegular(), err
}

// IsDir reports whether path is a folder. It fails when that cannot be told.
func IsDir(path string) (bool, error) {
	info, err := stat(path)
	return info != nil && info.IsDir(), err
}

func exists(path string) (bool, error) {
	info, err := stat(path)
	return info != nil, err
}

// stat returns nil for a path that is not there. As Python 3.11 to 3.13 do, it fails on any other error,
// such as a folder that may not be searched: whether a config is there is then unknown, not no.
func stat(path string) (os.FileInfo, error) {
	if strings.ContainsRune(path, 0) {
		return nil, nil
	}
	info, err := os.Stat(path)
	if err == nil {
		return info, nil
	}
	for _, absent := range []error{syscall.ENOENT, syscall.ENOTDIR, syscall.EBADF, syscall.ELOOP} {
		if errors.Is(err, absent) {
			return nil, nil
		}
	}
	return nil, osFault(err, path)
}

// osFault turns an operating system error into the exception Python raises, with its text.
func osFault(err error, path string) error {
	var errno syscall.Errno
	if !errors.As(err, &errno) {
		return &Fault{"OSError", err.Error()}
	}
	kind := "OSError"
	switch errno {
	case syscall.ENOENT:
		kind = "FileNotFoundError"
	case syscall.EACCES, syscall.EPERM:
		kind = "PermissionError"
	case syscall.EISDIR:
		kind = "IsADirectoryError"
	case syscall.ENOTDIR:
		kind = "NotADirectoryError"
	}
	reason := errno.Error()
	text := fmt.Sprintf("[Errno %d] %s%s", int(errno), strings.ToUpper(reason[:1]), reason[1:])
	if path != "" {
		text += ": " + Repr(path)
	}
	return &Fault{kind, text}
}
