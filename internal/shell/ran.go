package shell

import (
	"os"
	"slices"
	"strings"
	"time"
)

// elsewhere matches a command that may point git at another repository than the one of the folder where it runs.
var elsewhere = lazy(`GIT_(COMMON_)?DIR|GIT_WORK_TREE|--(git-dir|work-tree)[= ][^\s;&|-]`)

// runs follows a command through `;`, `&&`, `||`, pipes, subshells and `bash -c`.
type runs struct {
	deadline time.Time
	at       map[string][]string // the folders where a part surely runs, by its key
}

// Ran returns the folders where each of parts surely runs when command starts in the folder start, none for a part behind a
// move that may not have happened or whose target cannot be told. Follow returns every place where a part may run.
func Ran(command, start string, parts []*Simple, deadline time.Time) ([][]string, error) {
	out := make([][]string, len(parts))
	if TooLong(command) || elsewhere().MatchString(command) {
		return out, nil
	}
	r := runs{deadline, map[string][]string{}}
	if err := r.walk(command, start, 0); err != nil {
		return nil, err
	}
	for i, part := range parts {
		out[i] = r.at[part.key()]
	}
	return out, nil
}

// walk follows command from here. In it and in step, "" stands for a folder that cannot be told.
func (r *runs) walk(command, here string, depth int) error {
	if depth > maxDepth {
		return nil
	}
	type level struct {
		here    string
		skipped bool
	}
	var outer []level // of the subshells around
	var words []Token
	before, branches, skipped := "", false, false // a move after `&&` may have been skipped, once the `&&` list ends
	tokens, _ := Lex(command)
	for _, token := range append(tokens, Token{Word: Word{Text: "\n"}, Op: true}) {
		if !token.Op || !IsSeparator(token.Text) {
			words = append(words, token)
			continue
		}
		if len(words) == 0 && token.Text == "\n" {
			continue
		}
		if expired(r.deadline) {
			return ErrOutOfTime
		}
		if len(words) > 0 && (words[0].Text == "function" || before == ")" && words[0].Text == "{") {
			clear(r.at) // a function runs where it is called
			return nil
		}
		for len(words) > 0 && (IsKeyword(words[0].Text) || IsHead(words[0].Text)) {
			branches = branches || words[0].Text != "!" && words[0].Text != "time"
			if IsHead(words[0].Text) {
				words = nil
				break
			}
			words = words[1:]
		}
		doubtful := branches || slices.Contains([]string{"||", "|", "|&"}, before) || slices.Contains([]string{"|", "|&", "&"}, token.Text)
		if here != "" {
			next, err := r.step(words, here, depth, doubtful)
			if err != nil {
				return err
			}
			skipped = skipped || before == "&&" && next != here
			here = next
		}
		switch {
		case token.Text == "(":
			outer = append(outer, level{here, skipped})
		case token.Text == ")" && len(outer) > 0:
			here, skipped = outer[len(outer)-1].here, outer[len(outer)-1].skipped
			outer = outer[:len(outer)-1]
		case token.Text != "&&" && skipped:
			here, skipped = "", false
		}
		before, words = token.Text, nil
	}
	return nil
}

// step notes that the part with these words runs in here, and returns where the shell stands after it. A cd in a doubtful
// place may not run, or not in this shell.
func (r *runs) step(words []Token, here string, depth int, doubtful bool) (string, error) {
	var text strings.Builder
	for _, word := range words {
		if word.Op {
			text.WriteString(word.Text + " ")
		} else {
			text.WriteString(Quote(word.Text) + " ")
		}
	}
	parsed, err := ParseBefore(Word{Text: text.String()}, false, r.deadline)
	if err != nil || len(parsed) == 0 {
		return here, err
	}
	part := parsed[0]
	for _, word := range words {
		if baseName(word.Text) == part.Prog() {
			break
		}
		if strings.HasPrefix(word.Text, "-C") || strings.HasPrefix(word.Text, "-D") || strings.HasPrefix(word.Text, "--chdir") {
			return here, nil // `env -C <dir>`: it runs elsewhere
		}
	}
	key := part.key()
	r.at[key] = append(r.at[key], here)
	if body, ok := part.ShellBody(); ok {
		if err := r.walk(body.Text, here, depth+1); err != nil {
			return "", err
		}
	}
	switch part.Prog() {
	case "cd", "pushd":
		moved, ok := changeDir(part, Place{Folder: here})
		if info, err := os.Stat(moved.Folder); doubtful || !ok || moved.Unknown || err != nil || !info.IsDir() {
			return "", nil
		}
		return moved.Folder, nil
	case "eval", "popd":
		return "", nil
	}
	return here, nil
}
