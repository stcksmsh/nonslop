package secret

import (
	"os"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"
	"unicode"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const maxScan = 2000 // entries of a tree that SecretsBelow looks at

// The options with which a search tool reads no file's contents: it prints help, its version or file names.
var (
	rgNoContent   = []string{"--version", "-V", "--help", "-h", "--type-list", "--files"}
	agNoContent   = []string{"--version", "--help", "--list-file-types", "-g"}
	grepNoContent = []string{"--version", "-V", "--help"}
)

// noIgnore are the options that make rg or ag read files that their ignore rules (.gitignore) would skip.
var noIgnore = []string{"--no-ignore", "--no-ignore-vcs", "--unrestricted", "--skip-vcs-ignores", "--all-types"}

// Search is what a recursive search reads: the folders below the one it runs in, and the option that would leave a
// file `{}` out of it.
type Search struct {
	Tops     []string
	LeaveOut string
}

// RecursiveSearch returns what a recursive grep, rg or ag run in cwd searches, nil for a call that searches no tree.
// rg and ag given no path read their input when it is piped (or redirected) instead of searching `.`.
func RecursiveSearch(simple *shell.Simple, cwd string, piped bool, deadline time.Time) (*Search, error) {
	if expired(deadline) {
		return nil, shell.ErrOutOfTime
	}
	prog := simple.Prog()
	files, options := SearchWords(texts(simple.Argv))
	var noContent []string
	search := &Search{Tops: []string{}}
	isGrep := slices.Contains(greps, prog)
	switch {
	case isGrep:
		if !slices.ContainsFunc(options, func(o Option) bool { return o.recurses(prog) }) {
			return nil, nil
		}
		noContent, search.LeaveOut = grepNoContent, "--exclude={}"
	case prog == "rg":
		noContent, search.LeaveOut = rgNoContent, "-g '!{}'"
	case prog == "ag":
		noContent, search.LeaveOut = agNoContent, "--ignore {}"
	default:
		return nil, nil
	}
	// a word counts as an option only where one stands, not as the value of -e and the like
	if slices.ContainsFunc(options, func(o Option) bool { return slices.Contains(noContent, o.Word) }) {
		return nil, nil
	}
	// Python's guard reads this ag's `-A ²` as a number, and so the word behind it as the pattern: `.` is searched too
	doubtful := prog == "ag" && slices.ContainsFunc(simple.Argv, func(word shell.Word) bool {
		return strings.TrimFunc(word.Text, unicode.IsNumber) == "" && strings.TrimFunc(word.Text, unicode.IsDigit) != ""
	})
	named := false // a file that is no path may be an option's value read as the pattern (`rg -m 1 TOKEN`)
	for _, file := range files {
		if expired(deadline) {
			return nil, shell.ErrOutOfTime
		}
		full := pypath.Join(cwd, pypath.ExpandUser(file))
		if isDir(full) {
			search.Tops = append(search.Tops, file)
		}
		_, err := os.Lstat(full)
		named = named || err == nil || strings.ContainsAny(file, globChars+"/")
	}
	if named && !doubtful {
		return search, nil
	}
	if !named && !isGrep && (piped || len(simple.Reads) > 0 || len(simple.Heredocs) > 0) {
		return nil, nil
	}
	search.Tops = append(search.Tops, ".")
	return search, nil
}

// recurses reports whether the option makes a grep search a tree.
func (o Option) recurses(prog string) bool {
	return slices.Contains([]string{"--recursive", "--dereference-recursive", "--directories=recurse"}, o.Word) ||
		strings.ContainsAny(ShortFlags(o.Word, prog), "rR") ||
		o.Value == "recurse" && (o.Letter == "d" || o.Word == "--directories")
}

// ReadsIgnored reports whether a search also reads a file that the repository ignores: any grep does, and rg and ag
// when told to.
func ReadsIgnored(simple *shell.Simple) bool {
	prog, letters := simple.Prog(), ""
	switch {
	case slices.Contains(greps, prog):
		return true
	case prog == "rg":
		letters = "u"
	case prog == "ag":
		letters = "uUa"
	}
	_, options := SearchWords(texts(simple.Argv))
	return slices.ContainsFunc(options, func(o Option) bool {
		return slices.Contains(noIgnore, o.Word) || strings.ContainsAny(ShortFlags(o.Word, prog), letters)
	})
}

// IsTranslation reports whether a file met by a recursive search is a translation, such as `credentials_en.json`.
func IsTranslation(name string) bool {
	return regexp.MustCompile(`^credentials[_-](en|de|fr|es|it|pt|nl|pl|sv|ru|tr|ja|ko|zh)([_-][A-Za-z]{2})?\.json$`).MatchString(name)
}

// SearchSkips reports whether the search's own options leave the file relative, whose last part is name, out of it.
func SearchSkips(simple *shell.Simple, name, relative string, deadline time.Time) (bool, error) {
	if expired(deadline) {
		return false, shell.ErrOutOfTime
	}
	values := map[string][]string{}
	_, options := SearchWords(texts(simple.Argv))
	for _, option := range options {
		key, value, has := strings.Cut(option.Word, "=")
		if option.TakesValue {
			value, has = option.Value, option.HasValue
		}
		if option.Letter != "" {
			key = "-" + option.Letter
		}
		if has {
			values[key] = append(values[key], value)
		}
	}
	// globs of files that are left out, and of those that alone are searched
	out, only := values["--exclude"], values["--include"]
	prog := simple.Prog()
	if slices.Contains(greps, prog) {
		if slices.ContainsFunc(values["--exclude-dir"], func(folder string) bool {
			return strings.HasPrefix(relative, strings.TrimRight(folder, "/")+"/")
		}) {
			return true, nil
		}
	} else {
		// rg's type filter keeps only files of that type, and no type is a secret file; ag's -t is a flag
		if prog == "rg" && len(values["-t"])+len(values["--type"]) > 0 {
			return true, nil
		}
		out, only = values["--ignore"], nil
		for _, glob := range slices.Concat(values["-g"], values["--glob"], values["--iglob"]) {
			if without, negated := strings.CutPrefix(glob, "!"); negated {
				out = append(out, without)
			} else {
				only = append(only, glob)
			}
		}
	}
	// what a range that runs backwards takes is not the same to every tool
	if slices.ContainsFunc(slices.Concat(out, only), runsBackwards) {
		return false, nil
	}
	hit := func(globs []string) (bool, error) {
		for _, glob := range globs {
			if expired(deadline) {
				return false, shell.ErrOutOfTime
			}
			for _, pattern := range []string{glob, strings.TrimPrefix(glob, "**/")} {
				if matches(name, pattern) || matches(relative, pattern) {
					return true, nil
				}
			}
		}
		return false, nil
	}
	if left, err := hit(out); left || err != nil || len(only) == 0 {
		return left, err
	}
	kept, err := hit(only)
	return !kept && err == nil, err
}

func runsBackwards(glob string) bool {
	return slices.ContainsFunc(tokens(glob, "!"), func(t token) bool {
		return slices.ContainsFunc(t.spans, func(s span) bool { return s.low > s.high })
	})
}

// matches reports whether glob takes all of name. Its `*` also takes a `/` and a leading dot.
func matches(name, glob string) bool {
	pattern, chars := tokens(glob, "!"), []rune(name)
	star, from, i := -1, 0, 0 // the last `*`, where what it takes ends, and the place in pattern
	for n := 0; n < len(chars); {
		switch {
		case i < len(pattern) && pattern[i].star:
			star, from = i, n
			i++
		case i < len(pattern) && pattern[i].takes(chars[n]):
			i++
			n++
		case star >= 0:
			from++
			i, n = star+1, from
		default:
			return false
		}
	}
	return atEnd(pattern, i)
}

// SecretsBelow returns the secret files in top and in its folders, two levels down at most and not past maxScan
// entries, to keep the hook fast. It follows no link.
func SecretsBelow(top string, publicOK bool, deadline time.Time) ([]string, error) {
	type folder struct {
		path  string
		below bool // top
	}
	found, seen := []string{}, 0
	for todo := []folder{{path: top}}; len(todo) > 0; {
		if expired(deadline) {
			return nil, shell.ErrOutOfTime
		}
		at := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		entries, _ := os.ReadDir(at.path) // in name order; none when it cannot be read
		for _, entry := range entries {
			if expired(deadline) {
				return nil, shell.ErrOutOfTime
			}
			if seen++; seen > maxScan {
				return found, nil
			}
			path := pypath.Join(at.path, entry.Name())
			if entry.IsDir() {
				if !at.below && entry.Name() != ".git" {
					todo = append(todo, folder{path, true})
				}
			} else if IsSecret(path, "", publicOK) {
				found = append(found, path)
			}
		}
	}
	return found, nil
}

// assignment matches the start of a word that sets a variable.
var assignment = sync.OnceValue(func() *regexp.Regexp { return regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]*=`) })

// PipedArgvs returns the words of each command in commands that reads a stream on its stdin, once for each time: one
// after `|` or `|&`, also as the first command of a `( ... )` or `{ ...; }` group there, or one given a `<<<` string.
func PipedArgvs(commands []string, deadline time.Time) ([][]string, error) {
	found := [][]string{}
	for todo := slices.Clone(commands); len(todo) > 0; todo = todo[1:] {
		if expired(deadline) {
			return nil, shell.ErrOutOfTime
		}
		tokens, subs := shell.Lex(todo[0])
		todo = append(todo, subs...)
		var argv []string
		piped, target := false, false // target: the next word is that of a redirection
		for _, token := range append(tokens, shell.Token{Word: shell.Word{Text: "\n"}, Op: true}) {
			switch {
			case token.Op && shell.IsSeparator(token.Text):
				for len(argv) > 0 && assignment().MatchString(argv[0]) {
					argv = argv[1:]
				}
				if piped && len(argv) > 0 {
					found = append(found, argv)
				}
				piped = token.Text == "|" || token.Text == "|&" || token.Text == "(" && piped && len(argv) == 0
				argv, target = nil, false
			case token.Op:
				piped = piped || token.Text == "<<<"
				target = true
			case target:
				target = false
			case token.Text != "{" || !piped || len(argv) > 0:
				argv = append(argv, dequoted(token.Text))
			}
		}
	}
	return found, nil
}

// Tables returns the tables of the readers and searches under their names in plugin/scripts/guard.py, for
// cmd/secretdump.
func Tables() map[string][]string {
	return map[string][]string{"PLAIN_READERS": plainReaders, "READERS": readers, "PATTERN_FIRST": patternFirst, "GREPS": greps,
		"JQ_NAMED": jqNamed, "JQ_FILES": jqFiles, "LONG_VALUED": longValued, "AG_LONG_VALUED": agLongValued,
		"NO_CONTENT rg": rgNoContent, "NO_CONTENT ag": agNoContent, "NO_CONTENT grep": grepNoContent,
		"SHORT_VALUED grep": strings.Split(shortValued("grep"), ""), "SHORT_VALUED rg": strings.Split(shortValued("rg"), ""),
		"SHORT_VALUED ag": strings.Split(shortValued("ag"), ""), "DECLARE": declare, "OUTPUT_OPTIONS": outputOptions}
}
