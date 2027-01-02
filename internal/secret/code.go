package secret

import (
	"cmp"
	"iter"
	"os"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// maxFilled is how many bytes filling in the variables of a command may take: `a=$a$a` doubles each time.
const maxFilled = 1 << 24

// declare are the programs that set the variables named in their words.
var declare = []string{"export", "declare", "typeset", "local", "readonly"}

// outputOptions name the file that a program writes.
var outputOptions = []string{"-o", "--out", "--output"}

// codeShells are the shells whose arguments are read as code, besides the interpreters.
var codeShells = []string{"sh", "bash", "zsh", "dash", "fish"}

// keyHolders are the names, besides a single small letter, whose `.key` is a field in code and not a file.
var keyHolders = []string{"self", "this", "item", "row", "obj", "event", "entry", "node", "props", "args"}

// variables are the values that each variable of a command may have.
type variables struct {
	values   map[string][]string
	filled   int // bytes, see maxFilled
	deadline time.Time
}

// spend counts size bytes, and fails when there are too many or the time is up.
func (v *variables) spend(size int) error {
	if v.filled += size; v.filled > maxFilled {
		return shell.ErrOutOfTime
	}
	return inTime(v.deadline)
}

// AssignedSecret returns a secret file read through a variable set earlier in the same command, "" when there is none:
// one assigned (`f=.env; cat $f`, `export f=.env`, `g=$f`), or that of a `for` loop over literal words. A variable set
// elsewhere cannot be seen. An expanded word is judged as a glob, quoted or not. For base and publicOK see IsSecret.
func AssignedSecret(commands []string, base string, publicOK bool, deadline time.Time) (string, error) {
	for _, command := range commands {
		simples, err := shell.ParseBefore(shell.Word{Text: command}, true, deadline)
		if err != nil {
			return "", err
		}
		set := variables{values: map[string][]string{}, deadline: deadline}
		for _, simple := range simples {
			if hit, err := set.read(simple, base, publicOK); hit != "" || err != nil {
				return hit, err
			}
		}
	}
	return "", inTime(deadline)
}

// read sets the variables that simple sets, or returns the secret file that it reads with its variables filled in.
func (v *variables) read(simple *shell.Simple, base string, publicOK bool) (string, error) {
	argv := texts(simple.Argv)
	words := append(argv, texts(simple.Reads)...)
	var sets []shell.Assignment
	switch {
	case len(words) == 0:
		sets = simple.Env
	case slices.Contains(declare, simple.Prog()):
		for _, word := range argv[1:] {
			if assignment().MatchString(word) {
				name, value, _ := strings.Cut(word, "=")
				sets = append(sets, shell.Assignment{Name: name, Value: shell.Word{Text: value}})
			}
		}
	case len(argv) > 2 && argv[0] == "for" && argv[2] == "in":
		return "", v.loop(argv[1], argv[3:], base)
	default:
		hit, failed := "", error(nil)
		err := v.readings(words, func(read []string) bool {
			if !slices.Equal(read, words) {
				hit, failed = filledSecret(toWords(read[:len(argv)]), toWords(read[len(argv):]), base, publicOK, v.deadline)
			}
			return hit == "" && failed == nil
		})
		return hit, cmp.Or(failed, err)
	}
	for _, one := range sets {
		var found []string
		var failed error
		err := v.readings([]string{one.Value.Text}, func(read []string) bool {
			found, failed = append(found, read[0]), v.spend(len(read[0]))
			return failed == nil
		})
		if err := cmp.Or(failed, err); err != nil {
			return "", err
		}
		v.values[one.Name] = found
	}
	return "", nil
}

// filledSecret returns a secret file read by a command whose variables have been filled in.
func filledSecret(argv, reads []shell.Word, base string, publicOK bool, deadline time.Time) (string, error) {
	simple := &shell.Simple{Argv: argv, Reads: reads}
	hit, err := ReaderSecret(simple, nil, base, publicOK, deadline)
	if hit == "" && err == nil {
		hit, err = RevisionSecret(simple.GitCall(), publicOK, deadline)
	}
	if hit == "" && err == nil && runsCode(simple.Prog()) {
		return codeSecret(texts(argv[1:]), false, base, publicOK, deadline)
	}
	return hit, err
}

// loop gives the variable of a `for` loop the first maxBraces literal words that the loop takes. A glob, a substitution
// or a public file is none; with no word left the variable stays as written.
func (v *variables) loop(name string, words []string, base string) error {
	var found []string
	for _, word := range words {
		var failed error
		err := v.readings([]string{word}, func(read []string) bool {
			if read[0] == "" || strings.Contains(read[0], "$") {
				return true
			}
			for one := range braced(read[0]) {
				if failed = v.spend(len(one)); failed != nil || len(found) == maxBraces {
					return false
				}
				full := pypath.Join(base, pypath.ExpandHome(one))
				if !strings.ContainsAny(one, globChars) && !(strings.HasPrefix(full, "/") && isPublic(full)) {
					found = append(found, one)
				}
			}
			return true
		})
		if err := cmp.Or(failed, err); err != nil {
			return err
		}
	}
	if found == nil {
		found = []string{"$" + name}
	}
	v.values[name] = found
	return nil
}

// readings calls use with words with each variable replaced by one of its values, for the first maxBraces combinations,
// the last variable varying fastest, until use returns false.
func (v *variables) readings(words []string, use func(read []string) bool) error {
	var names []string
	chosen := map[string]string{}
	for _, word := range words {
		for _, name, after := nextVariable(word); name != ""; _, name, after = nextVariable(after) {
			if _, seen := chosen[name]; !seen && v.values[name] != nil {
				names, chosen[name] = append(names, name), ""
			}
		}
	}
	for n := range maxBraces {
		left := n
		for _, name := range slices.Backward(names) {
			values := v.values[name]
			chosen[name] = values[left%len(values)]
			left /= len(values)
		}
		if left > 0 { // every combination was seen
			break
		}
		read := make([]string, len(words))
		for i, word := range words {
			var err error
			if read[i], err = v.fill(word, chosen); err != nil {
				return err
			}
		}
		if !use(read) {
			break
		}
	}
	return nil
}

// fill returns word with the values of its variables in their place.
func (v *variables) fill(word string, values map[string]string) (string, error) {
	var filled strings.Builder
	for {
		before, name, after := nextVariable(word)
		filled.WriteString(before)
		value, known := values[name]
		if !known {
			value = word[len(before) : len(word)-len(after)]
		}
		if err := v.spend(len(value)); err != nil {
			return "", err
		}
		filled.WriteString(value)
		if name == "" {
			return filled.String(), nil
		}
		word = after
	}
}

// nextVariable returns the name of the first `$name` or `${name}` in text and what is around it, or all of text and ""
// when there is none.
func nextVariable(text string) (before, name, after string) {
	for at := 0; ; at++ {
		next := strings.IndexByte(text[at:], '$')
		if next < 0 {
			return text, "", ""
		}
		at += next
		body, braces := strings.CutPrefix(text[at+1:], "{")
		after = strings.TrimLeftFunc(body, inWord)
		name = body[:len(body)-len(after)]
		if braces {
			rest, closed := strings.CutPrefix(after, "}")
			if !closed {
				continue
			}
			after = rest
		}
		if name != "" {
			return text[:at], name, after
		}
	}
}

// InterpreterSecret returns a secret file named in the arguments of an interpreter or a shell, "" for another program.
// The code of `python -c` and `node -e` is read without its fields named `.key`; cwd is where those would be files.
// For base see codeSecret.
func InterpreterSecret(simple *shell.Simple, cwd, base string, publicOK bool, deadline time.Time) (string, error) {
	prog, argv := simple.Prog(), texts(simple.Argv)
	if !runsCode(prog) && simple.ShellArgv() == nil {
		return "", inTime(deadline)
	}
	option := ""
	switch {
	case strings.HasPrefix(prog, "python"):
		option = "-c"
	case slices.Contains([]string{"node", "deno", "bun"}, prog):
		option = "-e"
	}
	for i := 1; i < len(argv); i++ {
		if option != "" && simple.Argv[i-1].Text == option {
			code, err := WithoutCodeKeys(argv[i], cwd, deadline)
			if err != nil {
				return "", err
			}
			argv[i] = code
		}
	}
	return codeSecret(argv[1:], false, base, publicOK, deadline)
}

// HeredocSecret returns a secret file named in a heredoc body, "" when there is none. With textOnly, when the command
// only passes text on, just a body counts that is not quoted and holds a substitution, which the shell runs.
func HeredocSecret(docs []shell.Heredoc, textOnly bool, base string, publicOK bool, deadline time.Time) (string, error) {
	for _, doc := range docs {
		if textOnly && (doc.Quoted || !strings.Contains(doc.Body, "$(") && !strings.Contains(doc.Body, "`")) {
			continue
		}
		// also between any two quotes: an apostrophe in a comment (`# it's`) pairs with one on another line
		parts := append([]string{doc.Body}, strings.Split(doc.Body, "\n")...)
		parts = append(parts, strings.Split(strings.NewReplacer("'", "`", `"`, "`").Replace(doc.Body), "`")...)
		hit, err := codeSecret(parts, false, base, publicOK, deadline)
		if hit == "" && err == nil {
			var literals []string
			for _, span := range stringSpans(doc.Body) {
				literals = append(literals, doc.Body[span[0]:span[1]])
			}
			hit, err = codeSecret(literals, true, base, publicOK, deadline)
		}
		if hit != "" || err != nil {
			return hit, err
		}
	}
	return "", inTime(deadline)
}

// runsCode reports whether prog is an interpreter or a shell that runs the code in its arguments.
func runsCode(prog string) bool { return isInterpreter(prog) || slices.Contains(codeShells, prog) }

// codeSecret returns a secret file named anywhere in args: one of them, or a name inside inline code. quoted tells that
// they are the insides of strings. With base, the folder they are read from, a `.pem` or `.key` word that is no file
// there, has no `/` and stands in no quotes is code, and the value of an output option that is no file there is not
// read; "" is a folder that is not known.
func codeSecret(args []string, quoted bool, base string, publicOK bool, deadline time.Time) (string, error) {
	previous := ""
	for _, arg := range args {
		output := slices.Contains(outputOptions, previous)
		previous = arg
		for name, inQuotes := range codeNames(arg) {
			if expired(deadline) {
				return "", shell.ErrOutOfTime
			}
			if !pathLike(name) || !IsSecret(name, base, publicOK) {
				continue
			}
			if base == "" || exists(pypath.Join(base, pypath.ExpandHome(name))) {
				return name, nil
			}
			if output && name == arg {
				continue
			}
			if quoted || inQuotes || strings.Contains(name, "/") || !isPEM(name) {
				return name, nil
			}
		}
	}
	return "", inTime(deadline)
}

// codeNames yields each text in arg between two quotes of a kind and each word outside them, with whether it stood in
// quotes.
func codeNames(arg string) iter.Seq2[string, bool] {
	plain := func(r rune) bool {
		return !strings.ContainsRune(";&|<>'\"`", r) && !unicode.IsSpace(r) && (r < 0x1c || r > 0x1f)
	}
	return func(yield func(string, bool) bool) {
		for rest := arg; rest != ""; {
			size := 0
			if rest[0] == '\'' || rest[0] == '"' {
				size = strings.IndexByte(rest[1:], rest[0])
			}
			after := strings.TrimLeftFunc(rest, plain)
			switch {
			case size > 0:
				if !yield(rest[1:size+1], true) {
					return
				}
				rest = rest[size+2:]
			case len(after) < len(rest):
				if !yield(rest[:len(rest)-len(after)], false) {
					return
				}
				rest = after
			default:
				_, size := utf8.DecodeRuneInString(rest)
				rest = rest[size:]
			}
		}
	}
}

// WithoutCodeKeys returns code with `.key` dropped from each field of that name (`d.key`, `self.key`) that stands in no
// string and is no file in here.
func WithoutCodeKeys(code, here string, deadline time.Time) (string, error) {
	const field = ".key"
	var kept strings.Builder
	at := 0
	for _, span := range append(stringSpans(code), [2]int{len(code), len(code)}) {
		piece, before := code[at:span[0]], ""
		for {
			if expired(deadline) {
				return "", shell.ErrOutOfTime
			}
			head, tail, found := strings.Cut(piece, field)
			kept.WriteString(head)
			if !found {
				break
			}
			head = before + head
			start := len(strings.TrimRightFunc(head, inWord))
			name := head[start:]
			last, _ := utf8.DecodeLastRuneInString(head[:start])
			next, _ := utf8.DecodeRuneInString(tail)
			holds := len(name) == 1 && name[0] >= 'a' || slices.Contains(keyHolders, name)
			if !holds || strings.ContainsRune("./~'\"`-", last) || inWord(next) || strings.ContainsRune("./'\"`-", next) ||
				exists(pypath.Join(here, name+field)) {
				kept.WriteString(field)
			}
			piece, before = tail, field
		}
		kept.WriteString(code[span[0]:span[1]])
		at = span[1]
	}
	return kept.String(), nil
}

// stringSpans returns where the inside of each string in source code starts and ends. Only a backtick or triple-quoted
// one runs over lines. An unterminated one opens none, and a later quote it holds may still open one; a quote of the
// same kind before the end of an unterminated string is an escaped one, so it opens none either.
func stringSpans(code string) [][2]int {
	var found [][2]int
	dead := map[string]int{} // for each quote, where its last unterminated string ends
	for at := 0; ; {
		next := strings.IndexAny(code[at:], "\"'`")
		if next < 0 {
			return found
		}
		start := at + next
		quote := code[start : start+1]
		if triple := strings.Repeat(quote, 3); quote != "`" && strings.HasPrefix(code[start:], triple) {
			quote = triple
		}
		at = start + len(quote)
		end := at
		if len(quote) == 3 || quote == "`" {
			size := strings.Index(code[at:], quote)
			if size < 0 {
				at = start + (len(quote)+1)/2 // `""` is an empty string
				continue
			}
			end += size
		} else {
			if at < dead[quote] {
				continue
			}
			for end < len(code) && code[end] != quote[0] && code[end] != '\n' {
				if code[end] == '\\' {
					end++
				}
				end++
			}
			if end >= len(code) || code[end] != quote[0] {
				dead[quote] = end
				continue
			}
		}
		found = append(found, [2]int{at, end})
		at = end + len(quote)
	}
}

// inTime returns the error of a call that has found nothing and is past its deadline.
func inTime(deadline time.Time) error {
	if expired(deadline) {
		return shell.ErrOutOfTime
	}
	return nil
}

func exists(name string) bool {
	_, err := os.Stat(name)
	return err == nil
}
