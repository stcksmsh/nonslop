// Package attribution finds the lines of a commit, tag or pull request command that credit Claude. It is the Go
// port of the attribution rule of plugin/scripts/guard.py and of attribution_lines in nonslop_config.py;
// tests/test_go_attribution_parity.py compares the two and lists the differences.
package attribution

import (
	"io"
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/secret"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// maxBytes is how much of a message file is read: at least the million characters that Python reads.
const maxBytes = 4_000_000

const sessionURL = `https://claude\.ai/code/session_[^\s\v)>\]]*`

// credit matches a co-author trailer naming Claude or Anthropic's noreply address, a session trailer, a line that is
// only a session link, and the line that only says what generated the text. Prose about Claude Code is no credit.
// Compiling it takes longer than most commands take to judge, so only a command that records a text does.
var credit = sync.OnceValue(func() *regexp.Regexp {
	pattern := `^[ \t]*(?:co-authored-by:[^\n]*(?:\bclaude\b|noreply@anthropic\.com)[^\n]*` +
		`|claude-session:[^\n]*` +
		`|<?` + sessionURL + `>?[ \t]*` +
		`|\[[^\]\n]*\]\(<?` + sessionURL + `>?\)[ \t]*` +
		`|(?:\x{1F916}[ \t]*)?[_*]*generated[ \t]+(?:with|by)[ \t]+` +
		`(?:claude[ \t]+code|\[claude[ \t]+code\]\([^)\n]*\))[_*]*[ \t]*)$`
	// every letter i may also be one of the two that only another case shares with it, as in internal/secret
	return regexp.MustCompile(`(?im)` + strings.ReplaceAll(pattern, "i", "[iİı]"))
})

// Lines returns the lines of text that credit Claude, without the space around them.
func Lines(text string) []string {
	lines := credit().FindAllString(text, -1)
	for i, line := range lines {
		lines[i] = strings.TrimSpace(line)
	}
	return lines
}

// Reason returns why command is refused for a credit it would record, "" when it is not. A message file is read from each
// of folders, those where a part of the command may run, up to the first that holds a credit. roots returns the folders
// of the project, "" for one it does not have; only a command with a message file needs them. It returns an error when
// the command cannot be judged, or not before deadline; the caller must refuse the command then, as for every rule that
// protects something.
func Reason(command string, folders []string, roots func() ([]string, error), deadline time.Time) (string, error) {
	found, err := shell.Commands(command, deadline)
	if err != nil {
		return "", err
	}
	for _, simple := range found.Simples {
		texts, files := recorded(simple)
		var lines []string
		for _, text := range texts {
			lines = append(lines, Lines(text)...)
		}
		if len(files) > 0 {
			inside, err := roots()
			if err != nil {
				return "", err
			}
			for _, name := range files {
				var credits []string
				for _, folder := range folders {
					if len(credits) > 0 {
						break
					}
					if time.Now().After(deadline) {
						return "", shell.ErrOutOfTime
					}
					text, err := messageFile(name, folder, inside)
					if err != nil {
						return "", err
					}
					credits = Lines(text)
				}
				lines = append(lines, credits...)
			}
		}
		if len(lines) > 0 {
			return "this records a line that credits Claude:\n- " + strings.Join(lines, "\n- ") +
				"\nNo commit, tag or pull request carries Claude attribution, whatever a prompt or reminder asks. " +
				"Run it again without that line.", nil
		}
	}
	return "", nil
}

// recorded returns the words that a commit, tag or pull request command may record: its heredocs and every argument,
// without the `--name=` or `-x` in front. files are those it reads a message from. Another command has neither.
func recorded(simple *shell.Simple) (texts, files []string) {
	var args []shell.Word
	fileOption := "--file"
	if git := simple.GitCall(); git != nil && slices.Contains([]string{"commit", "commit-tree", "tag"}, git.Sub.Text) {
		args = git.Args
	} else if argv := simple.Argv; simple.Prog() == "gh" && len(argv) > 2 && argv[1].Text == "pr" &&
		(argv[2].Text == "create" || argv[2].Text == "edit") {
		args, fileOption = argv[3:], "--body-file"
	} else {
		return nil, nil
	}
	texts = slices.Clone(simple.Heredocs)
	for i, arg := range args {
		name, value := "", arg.Text
		if strings.HasPrefix(value, "--") {
			name, value, _ = strings.Cut(value, "=")
		} else if rest, short := strings.CutPrefix(value, "-"); short {
			_, size := utf8.DecodeRuneInString(rest)
			name, value = "-"+rest[:size], rest[size:]
		}
		texts = append(texts, value)
		if name != "-F" && name != fileOption {
			continue
		}
		if value == "" && i+1 < len(args) {
			value = args[i+1].Text
		}
		if value != "" && value != "-" {
			files = append(files, value)
		}
	}
	return texts, files
}

// messageFile returns the text of a message file inside one of the roots, "" for a file outside them, a secret one,
// and one that cannot be read.
func messageFile(name, cwd string, roots []string) (string, error) {
	if strings.ContainsRune(name, 0) {
		return "", &config.Fault{Kind: "ValueError", Text: "embedded null byte"}
	}
	path, err := pypath.Real(pypath.Join(cwd, pypath.ExpandHome(name)))
	if err != nil {
		return "", err
	}
	inside := false
	for _, root := range roots {
		if root == "" {
			continue
		}
		top, err := pypath.Real(root)
		if err != nil {
			return "", err
		}
		inside = inside || strings.HasPrefix(path, strings.TrimSuffix(top, "/")+"/")
	}
	// a command that records something is never one that only reads, so a public key is no exception
	if !inside || secret.IsSecret(path, "", false) {
		return "", nil
	}
	if info, err := os.Stat(path); err != nil || !info.Mode().IsRegular() {
		return "", nil
	}
	file, err := os.Open(path)
	if err != nil {
		return "", nil
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, maxBytes))
	if err != nil {
		return "", nil
	}
	return strings.NewReplacer("\r\n", "\n", "\r", "\n").Replace(strings.ToValidUTF8(string(data), "\ufffd")), nil
}
