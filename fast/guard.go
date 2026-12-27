package main

// The guard's allow path. guardHook returns when plugin/scripts/guard.py would allow the call without
// a word, and gives up on everything else: each denial, and each call it cannot be sure about. It
// never refuses anything itself, so every reason a user reads comes from guard.py. The rules here are
// wider than the ones there; tests/guard_fuzz.py checks that none is narrower.

import (
	"os"
	"regexp"
	"slices"
	"strings"
	"time"
)

type guard struct {
	config   table
	root     string // where .nonslop.toml is
	start    string // where the call runs
	plugin   string // the plugin folder this program belongs to
	home     string
	top      string // the worktree and the main checkout, resolved
	main     string
	scratch  string
	linked   bool
	subagent bool

	places  []string // every folder a part of the command may run in
	unknown bool     // it moved somewhere that cannot be told
}

func guardHook(in *hookInput, plugin string) {
	start := in.cwd()
	root := findConfig(start)
	agent := in.get("agent_id")
	if root == "" {
		if agent != "" {
			giveUp("subagent in a folder that is not wired")
		}
		return
	}
	g := &guard{config: loadConfig(root), root: root, start: start, plugin: plugin, subagent: agent != "",
		places: []string{start}}
	boolKey(section(g.config, "guard"), "secret_read", true)
	section(g.config, "merge")
	section(g.config, "rules")
	g.scratch = scratchDir(g.config)
	g.home = os.Getenv("HOME")
	if !strings.HasPrefix(g.home, "/") || !plainPath(g.home) {
		giveUp("no home folder")
	}
	g.top = root
	if r := repoAt(start); r != nil {
		g.top, g.main = r.top, r.main
		g.linked = g.main != g.top
	}
	switch in.get("tool_name") {
	case "Edit", "Write", "MultiEdit", "NotebookEdit":
		p := in.arg("file_path")
		if p == "" {
			p = in.arg("notebook_path")
		}
		if p != "" {
			g.checkPath(p)
		}
	case "Read":
		for _, key := range []string{"file_path", "path", "glob"} {
			if p := in.arg(key); isSecret(p) || key != "glob" && p != "" && isSecret(g.target(start, p)) {
				giveUp("secret file")
			}
		}
	case "Grep":
		for _, key := range []string{"file_path", "path", "glob"} {
			if p := in.arg(key); namesSecret(p) || key != "glob" && p != "" && isSecret(g.target(start, p)) {
				giveUp("secret file")
			}
		}
	case "Bash":
		g.bash(in.arg("command"))
	}
}

var homeVariable = regexp.MustCompile(`\$(?:HOME\b|\{HOME\})`)

// expandHome is expand_home; `~name` is Python's to look up.
func (g *guard) expandHome(p string) string {
	p = homeVariable.ReplaceAllLiteralString(p, g.home)
	if p == "~" || strings.HasPrefix(p, "~/") {
		return strings.TrimRight(g.home, "/") + p[1:]
	}
	if strings.HasPrefix(p, "~") {
		giveUp("another user's home")
	}
	return p
}

// target is where p points when used from base.
func (g *guard) target(base, p string) string {
	if !plainPath(p) {
		giveUp("unusual path")
	}
	return realPath(joinPath(base, g.expandHome(p)))
}

// checkPath gives up unless path_reason lets p be written from every place.
func (g *guard) checkPath(p string) {
	if g.unknown && !strings.HasPrefix(g.expandHome(p), "/") {
		giveUp("write from an unknown folder")
	}
	config := os.Getenv("XDG_CONFIG_HOME")
	if !strings.HasPrefix(config, "/") {
		config = g.home + "/.config"
	}
	config = realPath(config + "/nonslop")
	cache := realPath(g.home + "/.claude/plugins/cache/nonslop")
	develops := within(g.plugin, g.top) || g.main != "" && within(g.plugin, g.main) || within(g.top, g.plugin)
	for _, place := range g.places {
		at := g.target(place, p)
		switch {
		case at == config || at == config+"/machine.toml",
			!develops && within(at, g.plugin),
			within(at, cache) && !within(g.top, cache):
			giveUp("nonslop's own file")
		}
		for _, side := range []string{g.top, g.main} {
			if side != "" && within(at, joinPath(side, g.scratch+"/nonslop")) {
				giveUp("nonslop's state")
			}
		}
		if g.linked && within(at, g.main) && !within(at, g.top) &&
			!strings.HasPrefix(at, joinPath(g.main, ".claude/worktrees/")) && !strings.HasPrefix(at, joinPath(g.main, g.scratch+"/")) {
			giveUp("main checkout from a worktree")
		}
	}
}

// ---------------------------------------------------------------- commands

const maxCommand = 16384

var (
	unquote = strings.NewReplacer("\\\n", "", `\`, "", `"`, "", "'", "")

	// what only Python judges, wherever it stands in the command
	rareText = regexp.MustCompile(`GIT_|--git-dir|--work-tree|\$'|gradle|mvn|cargo|\bsleep\b|\bwatch|--show-token|` +
		`\b(?:HOME|CDPATH|IFS|ENV|BASH_ENV|PATH|SHELLOPTS|PS4|PROMPT_COMMAND)=`)
	polls    = regexp.MustCompile(`\b(?:while|until|for)\b`)
	function = regexp.MustCompile(`(?:^|[;&|({\n])[ \t]*(?:function[ \t]+[^\s(){}]+|[\w.:-]+[ \t]*\([ \t]*\)[ \t]*(?:\{|\n|\())`)
	variable = regexp.MustCompile(`\$\{?[#!]?([\pL\pN_]+)`)
	assigned = regexp.MustCompile(`^([A-Za-z_][A-Za-z0-9_]*)\+?=`)

	interpreter = regexp.MustCompile(`^(?:python(?:3(?:\.\d+)?)?|node|deno|bun|ruby|perl|php|sh|bash|zsh|dash|fish)$`)
	declares    = set("export", "declare", "typeset", "local", "readonly", "read", "mapfile", "readarray", "getopts")
	// programs that run or hide other commands, or act where the command does not show it
	hidden = set("eval", "alias", "unalias", "trap", "enable", "hash", "bind", "complete", "docker", "podman", "nerdctl",
		"kubectl", "ssh", "su", "doas", "busybox", "toybox", "parallel", "script", "expect", "socat", "nc", "ncat",
		"hub", "glab", "nonslop", "slop.py", "ln", "link", "rsync", "patch", "tar", "bsdtar", "cpio", "unzip", "7z",
		"install", "shred", "truncate", "dd", "chroot", "unshare", "nsenter", "at", "batch", "crontab", "systemd-run",
		"screen", "tmux", "set", "shopt", "popd", "find.exe", "git.exe", "gh.exe", "ksh", "fish", "csh", "tcsh", "pwsh")
	safeXargs = set("grep", "egrep", "fgrep", "wc", "ls", "head", "tail", "echo", "basename", "dirname", "stat", "file",
		"du", "md5sum", "sha256sum")
	findActs = regexp.MustCompile(`^-(?:delete|exec|execdir|ok|okdir|fprint.*|fls)$`)
)

// bash gives up unless guard.py allows the command.
func (g *guard) bash(command string) {
	if command == "" {
		return
	}
	if !plainText(command) || len(command) > maxCommand {
		giveUp("not plain text")
	}
	bare := unquote.Replace(command)
	for _, text := range []string{command, bare} {
		if m := rareText.FindString(text); m != "" {
			giveUp("rare: " + m)
		}
		if namesSecretText(text) {
			giveUp("names a secret file")
		}
		if g.subagent && strings.Contains(text, "nonslop") {
			giveUp("subagent and nonslop")
		}
	}
	simples, docs, scripts := commands(command, time.Now().Add(time.Second), 0)
	if len(scripts) > 0 {
		giveUp("script in a heredoc")
	}
	outside := command
	for _, d := range docs {
		outside = strings.Replace(outside, d.body, "\n", 1)
		g.checkBody(d.body)
	}
	if function.MatchString(outside) {
		giveUp("shell function")
	}
	g.checkVariables(outside, simples)
	for _, c := range simples {
		if prog := c.prog(); prog == "cd" || prog == "pushd" {
			g.move(c)
		}
	}
	for _, c := range simples {
		g.simple(c, polls.MatchString(outside))
	}
}

// checkVariables gives up when a word is built from a variable the command itself sets: guard.py
// puts the value in and judges the result.
func (g *guard) checkVariables(text string, simples []*simple) {
	used := map[string]bool{}
	for _, m := range variable.FindAllStringSubmatch(text, -1) {
		used[m[1]] = true
	}
	if len(used) == 0 {
		return
	}
	for _, c := range simples {
		for name := range c.env {
			if used[name] {
				giveUp("variable set in the command")
			}
		}
		prog := c.prog()
		if !declares[prog] && prog != "for" && prog != "select" && prog != "printf" {
			continue
		}
		for _, w := range c.argv[1:] {
			if m := assigned.FindStringSubmatch(w.s); m != nil && used[m[1]] || used[w.s] {
				giveUp("variable set in the command")
			}
		}
	}
}

// move adds the folder a `cd` leads to. guard.py follows which part runs where; judging every part in
// every folder is stricter.
func (g *guard) move(c *simple) {
	if os.Getenv("CDPATH") != "" {
		giveUp("CDPATH")
	}
	args := c.argv[1:]
	if len(args) == 0 {
		g.places = append(g.places, g.home)
		return
	}
	to := args[0].s
	if len(args) != 1 || args[0].opaque || to == "" || strings.HasPrefix(to, "-") || strings.HasPrefix(to, "+") ||
		strings.ContainsAny(to, "*?[{") {
		g.unknown = true
		return
	}
	to = g.expandHome(to)
	if strings.Contains(to, "$") {
		g.unknown = true
		return
	}
	for _, from := range slices.Clone(g.places) {
		at := normPath(joinPath(from, to))
		// `..` after a symlink leads elsewhere for the kernel than for the shell
		if realPath(joinPath(from, to)) != at {
			giveUp("cd through a symlink")
		}
		if !slices.Contains(g.places, at) {
			g.places = append(g.places, at)
		}
	}
	if len(g.places) > 32 {
		giveUp("too many folders")
	}
}

// checkBody judges a heredoc body as code that some program may run.
func (g *guard) checkBody(body string) {
	if !codeWrites(body) {
		return
	}
	for _, name := range bodyName.FindAllString(body, -1) {
		if strings.Contains(name, "/") {
			g.checkPath(name)
		}
	}
}

var bodyName = regexp.MustCompile(`[\pL\pN_./@~${}-]+`)

func literal(w word) bool {
	return !w.opaque && !strings.ContainsAny(w.s, "$`*?[{~")
}

func (g *guard) simple(c *simple, loops bool) {
	prog := c.prog()
	for _, p := range writeTargets(c) {
		g.checkPath(p)
	}
	for _, w := range c.reads {
		if namesSecret(w.s) || w.opaque && w.s != "" {
			giveUp("reads a computed name")
		}
	}
	if len(c.argv) == 0 {
		for _, w := range c.writes { // `exec > file` keeps it open for the commands after it
			if w.opaque || namesSecret(w.s) {
				giveUp("opens a computed name")
			}
		}
		return
	}
	if !literal(c.argv[0]) {
		giveUp("computed program")
	}
	args := texts(c.argv[1:])
	if hidden[prog] || strings.HasPrefix(prog, "git-") {
		giveUp("program: " + prog)
	}
	for _, w := range c.prefix {
		if lastPart(w.s) == "xargs" && !safeXargs[prog] {
			giveUp("xargs")
		}
	}
	shell := interpreter.MatchString(prog) || len(shellArgv(c)) > 0
	if readers[prog] || shell {
		for _, w := range c.argv[1:] {
			if w.opaque && w.s != "" {
				giveUp("name around a substitution")
			}
		}
	}
	switch {
	case shell:
		if shells[prog] {
			for _, a := range args {
				if strings.Contains(a, "$") {
					giveUp("variable in a shell script")
				}
			}
		}
		return
	case readers[prog]:
		files := args
		if patternFirst[prog] {
			files, _ = searchWords(texts(c.argv))
		}
		for _, f := range files {
			if namesSecret(f) {
				giveUp("may read a secret file")
			}
		}
	}
	switch prog {
	case "git":
		g.git(c)
	case "gh":
		if loops || !ghReads(args) {
			giveUp("gh")
		}
	case "curl", "wget", "http", "https", "xh":
		if text := strings.Join(args, " "); loops || strings.Contains(text, "file:") || strings.Contains(text, "github") {
			giveUp("web request")
		}
	case "cat":
		if len(c.heredocs) == 0 && len(c.reads) == 0 && !slices.ContainsFunc(args, func(a string) bool { return !strings.HasPrefix(a, "-") }) {
			giveUp("cat without a file")
		}
	case "find":
		if slices.ContainsFunc(args, findActs.MatchString) {
			giveUp("find that acts")
		}
	case "rm", "rmdir", "unlink", "mv":
		ended := false // after `--` a word that starts with a dash is a file
		for i, w := range c.argv[1:] {
			if w.s == "--" && !ended {
				ended = true
			} else if strings.HasPrefix(w.s, "-") && !ended {
				if prog == "mv" && !slices.Contains([]string{"-f", "-n", "-v", "-i"}, w.s) {
					giveUp("mv option")
				}
			} else if prog != "mv" || i+1 < len(c.argv)-1 {
				g.checkRemoved(w)
			}
		}
	case "cp":
		for _, w := range c.argv[1:] {
			if strings.HasPrefix(w.s, "--") || strings.HasPrefix(w.s, "-") && strings.Trim(w.s[1:], "arRpfnvud") != "" {
				giveUp("cp option")
			}
		}
	case "chmod":
		if slices.ContainsFunc(args, func(a string) bool { return strings.Contains(a, "hooks") }) {
			giveUp("hooks")
		}
	}
	g.checkSearch(c)
}

// checkRemoved lets a plain file go, named literally and reached through no symlink; a folder may be
// or hold a worktree.
func (g *guard) checkRemoved(w word) {
	if g.unknown || !literal(w) || !plainPath(w.s) || w.s == "" || strings.HasSuffix(w.s, "/") || lastPart(w.s) == "." || lastPart(w.s) == ".." {
		giveUp("removal that cannot be told")
	}
	for _, place := range g.places {
		at := joinPath(place, w.s)
		up := normPath(joinPath(at, ".."))
		if realPath(up) != up || realPath(joinPath(at, "..")) != up {
			giveUp("removal through a symlink")
		}
		if info, err := os.Lstat(at); err == nil && !info.Mode().IsRegular() || err != nil && !os.IsNotExist(err) {
			giveUp("removes more than a file")
		}
	}
}

// ---------------------------------------------------------------- git and gh

var (
	// git subcommands that change nothing, whatever they are given (but for `--output` and the like)
	gitReads = set("status", "log", "diff", "show", "blame", "annotate", "rev-parse", "rev-list", "ls-files", "ls-tree",
		"cat-file", "describe", "shortlog", "merge-base", "name-rev", "for-each-ref", "show-ref", "check-ignore",
		"diff-tree", "diff-index", "diff-files", "whatchanged", "version", "help", "count-objects", "cherry", "range-diff",
		"grep", "var", "check-attr", "show-branch", "merge-tree")
	// options that keep `git branch` and `git tag` to listing; with a value in the next word
	listOptions = map[string]map[string]bool{
		"branch": {"-a": false, "-r": false, "-v": false, "-vv": false, "--all": false, "--remotes": false, "--verbose": false,
			"--show-current": false, "--list": false, "-l": false, "--no-color": false,
			"--contains": true, "--merged": true, "--no-merged": true, "--points-at": true},
		"tag": {"-l": false, "--list": false, "--contains": true, "--merged": true, "--points-at": true},
	}
	fetchOptions = set("--all", "--prune", "-p", "--tags", "-t", "--no-tags", "-q", "--quiet", "-v", "--verbose", "--unshallow")
	plainRef     = regexp.MustCompile(`^[\w./-]+$`)
)

func (g *guard) git(c *simple) {
	call := gitOf(c)
	if call == nil {
		if len(c.argv) == 2 && c.argv[1].s == "--version" || len(c.argv) == 1 {
			return
		}
		giveUp("git without a subcommand")
	}
	for _, w := range c.argv[1 : len(c.argv)-len(call.args)-1] {
		if strings.HasPrefix(w.s, "-") && w.s != "-C" && w.s != "--no-pager" && w.s != "-P" {
			giveUp("git option")
		}
	}
	args := texts(call.args)
	first := ""
	if len(args) > 0 {
		first = args[0]
	}
	for _, a := range args {
		if strings.HasPrefix(a, "--o") || strings.HasPrefix(a, "--no-i") || strings.HasPrefix(a, "--ext") || strings.HasPrefix(a, "--textconv") {
			giveUp("git option")
		}
	}
	switch sub := call.sub; sub {
	case "branch", "tag":
		for i := 0; i < len(args); i++ {
			value, known := listOptions[sub][args[i]]
			switch {
			case known && value:
				i++
			case !known && !strings.HasPrefix(args[i], "--sort=") && !strings.HasPrefix(args[i], "--format="):
				giveUp("git " + sub)
			}
		}
	case "remote":
		if first != "" && first != "-v" && first != "show" && first != "get-url" {
			giveUp("git remote")
		}
	case "stash", "worktree", "reflog", "config":
		if !slices.Contains([]string{"stash list", "stash show", "worktree list", "reflog show", "reflog ",
			"config --get", "config --list", "config -l", "config --get-all", "config --get-regexp"}, sub+" "+first) {
			giveUp("git " + sub)
		}
	case "fetch":
		for _, a := range args {
			if strings.HasPrefix(a, "-") && !fetchOptions[a] || !strings.HasPrefix(a, "-") && !plainRef.MatchString(a) {
				giveUp("git fetch")
			}
		}
	default:
		if !gitReads[sub] {
			giveUp("git " + sub)
		}
	}
}

// ghReads says whether a gh call only shows something.
func ghReads(args []string) bool {
	if len(args) == 1 && args[0] == "--version" {
		return true
	}
	if len(args) < 2 {
		return false
	}
	switch args[0] + " " + args[1] {
	case "pr view", "pr list", "pr diff", "pr checks", "pr status", "run view", "run list", "issue view", "issue list",
		"release view", "release list", "repo view", "workflow list", "workflow view", "search prs", "search issues":
		return true
	case "auth status":
		return len(args) == 2
	}
	return false
}
