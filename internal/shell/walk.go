package shell

import (
	"fmt"
	"os"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/stcksmsh/nonslop/internal/pypath"
)

// maxTracked is how many characters of a command are followed. A longer one is judged only where it starts: following
// its moves could outrun the time limit.
const maxTracked = 16_384

// shellState are the builtins that change the shell's own state: its directory, its variables, how `cd` resolves.
var shellState = []string{"export", "declare", "typeset", "local", "readonly", "set", "shopt", "alias", "unalias", "unset",
	"enable", "source", ".", "eval", "exec", "builtin", "command", "popd", "dirs", "hash", "trap"}

// Place is a folder where a part of a command may run.
type Place struct {
	Folder  string
	Unknown bool   // a cd to a variable went where the guard cannot tell; Folder is the last one that it can
	Tail    string // when Unknown: the literal path that the cds walked below that variable, `$D/tools` -> tools

	from int // when Unknown: the first part that may run there
}

// Walk is where each part of a command may run.
type Walk struct {
	Places []Place  // the start, and each place that a cd leads to when all of them ran
	known  []*Place // for each part the one place where it runs, nil for a part that may run in several
	Ends   []string // the folders where the last cd of the command may have led
}

// TooLong reports whether command is longer than what the rules follow.
func TooLong(command string) bool {
	if len(command) <= maxTracked {
		return false
	}
	count := 0
	for ; command != "" && count <= maxTracked; count++ {
		_, size := runeAt(command)
		command = command[size:]
	}
	return count > maxTracked
}

// Follow returns where the parts of command, its simple commands, may run when it starts in the folder start. Whether a
// cd ran, and before which part, is not trusted: a part may run in every place that a cd leads to, except those of a
// leading `&&` chain, see chained. It returns ErrOutOfTime past deadline.
func Follow(command, start string, parts []*Simple, deadline time.Time) (Walk, error) {
	walk := Walk{Places: []Place{{Folder: start}}, Ends: []string{start}}
	if TooLong(command) {
		return walk, nil
	}
	var err error
	if walk.Places, walk.Ends, err = places(start, parts, deadline); err != nil || len(walk.Places) == 1 {
		return walk, err
	}
	chain, err := chained(command, start, deadline)
	if err != nil {
		return walk, err
	}
	walk.known = make([]*Place, len(parts))
	first := map[string]int{}
	for i, part := range parts {
		key := part.key()
		if before, twice := first[key]; twice { // which of the two is in the chain cannot be told
			walk.known[before] = nil
			continue
		}
		first[key] = i
		walk.known[i] = chain[key]
	}
	return walk, nil
}

// Of returns the places where the part with this index may run.
func (w Walk) Of(index int) []Place {
	if w.known != nil && w.known[index] != nil {
		return []Place{*w.known[index]}
	}
	// before the cd to a variable the guard can tell where a part runs
	early := func(place Place) bool { return place.from > index }
	if !slices.ContainsFunc(w.Places, early) {
		return w.Places
	}
	return slices.DeleteFunc(slices.Clone(w.Places), early)
}

// Folders returns the folder of every place that Of may return, each once.
func (w Walk) Folders() (out []string) {
	met := map[string]bool{}
	add := func(place Place) {
		if !met[place.Folder] {
			met[place.Folder] = true
			out = append(out, place.Folder)
		}
	}
	for _, place := range w.Places {
		add(place)
	}
	// a chain may stand in a folder that is not among Places: they follow `/bin/cd a`, and it does not
	for _, place := range w.known {
		if place != nil {
			add(*place)
		}
	}
	return out
}

// places returns the start and each place that a cd or pushd leads to, each read from the one before. One whose target
// cannot be told adds nothing. The second result are the folders where the last move may have led: the newest place, and
// behind a change of the branch, which makes a known place a new one, also each folder that a cd went back to.
func places(start string, parts []*Simple, deadline time.Time) ([]Place, []string, error) {
	here, switched := Place{Folder: start}, false
	out, ends, met := []Place{here}, []string{start}, map[Place]bool{here: true}
	for i, part := range parts {
		if expired(deadline) {
			return nil, nil, ErrOutOfTime
		}
		if call := part.GitCall(); call != nil && (call.Sub.Text == "switch" || call.Sub.Text == "checkout") {
			switched = true
			ends = append(ends, here.Folder)
		}
		if prog := part.Prog(); prog != "cd" && prog != "pushd" {
			continue
		}
		moved, ok := changeDir(part, here)
		if !ok {
			continue
		}
		here = moved
		if met[moved] {
			if switched {
				ends = append(ends, here.Folder)
			}
			continue
		}
		ends = []string{moved.Folder}
		met[moved] = true
		if moved.Unknown {
			moved.from = i
		}
		out = append(out, moved)
	}
	return out, ends, nil
}

// chained returns where each part of the leading `&&` chain of command runs, by its key, nil for one that is in the
// chain twice. `a && b` runs b only after a succeeded, so after a cd to a folder that exists the parts that follow run
// there and nowhere else. The chain ends at any other operator, a shell keyword, an assignment, a builtin that changes
// the state of the shell, and a move whose target cannot be told.
func chained(command, start string, deadline time.Time) (map[string]*Place, error) {
	tokens, _ := Lex(command)
	here, out := Place{Folder: start}, map[string]*Place{}
	var segment []string
	first := "" // the first word, "" when a redirection in front of it hides the program
	for _, token := range append(tokens, Token{Op: true}) {
		if !token.Op || token.Text != "" && !IsSeparator(token.Text) {
			text := token.Text
			if !token.Op {
				if len(segment) == 0 {
					first = text
				}
				text = "'" + strings.ReplaceAll(text, "'", `'"'"'`) + "'"
			}
			segment = append(segment, text)
			continue
		}
		if expired(deadline) {
			return nil, ErrOutOfTime
		}
		if _, _, assigns := assignment(first); first == "" || IsKeyword(first) || IsHead(first) || assigns ||
			strings.ContainsAny(first, "$`") {
			break
		}
		parsed, err := ParseBefore(Word{Text: strings.Join(segment, " ")}, false, deadline)
		if err != nil {
			return nil, err
		}
		// a wrapper (`env -C`, `sudo -D`) or a call that names another repository runs elsewhere
		if len(parsed) == 0 || parsed[0].Prog() != baseName(first) || parsed[0].redirected() {
			break
		}
		key, place := parsed[0].key(), here
		if _, twice := out[key]; twice {
			out[key] = nil
		} else {
			out[key] = &place
		}
		next, ok := chainStep(first, parsed[0], here)
		if !ok || token.Text != "&&" {
			break
		}
		here, segment, first = next, nil, ""
	}
	return out, nil
}

// chainStep returns where a `&&` chain stands after part ran in here, and whether that can be told.
func chainStep(first string, part *Simple, here Place) (Place, bool) {
	if first != "cd" && first != "pushd" {
		return here, !slices.Contains(shellState, first)
	}
	// options that the walk does not follow: `-P`, `-n`, `--`, `-`
	if slices.ContainsFunc(part.Argv[1:], func(arg Word) bool { return strings.HasPrefix(arg.Text, "-") }) {
		return here, false
	}
	moved, ok := changeDir(part, here)
	if !ok || moved.Unknown {
		return here, false
	}
	if info, err := os.Stat(moved.Folder); err != nil || !info.IsDir() {
		return here, false
	}
	target := part.Argv[1].Text
	if top, _, _ := strings.Cut(target, "/"); os.Getenv("CDPATH") != "" && top != "" && top != "." && top != ".." {
		return here, false // an inherited CDPATH may send a relative cd elsewhere
	}
	// behind a link git runs in the real folder, not in this one
	real, err := pypath.Real(pypath.Join(here.Folder, pypath.ExpandHome(target)))
	return moved, err == nil && real == moved.Folder
}

// changeDir returns where a cd or pushd to one folder leads from place, and whether that can be told. A target with a
// variable other than $HOME may be anywhere: it leads to place, marked Unknown.
func changeDir(move *Simple, place Place) (Place, bool) {
	var operands []string
	for _, arg := range move.Argv[1:] {
		if arg.Text == "-" || !strings.HasPrefix(arg.Text, "-") {
			operands = append(operands, arg.Text)
		}
	}
	if len(operands) != 1 || operands[0] == "-" || strings.HasPrefix(operands[0], "+") || strings.ContainsAny(operands[0], "*?[") {
		return place, false
	}
	if operands[0] == "" { // a substitution, `cd "$(...)"`, is read as an empty word
		return Place{Folder: place.Folder, Unknown: true}, true
	}
	target := pypath.ExpandHome(operands[0])
	if strings.Contains(target, "$") {
		_, tail, _ := strings.Cut(target[expansionEnd(target):], "/") // `${D}x/scripts`: x belongs to the unknown part
		return Place{Folder: place.Folder, Unknown: true, Tail: NormPath(tail)}, true
	}
	if strings.HasPrefix(target, "~") { // `~-`, `~+`, `~user`: the folder stack, or a home that is not known
		return place, false
	}
	moved := Place{Folder: NormPath(pypath.Join(place.Folder, target))}
	if place.Unknown && !strings.HasPrefix(target, "/") {
		moved.Unknown, moved.Tail = true, NormPath(pypath.Join(place.Tail, target))
	}
	return moved, true
}

// Lost reports whether one of parts moves to a folder that cannot be told, so that a part may run anywhere.
func Lost(parts []*Simple) bool {
	return slices.ContainsFunc(parts, func(part *Simple) bool {
		switch part.Prog() {
		case "popd":
			return true
		case "cd", "pushd":
			_, known := changeDir(part, Place{})
			return !known
		}
		return false
	})
}

// expansionEnd returns where the last `$NAME`, `${...}` or `$(...)` in word ends. A `/` inside the braces, as in
// `${D:-/x/y}`, belongs to the expansion and is no literal path behind it. One that is not closed runs to the end.
func expansionEnd(word string) int {
	end := 0
	for i := 0; i < len(word); {
		if word[i] != '$' {
			i++
			continue
		}
		i++
		if rest := word[i:]; strings.HasPrefix(rest, "{") || strings.HasPrefix(rest, "(") {
			open, closing := rest[0], byte(')')
			if open == '{' {
				closing = '}'
			}
			for depth := 1; depth > 0 && i+1 < len(word); {
				i++
				switch word[i] {
				case open:
					depth++
				case closing:
					depth--
				}
			}
			i++
		} else if name := strings.TrimLeftFunc(rest, inWord); len(name) < len(rest) {
			i = len(word) - len(name)
		} else {
			_, size := runeAt(rest)
			i += size
		}
		end = i
	}
	return end
}

// inWord is Python's `\w`.
func inWord(r rune) bool { return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r) }

// redirected reports whether s may act on another repository or config than those where it runs: it runs with variables
// set on it, or is a git call with a global option other than -C.
func (s *Simple) redirected() bool {
	var own []Word
	if call := s.GitCall(); call != nil {
		own = s.Argv[1 : len(s.Argv)-len(call.Args)-1]
	}
	return len(s.Env) > 0 || slices.ContainsFunc(own, func(arg Word) bool {
		return strings.HasPrefix(arg.Text, "-") && arg.Text != "-C"
	})
}

// key is the same for two simple commands with the same words, variables and redirections.
func (s *Simple) key() string {
	var env []Word
	for _, set := range s.Env {
		env = append(env, Word{Text: set.Name}, set.Value)
	}
	var key strings.Builder
	for _, words := range [][]Word{s.Argv, env, s.Writes, s.Reads} {
		for _, word := range words {
			fmt.Fprintf(&key, "%d:%s", len(word.Text), word.Text)
		}
		key.WriteByte(';')
	}
	return key.String()
}
