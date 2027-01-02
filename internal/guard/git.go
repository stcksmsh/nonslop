package guard

import (
	"regexp"
	"slices"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const (
	aliasDepth = 4   // how deep aliases may stand for one another
	noAlias    = "-" // what git is told to say where there is no alias: git runs nothing under this name
	moved      = " moves git away from its hooks"
	pushBranch = "Push your slice branch with `git push -u origin <branch>`."
)

// builtins are common subcommands that come with git: an alias of the same name never runs, also where an older git has one of
// them as a script.
var builtins = strings.Fields(`add am annotate apply archive bisect blame branch bundle cat-file check-attr check-ignore
	check-ref-format checkout checkout-index cherry cherry-pick clean clone commit commit-tree config count-objects describe diff
	diff-files diff-index diff-tree difftool fast-export fast-import fetch for-each-ref format-patch fsck gc grep hash-object help
	init log ls-files ls-remote ls-tree merge merge-base merge-file merge-tree mv name-rev notes pack-refs patch-id prune pull push
	range-diff read-tree rebase reflog remote repack replace rerere reset restore rev-list rev-parse revert rm shortlog show
	show-branch show-ref sparse-checkout stash status switch symbolic-ref tag update-index update-ref var verify-commit verify-tag
	version worktree write-tree`)

// shortValues are the one-letter options of a subcommand that take a value.
var shortValues = map[string]string{"checkout": "bB", "switch": "cC", "commit": "mFCct", "push": "o", "merge": "msX", "rebase": "sXx",
	"cherry-pick": "sXm", "revert": "sXm", "pull": "sX"}

// gitCalls refuses a git call that goes past the hooks or discards work, as far as the call itself shows it.
type gitCalls struct {
	parts    []*shell.Simple // of the whole command
	cwd      string          // of the session
	subagent bool
	here     func() (*Project, error)
	deadline time.Time
	git      Git
	own      map[string]bool            // the names that git said are subcommands of its own
	judges   []judge                    // every rule, for what an alias stands for
	depth    int                        // of the alias that is judged
	scratch  string                     // the scratch folder that the config names
	final    string                     // the folder where the command ends, when every cd in it ran
	ran      func() ([][]string, error) // where each of parts surely runs
	// the part that is judged and where; for what an alias stands for, those of the call
	index int
	at    shell.Place
}

// GitReason returns the rule on git, files or secrets that a command breaks, and why: what an alias stands for is judged by
// all of them. It is exported for cmd/gitdump.
func GitReason(command, cwd, scratch string, found shell.Found, walk shell.Walk, here func() (*Project, error), subagent bool, deadline time.Time, git Git) (rule, reason string, err error) {
	steps, err := rulesOf(command, cwd, scratch, found, walk, here, subagent, true, deadline, git)
	if err != nil {
		return "", "", err
	}
	return inTurn(steps...)
}

func (g *gitCalls) of(part *shell.Simple) visit {
	call := part.GitCall()
	if call == nil {
		return nil
	}
	return func(place shell.Place) (string, string, error) {
		if g.depth == 0 {
			g.index, g.at = slices.Index(g.parts, part), place
		}
		hit, err := g.reason(part, call, place)
		return "destructive-git", hit, err
	}
}

func (g *gitCalls) reason(part *shell.Simple, call *shell.Git, place shell.Place) (string, error) {
	sub := call.Sub.Text
	shorts, longs, words := shell.Options(call.Args, shortValues[sub], "--message", "--file",
		"--author", "--date", "--cleanup", "--fixup", "--squash", "--reuse-message", "--reedit-message", "--template", "--trailer", "--pathspec-from-file")
	first := ""
	if len(words) > 0 {
		first = words[0].Text
	}
	keys := configKeys(part, call)
	if why := movesHooks(call, keys); why != "" {
		return why + ". Leave the hooks where they are and fix what they report.", nil
	}
	if sub == "send-pack" || sub == "http-push" {
		return "`git " + sub + "` pushes past the push checks. " + pushBranch, nil
	}
	if sub == "subtree" && first == "push" {
		refused := g.subagent
		if !refused {
			branch, err := config.DefaultBranch(pypath.Join(place.Folder, call.Directory.Text))
			if err != nil {
				return "", err
			}
			refused = strings.TrimPrefix(words[len(words)-1].Text, "refs/heads/") == branch
		}
		if refused {
			return "`git subtree push` writes to a branch past the push checks. " + pushBranch, nil
		}
	}
	for _, key := range keys {
		if key == "GIT_CONFIG_*" || strings.HasPrefix(key, "alias.") || strings.HasPrefix(key, "include.") || strings.HasPrefix(key, "includeif.") {
			return "`" + key + "` set on the command line can make a git subcommand run something else (an alias), such as a push to the " +
				"default branch. Run the git command you mean directly, without `-c alias.*`, `--config-env` or GIT_CONFIG_* variables.", nil
		}
	}
	if !g.builtin(sub) {
		if hit, err := g.alias(part, call, place); hit != "" || err != nil {
			return hit, err
		}
	}
	if g.subagent && (sub == "remote" && first == "set-head" || sub == "symbolic-ref" && len(words) > 1 && strings.HasPrefix(first, "refs/remotes/")) {
		return "the remote's HEAD tells the hooks which branch is the default; it is not yours to move. Report BLOCKED if it is wrong.", nil
	}
	o := options{shorts, longs, words}
	if hit, err := g.scratchFile(call, o, place); hit != "" || err != nil {
		return hit, err
	}
	if sub == "add" && (shorts["f"] || slices.Contains(longs, "--force")) {
		return "`git add -f` commits files the project ignores on purpose. Add the files you changed by name.", nil
	}
	hit, unsure, err := g.mainCheckout(call, o, place)
	if hit != "" || err != nil {
		return hit, err
	}
	if hit = discards(sub, shorts, longs, words); hit == "" {
		hit, err = g.wide(call, o, place)
	}
	if hit == "" {
		return unsure, err
	}
	if g.subagent {
		return hit, nil
	}
	// the main session may discard its own work, but not in a linked worktree
	p, err := g.here()
	if err != nil || p.top == p.main {
		return "", err
	}
	if p.main == "" {
		switch folder, outside := g.unread(); {
		case outside:
			return "", nil
		case folder != "":
			return unreadable(folder) + "so whose work `git " + sub + "` would take or discard here cannot be told. Make a new worktree " +
				"with `git worktree add` and bring the files there.", nil
		}
	}
	return hit, nil
}

// configKeys returns the keys that a git call sets for itself alone: with -c, --config-env, or GIT_CONFIG_* in front of it.
func configKeys(part *shell.Simple, call *shell.Git) (keys []string) {
	for _, setting := range call.Config {
		key, _, _ := strings.Cut(setting, "=")
		keys = append(keys, key)
	}
	own := ownOptions(part, call)
	for i, arg := range own {
		if !strings.HasPrefix(arg.Text, "--config-env") {
			continue
		}
		_, setting, joined := strings.Cut(arg.Text, "=")
		if !joined && i+1 < len(own) {
			setting = own[i+1].Text
		}
		key, _, _ := strings.Cut(setting, "=")
		keys = append(keys, strings.ToLower(key))
	}
	if slices.ContainsFunc(part.Env, func(set shell.Assignment) bool { return strings.HasPrefix(set.Name, "GIT_CONFIG") }) {
		keys = append(keys, "GIT_CONFIG_*")
	}
	return keys
}

// ownOptions returns the words between git and its subcommand.
func ownOptions(part *shell.Simple, call *shell.Git) []shell.Word {
	return part.Argv[1 : len(part.Argv)-len(call.Args)-1]
}

// movesHooks returns how a git call makes git run other hooks than those of the project, "" when it does not.
func movesHooks(call *shell.Git, keys []string) string {
	const hooks = "core.hookspath"
	ofHooks := func(text string) bool { return strings.HasPrefix(strings.ToLower(text), hooks) }
	if slices.ContainsFunc(keys, ofHooks) {
		return "`core.hooksPath` set with `-c` or `--config-env`" + moved
	}
	if call.Sub.Text != "config" {
		return ""
	}
	args := shell.Texts(call.Args)
	// a key at the end is only read
	if at := slices.IndexFunc(args, ofHooks); at >= 0 && !slices.Contains(args, "--get") && args[len(args)-1] != args[at] {
		return "`git config core.hooksPath`" + moved
	}
	_, longs, words := shell.Options(call.Args, "f", "--file", "--blob", "--type", "--value", "--comment")
	if len(words) > 0 && slices.Contains([]string{"unset", "remove-section", "rename-section"}, words[0].Text) {
		longs, words = []string{"--" + words[0].Text}, words[1:]
	}
	if len(words) == 0 {
		return ""
	}
	name := strings.ToLower(words[0].Text)
	if ofHooks(name) && shell.HasLong(longs, "--unset-all", 4) {
		return "unsetting `core.hooksPath`" + moved
	}
	if name == "core" && (shell.HasLong(longs, "--remove-section", 5) || shell.HasLong(longs, "--rename-section", 5)) {
		return "removing or renaming the `core` section takes `core.hooksPath` with it, which" + moved
	}
	return ""
}

// discards returns why a call may throw away work that is not its own, "" when it does not.
func discards(sub string, shorts map[string]bool, longs []string, words []shell.Word) string {
	const revert = "` discards work. Revert the specific change, or report BLOCKED."
	force := shorts["f"] || shell.HasLong(longs, "--force", 4)
	switch sub {
	case "reset":
		if slices.Contains(longs, "--hard") {
			return "`git reset --hard" + revert
		}
		if shell.HasLong(longs, "--merge", 4) {
			return "`git reset --merge" + revert
		}
	case "clean":
		if (shorts["f"] || slices.Contains(longs, "--force")) && !shorts["n"] {
			return "`git clean` deletes untracked files, yours or another agent's. Delete the files you made by name."
		}
	case "stash":
		if len(words) == 0 || words[0].Text != "list" && words[0].Text != "show" {
			return "the stash is shared between worktrees: another agent can pop yours. Commit to your branch instead."
		}
	case "checkout", "restore", "switch":
		if sub != "switch" && slices.ContainsFunc(words, func(word shell.Word) bool { return word.Text == "." || word.Text == ":/" || word.Text == "*" }) {
			return "`git " + sub + " .` discards every change in the tree. Restore the specific files by name."
		}
		if sub != "restore" && force || sub == "switch" && shell.HasLong(longs, "--discard-changes", 4) {
			return "a forced `git " + sub + "` discards uncommitted changes. Commit them first, or report BLOCKED."
		}
	}
	return ""
}

// builtin reports whether name is a subcommand of git's own. When git cannot tell, it is not.
func (g *gitCalls) builtin(name string) bool {
	return slices.Contains(builtins, name) || g.ownNames()[name]
}

// ownNames returns the subcommands that git says are its own, none when it cannot tell.
func (g *gitCalls) ownNames() map[string]bool {
	if g.own == nil {
		g.own = map[string]bool{}
		names, _ := g.git(gitCall, "", "--list-cmds=builtins")
		for _, name := range strings.Fields(names) {
			g.own[name] = true
		}
	}
	return g.own
}

// alias returns why a subcommand that is not git's own is refused: it is an alias, and what it stands for is refused or
// cannot be read. A git that fails or hangs refuses too: the Python guard takes that for no alias.
func (g *gitCalls) alias(part *shell.Simple, call *shell.Git, place shell.Place) (string, error) {
	sub := call.Sub.Text
	unread := "could not read what `git " + sub + "` runs (it may be an alias, and git's config here cannot be read or is changed in " +
		"this command). Run the git command it stands for directly, as its own call."
	where := pypath.Join(place.Folder, call.Directory.Text)
	if dir, err := config.IsDir(where); err != nil {
		return "", err
	} else if !dir || g.depth >= aliasDepth || slices.ContainsFunc(g.parts, func(other *shell.Simple) bool {
		call := other.GitCall()
		return call != nil && call.Sub.Text == "config"
	}) {
		return unread, nil
	}
	name, possible := sub, mayBeKey(sub)
	if !possible {
		name = "x" // only to see whether git can tell
	}
	// with a default, git only fails when it cannot tell
	value, ok := g.git(gitCall, where, "config", "--default", noAlias, "--get", "alias."+name)
	if !ok || value == "" {
		return unread, nil
	}
	if value == noAlias || !possible {
		return "", nil
	}
	var parts []*shell.Simple
	if text, isShell := strings.CutPrefix(value, "!"); isShell {
		// it runs at the top of the worktree, with the arguments of the call after it
		for _, arg := range call.Args {
			text += " " + shell.Quote(arg.Text)
		}
		var err error
		if parts, err = shell.ParseBefore(shell.Word{Text: text}, true, g.deadline); err != nil {
			return unread, nil
		}
		top, _, err := Roots(where)
		if err != nil {
			return "", err
		}
		if place.Folder = top; top == "" {
			place.Folder = where
		}
	} else {
		words, ok := shell.Split(value)
		if !ok {
			return unread, nil
		}
		argv := slices.Concat(part.Argv[:1], ownOptions(part, call))
		for _, word := range words {
			argv = append(argv, shell.Word{Text: word})
		}
		parts = []*shell.Simple{{Argv: append(argv, call.Args...), Env: part.Env}}
	}
	g.depth++
	defer func() { g.depth-- }()
	for _, part := range parts {
		for _, judge := range g.judges {
			if time.Now().After(g.deadline) {
				return "", shell.ErrOutOfTime
			}
			if visit := judge(part); visit != nil {
				if _, hit, err := visit(place); hit != "" || err != nil {
					return "`git " + sub + "` is an alias for `" + value + "`: " + hit, err
				}
			}
		}
	}
	return "", nil
}

// mayBeKey reports whether git's config can hold an alias of this name: the last part of a key starts with a letter and
// has only letters, digits and dashes. For another name git reports a wrong key, and not that there is none.
func mayBeKey(name string) bool {
	last := name[strings.LastIndexByte(name, '.')+1:]
	letter := func(char rune) bool { return 'a' <= char|0x20 && char|0x20 <= 'z' }
	return last != "" && letter(rune(last[0])) && !strings.Contains(name, "\n") &&
		!strings.ContainsFunc(last, func(char rune) bool { return !letter(char) && char != '-' && (char < '0' || char > '9') })
}

// variables refuses a command that may set GIT_CONFIG_* and runs a git call which that could turn into a push to the
// default branch: a push, or a name that is not git's own. For a subagent it is any git call beside a word that sets a
// variable. The text of every script that it runs from a heredoc is in the command too.
func (g *gitCalls) variables(command string) (rule, reason string, err error) {
	bare := strings.NewReplacer("'", "", `"`, "", `\`, "").Replace(command)
	if !strings.Contains(bare, "GIT_CONFIG") {
		return "", "", nil
	}
	calls, pushes := false, false
	for _, part := range g.parts {
		if call := part.GitCall(); call != nil {
			calls = true
			sub := call.Sub.Text
			pushes = pushes || sub == "push" || sub == "send-pack" || !g.builtin(sub) // http-push and subtree are not git's own
		}
	}
	if !pushes && !(calls && g.subagent && regexp.MustCompile(`\b(export|read|declare|env)\b|\bprintf[\s\pZ\pC]+-v\b`).MatchString(bare)) {
		return "", "", nil
	}
	return "destructive-git", "GIT_CONFIG_* variables can make git push to the default branch or run an alias. Run the git command " +
		"with no GIT_CONFIG_* set; put lasting settings in the repo's config in a call of their own.", nil
}
