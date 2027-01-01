package secret

import (
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"
)

const (
	globChars = "*?[{"
	maxBraces = 256
	maxGlob   = 64 // characters; a longer glob is not walked
)

// Stems are how many leading characters of a form a glob must spell, not take by a `*`: `*.json` and `*.yml` are
// ordinary.
var Stems = map[string]int{"credentials*.json": 11, "client_secret*.json": 13, "secrets.yml": 7, "secrets.yaml": 7}

// NamesSecret reports whether word can name a secret file once the shell expands its braces and globs. A last part
// made only of `*` and `?` is the ordinary "every file" glob, not one aimed at a secret, and passes.
func NamesSecret(word, base string, publicOK bool) bool {
	if !strings.ContainsAny(word, globChars) {
		return IsSecret(word, base, publicOK)
	}
	return slices.ContainsFunc(Braces(word), func(alternative string) bool {
		name := lastPart(alternative)
		if !strings.ContainsAny(name, globChars) {
			return IsSecret(alternative, base, publicOK)
		}
		return strings.Trim(name, "*?") != "" && GlobSecret(name)
	})
}

// Braces returns the words shell brace expansion makes of word. `{a..b}` stays as written, and so does what is left
// at maxBraces words.
func Braces(word string) []string {
	var done []string
	todo := []string{word}
	for len(todo) > 0 && len(done)+len(todo) < maxBraces {
		last := len(todo) - 1
		current := todo[last]
		todo = todo[:last]
		start, end, parts := braceGroup(current)
		if parts == nil {
			done = append(done, current)
		}
		for _, part := range parts {
			todo = append(todo, current[:start]+part+current[end+1:])
		}
	}
	return append(done, todo...)
}

// braceGroup finds the first `{...}` in word with a comma at its own level, and its alternatives.
func braceGroup(word string) (start, end int, parts []string) {
	for start := range len(word) {
		if word[start] != '{' {
			continue
		}
		depth, last := 0, start+1
		var parts []string
	group:
		for end := start; end < len(word); end++ {
			switch {
			case word[end] == '{':
				depth++
			case word[end] == '}':
				depth--
				if depth > 0 {
					continue
				}
				if parts != nil {
					return start, end, append(parts, word[last:end])
				}
				break group
			case word[end] == ',' && depth == 1:
				parts = append(parts, word[last:end])
				last = end + 1
			}
		}
	}
	return 0, 0, nil
}

// other stands for every character that neither the glob nor a form names.
const other rune = -1

type span struct{ low, high rune }

// A token takes any run of characters (a `*`), or one in its spans, or with negated one outside them.
type token struct {
	star, negated bool
	spans         []span
}

func (t token) isDot() bool {
	return !t.star && !t.negated && len(t.spans) == 1 && t.spans[0] == span{'.', '.'}
}

// takes reports whether t, which is no star, takes symbol. other is in a span that holds more than known.
func (t token) takes(symbol rune, known []rune) bool {
	if symbol == other && t.negated {
		return true
	}
	in := slices.ContainsFunc(t.spans, func(s span) bool {
		if symbol != other {
			return s.low <= symbol && symbol <= s.high
		}
		size := int(s.high-s.low) + 1
		for _, c := range known {
			if s.low <= c && c <= s.high {
				size--
			}
		}
		return size > 0
	})
	return in != t.negated
}

func tokens(pattern string) []token {
	var found []token
	runes := []rune(pattern)
	for i := 0; i < len(runes); i++ {
		switch runes[i] {
		case '*':
			found = append(found, token{star: true})
			continue
		case '?':
			found = append(found, token{negated: true})
			continue
		case '[':
			if t, end := bracket(runes, i); end > 0 {
				found = append(found, t)
				i = end
				continue
			}
		}
		found = append(found, token{spans: []span{{runes[i], runes[i]}}})
	}
	return found
}

// bracket reads the `[...]` at start and returns where its `]` is, or 0 for a `[` that is never closed and so a plain
// character.
func bracket(runes []rune, start int) (token, int) {
	var t token
	i := start + 1
	if i < len(runes) && (runes[i] == '!' || runes[i] == '^') {
		t.negated = true
		i++
	}
	if i >= len(runes) {
		return t, 0
	}
	size := slices.Index(runes[i+1:], ']') + 1 // a `]` right at the start is a member
	if size == 0 {
		return t, 0
	}
	body := runes[i : i+size]
	for k := 0; k < len(body); k++ {
		one := span{body[k], body[k]}
		if k+2 < len(body) && body[k+1] == '-' {
			one.high = body[k+2]
			k += 2
		}
		t.spans = append(t.spans, one)
	}
	return t, i + size
}

// A state of the walk is a place in the glob and in the form, and the end of the name so far that can still grow into
// an exempt ending.
type state struct {
	glob, form int
	tail       string
	begun      bool
}

// A move is one way to take a character: by the token at from, which leaves the walk at to.
type move struct{ from, to int }

// moves returns each way the pattern can take symbol from place i: by a star, by what follows it, and so on.
func moves(pattern []token, i int, symbol rune, known []rune) []move {
	var found []move
	for ; i < len(pattern); i++ {
		if pattern[i].star {
			found = append(found, move{i, i})
			continue
		}
		if pattern[i].takes(symbol, known) {
			found = append(found, move{i, i + 1})
		}
		break
	}
	return found
}

// atEnd reports whether only stars are left from place i on.
func atEnd(pattern []token, i int) bool {
	return !slices.ContainsFunc(pattern[i:], func(t token) bool { return !t.star })
}

// GlobSecret reports whether a secret name that is not exempt matches the glob, whatever files there are. It walks the
// glob, one form and the exempt endings together, over the characters that any of them names and other. As in the
// shell, a leading `.` is only matched by one written in the glob. The extension of a form such as `?*.pem` must be
// spelled by the glob, not taken by a `*`: `*.pe?` is a key, `README*` is not. A glob over maxGlob counts as a hit.
func GlobSecret(pattern string) bool {
	if utf8.RuneCountInString(pattern) > maxGlob {
		return true
	}
	glob := tokens(pattern)
	named := strings.Join(Forms, "") + strings.Join(ExemptEnds, "")
	known := []rune(named + strings.ToUpper(named))
	for _, t := range glob {
		for _, s := range t.spans {
			known = append(known, s.low, s.high)
		}
	}
	slices.Sort(known)
	known = slices.Compact(known)
	return slices.ContainsFunc(Forms, func(form string) bool { return canName(glob, form, known) })
}

// canName reports whether a name of this form that is not exempt matches the glob.
func canName(glob []token, name string, known []rune) bool {
	form, hasExtension := tokens(name), strings.HasPrefix(name, "?*")
	// a `*` of the glob may take what the form has at place i
	starMayTake := func(i int) bool { return i >= Stems[name] && !(hasExtension && i >= 2) }
	symbols := append(slices.Clone(known), other)
	todo := []state{{}}
	seen := map[state]bool{}
	for len(todo) > 0 {
		at := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		if atEnd(glob, at.glob) && atEnd(form, at.form) && !endsExempt(at.tail) {
			return true
		}
		for _, symbol := range symbols {
			lower := symbol
			if symbol != other && symbol != 'İ' { // as an i it would make a secret name end in `.dist`
				lower = unicode.ToLower(symbol)
			}
			inForm := moves(form, at.form, lower, known)
			if inForm == nil {
				continue
			}
			tail := exemptTail(at.tail + string(lower))
			for _, g := range moves(glob, at.glob, symbol, known) {
				if !at.begun && symbol == '.' && !(g.from == 0 && glob[0].isDot()) {
					continue
				}
				for _, f := range inForm {
					next := state{g.to, f.to, tail, true}
					if glob[g.from].star && !starMayTake(f.from) || seen[next] {
						continue
					}
					seen[next] = true
					todo = append(todo, next)
				}
			}
		}
	}
	return false
}

// exemptTail returns the longest ending of text that can still grow into an exempt ending.
func exemptTail(text string) string {
	for !slices.ContainsFunc(ExemptEnds, func(end string) bool { return strings.HasPrefix(end, text) }) {
		_, size := utf8.DecodeRuneInString(text)
		text = text[size:]
	}
	return text
}
