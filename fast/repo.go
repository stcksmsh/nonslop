package main

import (
	"os"
	"os/exec"
	"strings"
)

// repo is what git says about a folder: `rev-parse --show-toplevel` and `--git-common-dir`.
type repo struct {
	top    string // the working tree
	gitDir string
	common string // the folder all worktrees share
	main   string // the main checkout, or the common folder of a repository that has none
}

// git reads these from the environment without looking for the repository elsewhere
var harmlessGit = set("GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_TERMINAL_PROMPT", "GIT_ASKPASS", "GIT_PAGER",
	"GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
	"GIT_COMMITTER_DATE", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH", "GIT_OPTIONAL_LOCKS",
	"GIT_PROXY_SSL_CAINFO")

// harmlessSetting is true for the variables that hand git settings about addresses and logins only, as
// cloud machines do; GIT_CONFIG_VALUE_n says nothing without its key.
func harmlessSetting(name, value string) bool {
	if name == "GIT_CONFIG_COUNT" || strings.HasPrefix(name, "GIT_CONFIG_VALUE_") {
		return true
	}
	section, _, _ := strings.Cut(strings.ToLower(value), ".")
	return strings.HasPrefix(name, "GIT_CONFIG_KEY_") && (section == "url" || section == "credential" || section == "http")
}

// repoAt finds the repository of an existing, resolved folder as git does, without starting git; nil
// when there is none. A layout git may read in another way is Python's to answer, which asks git.
func repoAt(dir string) *repo {
	for _, v := range os.Environ() {
		name, value, _ := strings.Cut(v, "=")
		if strings.HasPrefix(name, "GIT_") && !harmlessGit[name] && !harmlessSetting(name, value) {
			giveUp("git variable in the environment")
		}
	}
	if _, err := exec.LookPath("git"); err != nil {
		giveUp("no git")
	}
	if strings.HasSuffix(dir, "/.git") || strings.Contains(dir, "/.git/") {
		giveUp("inside a .git folder")
	}
	device := deviceOf(dir)
	for at := dir; ; at = parent(at) {
		if deviceOf(at) != device {
			giveUp("another file system")
		}
		dot := joinPath(at, ".git")
		info, err := os.Lstat(dot)
		if err == nil {
			r := &repo{top: at}
			switch {
			case info.IsDir():
				r.gitDir, r.common = dot, dot
			case info.Mode().IsRegular():
				r.gitDir, r.common = linkedGit(at, dot)
			default:
				giveUp("unusual .git")
			}
			if !gitFolder(r.common) || !isFile(joinPath(r.gitDir, "HEAD")) {
				giveUp("broken .git")
			}
			for _, p := range []string{at, dot, r.gitDir, r.common} {
				if !ours(p) {
					giveUp("another user's repository")
				}
			}
			checkGitConfig(r)
			r.main = r.common
			if lastPart(r.common) == ".git" {
				r.main = parent(r.common)
			}
			return r
		}
		if !os.IsNotExist(err) {
			giveUp("cannot read .git")
		}
		if gitFolder(at) {
			giveUp("bare repository")
		}
		if at == "/" {
			return nil
		}
	}
}

func gitFolder(dir string) bool {
	return exists(joinPath(dir, "HEAD")) && isDir(joinPath(dir, "objects")) && isDir(joinPath(dir, "refs"))
}

func readLine(p, prefix string) string {
	data, err := os.ReadFile(p)
	line := strings.TrimSuffix(string(data), "\n")
	if err != nil || !strings.HasPrefix(line, prefix) || strings.Contains(line, "\n") || !plainPath(line) {
		giveUp("unusual " + lastPart(p))
	}
	return line[len(prefix):]
}

// linkedGit reads a linked worktree's `.git` file.
func linkedGit(top, dot string) (string, string) {
	gitDir := realPath(joinPath(top, readLine(dot, "gitdir: ")))
	if !isFile(joinPath(gitDir, "commondir")) {
		giveUp("submodule or separate git folder")
	}
	return gitDir, realPath(joinPath(gitDir, readLine(joinPath(gitDir, "commondir"), "")))
}

var knownExtensions = set("worktreeconfig", "objectformat", "partialclone", "relativeworktrees")

// checkGitConfig gives up on settings that move the working tree or change how the repository is read.
func checkGitConfig(r *repo) {
	files := []string{joinPath(r.common, "config")}
	if p := joinPath(r.gitDir, "config.worktree"); exists(p) {
		files = append(files, p)
	}
	for _, file := range files {
		data, err := os.ReadFile(file)
		if err != nil {
			giveUp("cannot read the git config")
		}
		at := ""
		for _, line := range strings.Split(string(data), "\n") {
			line = strings.ToLower(strings.TrimSpace(line))
			if line == "" || line[0] == '#' || line[0] == ';' {
				continue
			}
			if strings.HasSuffix(line, `\`) {
				giveUp("git config line")
			}
			if line[0] == '[' {
				if strings.IndexByte(line, ']') != len(line)-1 {
					giveUp("git config line")
				}
				at = strings.TrimSpace(line[1:strings.IndexAny(line, " \t\".]")])
				if strings.HasPrefix(at, "include") {
					giveUp("git config include")
				}
				continue
			}
			if at != "core" && at != "extensions" {
				continue
			}
			key, value, _ := strings.Cut(line, "=")
			key, value = strings.TrimSpace(key), strings.TrimSpace(value)
			switch {
			case key == "worktree",
				key == "bare" && value != "false",
				key == "repositoryformatversion" && value != "0" && value != "1",
				at == "extensions" && !knownExtensions[key]:
				giveUp("git config " + at + "." + key)
			}
		}
	}
}

// branch is `git symbolic-ref --short HEAD`, "" when detached.
func (r *repo) branch() string {
	data, err := os.ReadFile(joinPath(r.gitDir, "HEAD"))
	head := strings.TrimSuffix(string(data), "\n")
	if err != nil || !plainPath(head) {
		giveUp("unusual HEAD")
	}
	ref, symbolic := strings.CutPrefix(head, "ref: ")
	if !symbolic {
		return ""
	}
	name, ok := strings.CutPrefix(ref, "refs/heads/")
	if !ok || name == "" || strings.Contains(name, "HEAD") {
		giveUp("unusual HEAD")
	}
	return name
}
