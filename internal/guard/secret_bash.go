package guard

import (
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/secret"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// secrets refuses a command that would put a secret file into the conversation.
type secrets struct {
	found     shell.Found
	cwd       string
	start     string // cwd, or "" when the command moves, so that no relative path is looked up
	lost      bool   // a move leads to a folder that cannot be told
	deadline  time.Time
	git       Git
	texts     []string // the command and the scripts that it runs
	publicOK  bool     // a file that holds only public keys may be read
	oneScript bool
	plainTee  bool
	literal   map[string]bool // the quoted globs, which the shell does not expand; named fills it in
	piped     func() ([][]string, error)
}

// SecretReason returns why the command would read a secret file, "" when it does not. It is exported for cmd/secretdump.
func SecretReason(command, cwd string, found shell.Found, walk shell.Walk, deadline time.Time, git Git) (string, error) {
	s, err := secretsOf(command, cwd, found, deadline, git)
	if err != nil {
		return "", err
	}
	_, hit, err := inTurn(s.heredocs, s.named, func() (string, string, error) { return eachPart(found, walk, deadline, s.of) })
	return hit, err
}

func secretsOf(command, cwd string, found shell.Found, deadline time.Time, git Git) (*secrets, error) {
	segments, err := secret.RawSegments(command, deadline)
	if err != nil {
		return nil, err
	}
	s := &secrets{found: found, cwd: cwd, start: cwd, lost: shell.Lost(found.Simples), deadline: deadline, git: git,
		texts: append([]string{command}, found.Scripts...), publicOK: secret.OnlyReads(segments),
		oneScript: secret.RunsOneScript(segments), plainTee: isPlainTee(command)}
	s.piped = sync.OnceValues(func() ([][]string, error) { return secret.PipedArgvs(s.texts, deadline) })
	if slices.ContainsFunc(found.Simples, func(part *shell.Simple) bool {
		return slices.ContainsFunc(part.Argv, func(word shell.Word) bool {
			return word.Text == "cd" || word.Text == "pushd" || word.Text == "popd"
		})
	}) {
		s.start = ""
	}
	return s, nil
}

// isPlainTee reports whether command is only a tee of words without an expansion, or of what echo or printf gives: it
// prints what it writes, and reads no file.
func isPlainTee(command string) bool {
	if !strings.Contains(command, "tee") {
		return false
	}
	const words = `(?:[ \t]+(?:[\p{L}\p{N}_./=:,@%+-]|'[^']*'|"(?:[^"$` + "`" + `\\]|\\[\p{L}\p{N}_])*")+)`
	return regexp.MustCompile(`\A\s*(?:(?:echo|printf)` + words + `*[ \t]*\|[ \t]*)?tee` + words + `+\s*\z`).MatchString(command)
}

// refused returns the verdict on the secret file name, "" for none.
func refused(name string, err error) (rule, reason string, _ error) {
	if name == "" || err != nil {
		return "", "", err
	}
	return "secret-read", secretMessage(name), nil
}

// heredocs judges what the heredocs name.
func (s *secrets) heredocs() (rule, reason string, err error) {
	docs := slices.Clone(s.found.Heredocs)
	for i, doc := range docs {
		if doc.Quoted && s.onlyPython(doc.Body) {
			if docs[i].Body, err = secret.WithoutCodeKeys(doc.Body, s.cwd, s.deadline); err != nil {
				return "", "", err
			}
		}
	}
	base := ""
	if s.oneScript {
		base = s.start
	}
	return refused(secret.HeredocSecret(docs, s.found.OnlyPassesText(), base, s.publicOK, s.deadline))
}

// onlyPython reports whether body is the program of python, and the input of nothing else.
func (s *secrets) onlyPython(body string) bool {
	fed := false
	for _, part := range s.found.Simples {
		if !slices.Contains(part.Heredocs, body) {
			continue
		}
		argv := part.Argv
		if len(argv) == 2 && argv[1].Text == "-" {
			argv = argv[:1]
		}
		if len(argv) != 1 || argv[0].Text != "python3" && argv[0].Text != "python" {
			return false
		}
		fed = true
	}
	return fed
}

// named judges the secret files that the command names through a variable or a substitution.
func (s *secrets) named() (rule, reason string, err error) {
	if s.literal, err = secret.QuotedGlobs(s.texts, s.deadline); err != nil {
		return "", "", err
	}
	name, err := secret.AssignedSecret(s.texts, s.start, s.publicOK, s.deadline)
	if name == "" && err == nil {
		name, err = secret.SubstitutedSecret(s.texts, s.publicOK, s.deadline)
	}
	return refused(name, err)
}

// of returns how to judge what part reads.
func (s *secrets) of(part *shell.Simple) visit {
	call := part.GitCall()
	var opened []string // where `git diff --no-index` reads, or what `exec 3>>.env` keeps open for the parts after it
	if call != nil && call.Sub.Text == "diff" && slices.ContainsFunc(call.Args, func(arg shell.Word) bool { return arg.Text == "--no-index" }) {
		for _, arg := range call.Args {
			if !strings.HasPrefix(arg.Text, "-") {
				opened = append(opened, arg.Text)
			}
		}
	}
	if len(part.Argv) == 0 && slices.ContainsFunc(s.texts, func(text string) bool { return strings.Contains(text, "exec") }) {
		opened = append(opened, words(part.Writes)...)
	}
	return func(place shell.Place) (rule, reason string, err error) {
		base, script := place.Folder, ""
		if place.Unknown || s.lost {
			base = ""
		}
		if s.oneScript {
			script = base
		}
		return inTurn(func() (string, string, error) {
			if s.plainTee {
				return "", "", nil
			}
			return refused(secret.ReaderSecret(part, s.literal, base, s.publicOK, s.deadline))
		}, func() (string, string, error) {
			return refused(secret.RevisionSecret(call, s.publicOK, s.deadline))
		}, func() (string, string, error) {
			return refused(secret.FirstSecret(opened, s.publicOK, s.deadline))
		}, func() (string, string, error) {
			if part.Prog() == "gh" && printsToken(words(part.Argv)) {
				return "secret-read", "`gh auth token` and `gh auth status --show-token` print the GitHub token, a secret; it must not " +
					"enter the conversation. `gh auth status` shows who is logged in without it.", nil
			}
			return s.searched(part, place.Folder)
		}, func() (string, string, error) {
			return refused(secret.InterpreterSecret(part, place.Folder, script, s.publicOK, s.deadline))
		})
	}
}

func words(from []shell.Word) []string {
	texts := make([]string, len(from))
	for i, word := range from {
		texts[i] = word.Text
	}
	return texts
}

// printsToken reports whether gh prints its token.
func printsToken(argv []string) bool {
	return len(argv) > 2 && argv[1] == "auth" &&
		(argv[2] == "token" || slices.Contains(argv[3:], "-t") || slices.Contains(argv[3:], "--show-token"))
}

// searched returns why part may not search the folders below cwd that it does: one holds a secret file that the search
// does not leave out. rg and ag skip a file that the repository ignores, unless told not to.
func (s *secrets) searched(part *shell.Simple, cwd string) (rule, reason string, err error) {
	piped := false
	if prog := part.Prog(); prog == "rg" || prog == "ag" {
		if piped, err = s.alwaysPiped(words(part.Argv)); err != nil {
			return "", "", err
		}
	}
	search, err := secret.RecursiveSearch(part, cwd, piped, s.deadline)
	if search == nil || err != nil {
		return "", "", err
	}
	readsIgnored := secret.ReadsIgnored(part)
	for _, top := range search.Tops {
		base := pypath.Join(cwd, pypath.ExpandUser(top))
		paths, err := secret.SecretsBelow(base, s.publicOK, s.deadline)
		if err != nil {
			return "", "", err
		}
		for _, path := range paths {
			folder, name := filepath.Split(path)
			relative, err := filepath.Rel(base, path)
			if err != nil {
				return "", "", err
			}
			if skips, err := secret.SearchSkips(part, name, relative, s.deadline); err != nil {
				return "", "", err
			} else if skips || secret.IsTranslation(name) {
				continue
			}
			if !readsIgnored {
				// run from cwd: where a cd leads to no folder, git does not start and nothing counts as ignored
				if _, ignored := s.git(gitCall, cwd, "-C", folder, "check-ignore", "-q", name); ignored {
					continue
				}
			}
			where := "`" + top + "`"
			if top == "" {
				where = "a computed path"
			}
			return "secret-read", "`" + part.Prog() + "` searches " + where + " recursively and would read `" +
				shell.NormPath(pypath.Join(top, relative)) + "`, which holds secrets. Add `" + strings.ReplaceAll(search.LeaveOut, "{}", name) +
				"`, or name only the directories you mean to search.", nil
		}
	}
	return "", "", nil
}

// alwaysPiped reports whether each part with the words argv reads a stream. When the same words run once behind a pipe
// and once not, the second may search the folder.
func (s *secrets) alwaysPiped(argv []string) (bool, error) {
	piped, err := s.piped()
	if err != nil {
		return false, err
	}
	count := 0
	for _, other := range piped {
		if slices.Equal(other, argv) {
			count++
		}
	}
	for _, part := range s.found.Simples {
		if slices.Equal(words(part.Argv), argv) {
			count--
		}
	}
	return count >= 0, nil
}
