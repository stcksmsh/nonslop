package secret

import (
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"

	"github.com/stcksmsh/nonslop/internal/shell"
)

// readers print what is in the files they are given, or copy it.
var readers = []string{"cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "cut",
	"sort", "uniq", "strings", "xxd", "od", "hexdump", "base64", "nl", "tac", "bat", "jq", "yq", "source", ".", "diff",
	"cmp", "tee", "envsubst", "dotenv", "paste", "column", "fold", "rev", "join", "comm", "expand", "unexpand", "fmt",
	"pr", "iconv", "cp", "dd"}

// patternFirst are the programs whose first operand is a pattern or a program, unless one is given by option.
var patternFirst = []string{"grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "jq", "yq"}

var greps = []string{"grep", "egrep", "fgrep"}

// jqNamed are jq's options that take a name and a value; for those in jqFiles the value is a file it reads.
var (
	jqNamed = []string{"--arg", "--argjson", "--slurpfile", "--rawfile", "--argfile"}
	jqFiles = []string{"--slurpfile", "--rawfile", "--argfile"}
)

// patternOptions and fileOptions give a pattern, or a file of patterns.
var (
	patternOptions = []string{"--regexp", "--expression"}
	fileOptions    = []string{"--file", "--from-file"}
)

// longValued are the other long options of grep, rg and ag that take a value, as the next word when not given with
// `=`. agLongValued are those that only ag has.
var (
	longValued = []string{"--after-context", "--before-context", "--context", "--max-count", "--type", "--type-not",
		"--glob", "--iglob", "--replace", "--max-depth", "--threads", "--max-columns", "--encoding", "--sort", "--sortr",
		"--include", "--exclude", "--exclude-dir", "--file-search-regex", "--label", "--devices", "--directories",
		"--binary-files", "--colors", "--type-add", "--pre", "--pre-glob"}
	agLongValued = []string{"--ignore", "--ignore-dir", "--depth", "--path-to-ignore"}
)

// shortValued returns the letters of prog's short options that take a value.
func shortValued(prog string) string {
	switch prog {
	case "grep", "egrep", "fgrep":
		return "efABCmdD"
	case "rg":
		return "efABCmtTgjMErd"
	case "ag":
		return "ABCmGg"
	}
	return "ef"
}

// ReaderSecret returns the secret file that a reading program is given, or that a redirection with no program reads
// (`$(< .env)`), "" when there is none. A word in literal (see QuotedGlobs) is only checked as written. For base and
// publicOK see IsSecret.
func ReaderSecret(simple *shell.Simple, literal map[string]bool, base string, publicOK bool, deadline time.Time) (string, error) {
	return readerSecret(simple, func(word string) bool {
		if literal[word] {
			return IsSecret(word, base, publicOK)
		}
		return NamesSecret(word, base, publicOK)
	}, deadline)
}

// readerSecret returns the first word that the command reads as a file and that isHit takes for a secret one.
func readerSecret(simple *shell.Simple, isHit func(word string) bool, deadline time.Time) (string, error) {
	if expired(deadline) {
		return "", shell.ErrOutOfTime
	}
	prog, argv := simple.Prog(), texts(simple.Argv)
	var operands []string
	if len(argv) > 0 {
		if !slices.Contains(readers, prog) {
			return "", nil
		}
		operands = slices.DeleteFunc(slices.Clone(argv[1:]), func(arg string) bool { return strings.HasPrefix(arg, "-") })
	}
	switch {
	case slices.Contains(patternFirst, prog):
		operands, _ = SearchWords(argv)
	case prog == "cp" && len(operands) > 0 && !slices.ContainsFunc(argv, func(arg string) bool {
		return strings.HasPrefix(arg, "-t") || strings.HasPrefix(arg, "--target-directory")
	}):
		operands = operands[:len(operands)-1] // the last one is where it copies to
	case prog == "dd":
		operands = nil
		for _, arg := range argv[1:] {
			if file, ok := strings.CutPrefix(arg, "if="); ok {
				operands = append(operands, file)
			}
		}
	}
	for _, word := range append(operands, texts(simple.Reads)...) {
		if expired(deadline) {
			return "", shell.ErrOutOfTime
		}
		if isHit(word) {
			return word, nil
		}
	}
	return "", nil
}

// Option is an option of a search.
type Option struct {
	Word       string
	TakesValue bool
	Letter     string // of a short option that takes a value, or the short form of a pattern option; "" for another
	HasValue   bool   // ag's `-A x` takes a value and has none
	Value      string
}

// SearchWords returns the files that a program whose first operand is a pattern or a program reads, and its options
// in order. The files are the value of `-f` or `--file`, and the operands after the pattern; a pattern given by option
// makes every operand a file. The values of options it does not know count as operands, so that one can only make the
// guard take a word for a file, never miss one.
func SearchWords(argv []string) (files []string, options []Option) {
	if len(argv) == 0 {
		return nil, nil
	}
	prog := argv[0][strings.LastIndex(argv[0], "/")+1:]
	var operands []string
	given := false // the pattern, by option
	for i := 1; i < len(argv); i++ {
		arg := argv[i]
		if arg == "--" {
			operands = append(operands, argv[i+1:]...)
			break
		}
		if prog == "jq" && slices.Contains(jqNamed, arg) {
			if i+2 < len(argv) && slices.Contains(jqFiles, arg) {
				files = append(files, argv[i+2])
			}
			i += 2
			continue
		}
		if !strings.HasPrefix(arg, "-") || arg == "-" {
			operands = append(operands, arg)
			continue
		}
		option := readOption(arg, prog)
		if option.TakesValue && !option.HasValue {
			following := ""
			if i+1 < len(argv) {
				following = argv[i+1]
			}
			// ag's -A, -B and -C take the next word only when it is a number; otherwise that word is the pattern
			numeric := prog == "ag" && option.Letter != "" && strings.Contains("ABC", option.Letter)
			if !numeric || following != "" && strings.TrimFunc(following, unicode.IsDigit) == "" {
				option.Value, option.HasValue = following, true
				i++
			}
		}
		if option.Letter == "f" {
			files = append(files, option.Value)
		}
		given = given || option.Letter == "e" || option.Letter == "f"
		options = append(options, option)
	}
	if !given && len(operands) > 0 {
		operands = operands[1:]
	}
	return append(files, operands...), options
}

// readOption reads one option of prog, with its value when that is in the same word.
func readOption(arg, prog string) Option {
	option := Option{Word: arg}
	name, value, attached := strings.Cut(arg, "=")
	isFile := slices.Contains(fileOptions, name)
	switch {
	case (isFile || slices.Contains(patternOptions, name)) && !strings.Contains(value, "\n"):
		option.TakesValue, option.Letter, option.HasValue, option.Value = true, "e", attached, value
		if isFile {
			option.Letter = "f"
		}
	case strings.HasPrefix(arg, "--"):
		// ag's own --context takes a value only with `=`
		option.TakesValue = slices.Contains(longValued, arg) && !(prog == "ag" && arg == "--context") ||
			prog == "ag" && slices.Contains(agLongValued, arg)
	default:
		if at := strings.IndexAny(arg, shortValued(prog)); at > 0 {
			option.TakesValue, option.Letter, option.Value = true, arg[at:at+1], arg[at+1:]
			option.HasValue = option.Value != ""
		}
	}
	return option
}

// ShortFlags returns the letters of a short option cluster (`-rn`) that take no value: those before the first that
// does.
func ShortFlags(arg, prog string) string {
	letters, ok := strings.CutPrefix(arg, "-")
	if !ok || strings.HasPrefix(letters, "-") {
		return ""
	}
	if at := strings.IndexAny(letters, shortValued(prog)); at >= 0 {
		return letters[:at]
	}
	return letters
}

const substituted = "\x01" // stands for a substitution's output in a word

// SubstitutedSecret returns a secret file that a reader is given through a word built around a command substitution
// (`cat "$(printf .e)nv"`), "" when there is none. The substitution may print anything, so it is read as a glob. A name
// that is only a substitution (`cat "$(ls)"`) is the ordinary every-file case and passes.
func SubstitutedSecret(commands []string, publicOK bool, deadline time.Time) (string, error) {
	for _, command := range commands {
		if !strings.Contains(command, "$(") && !strings.Contains(command, "`") {
			continue
		}
		masked, err := mask(command, deadline)
		if err != nil {
			return "", err
		}
		simples, err := shell.ParseBefore(shell.Word{Text: masked}, true, deadline)
		if err != nil {
			return "", err
		}
		for _, simple := range simples {
			if hit, err := readingSecret(simple, publicOK, deadline); hit != "" || err != nil {
				return hit, err
			}
		}
	}
	if expired(deadline) {
		return "", shell.ErrOutOfTime
	}
	return "", nil
}

// mask puts the mark for each substitution, from the innermost out.
func mask(command string, deadline time.Time) (string, error) {
	substitution := regexp.MustCompile("\\$\\([^()]*\\)|`[^`]*`")
	for {
		if expired(deadline) {
			return "", shell.ErrOutOfTime
		}
		masked := substitution.ReplaceAllString(command, substituted)
		if masked == command {
			return masked, nil
		}
		command = masked
	}
}

// readingSecret returns what ReaderSecret finds in simple for the first maxBraces ways to read its marked words, the
// last of them varying fastest.
func readingSecret(simple *shell.Simple, publicOK bool, deadline time.Time) (string, error) {
	choices := make([][]string, len(simple.Argv))
	for i, word := range simple.Argv {
		choices[i] = readings(word.Text)
	}
	run := &shell.Simple{Argv: make([]shell.Word, len(choices)), Reads: make([]shell.Word, len(simple.Reads))}
	for i, word := range simple.Reads {
		run.Reads[i].Text = strings.ReplaceAll(word.Text, substituted, "*")
	}
	known := map[string]bool{} // the same words come back in many readings, and a glob is slow to judge
	isHit := func(word string) bool {
		hit, seen := known[word]
		if !seen {
			hit = NamesSecret(word, "", publicOK)
			known[word] = hit
		}
		return hit
	}
	for n := range maxBraces {
		left := n
		for i := len(choices) - 1; i >= 0; i-- {
			run.Argv[i].Text = choices[i][left%len(choices[i])]
			left /= len(choices[i])
		}
		if left > 0 { // every reading was seen
			break
		}
		if hit, err := readerSecret(run, isHit, deadline); hit != "" || err != nil {
			return hit, err
		}
	}
	return "", nil
}

// readings returns the globs a marked word may stand for: `*` for each mark, and `.*` too where one starts a name.
func readings(word string) []string {
	plain := strings.ReplaceAll(word, substituted, "*")
	at := strings.LastIndex(word, "/") + 1
	if plain == word || strings.Trim(word[at:], substituted) == "" {
		return []string{plain}
	}
	if !strings.HasPrefix(word[at:], substituted) {
		return []string{plain, plain}
	}
	return []string{plain, plain[:at] + "." + plain[at:]}
}

// RevisionSecret returns a secret file that `git show` or `git cat-file` prints from a revision (`HEAD:.env`), "" when
// there is none. A `.pem` or `.key` name there is not judged: what the revision holds is not looked at.
func RevisionSecret(call *shell.Git, publicOK bool, deadline time.Time) (string, error) {
	if expired(deadline) {
		return "", shell.ErrOutOfTime
	}
	if call == nil || call.Sub.Text != "show" && call.Sub.Text != "cat-file" {
		return "", nil
	}
	args := texts(call.Args)
	noContent := func(arg string) bool { return arg == "-e" || arg == "-t" || arg == "-s" }
	if call.Sub.Text == "cat-file" && slices.ContainsFunc(args, noContent) {
		return "", nil
	}
	for _, arg := range args {
		if expired(deadline) {
			return "", shell.ErrOutOfTime
		}
		at := strings.LastIndex(arg, ":")
		if at >= 0 && !strings.HasPrefix(arg, "-") && !strings.HasPrefix(arg, ":/") && !isPEM(arg) &&
			IsSecret(arg[at+1:], "", publicOK) {
			return arg, nil
		}
	}
	return "", nil
}

// QuotedGlobs returns the words of commands whose glob characters are all inside quotes, so that the shell takes them
// as written (`cat ".e*"`). A word also written unquoted somewhere is not one; a command with an open quote gives none
// at all.
func QuotedGlobs(commands []string, deadline time.Time) (map[string]bool, error) {
	quoted, bare := map[string]bool{}, map[string]bool{}
	for _, command := range commands {
		if expired(deadline) {
			return nil, shell.ErrOutOfTime
		}
		words, closed := quotedWords(command)
		if !closed {
			return nil, nil
		}
		for _, word := range words {
			if !strings.ContainsAny(word, globChars) {
				continue
			}
			if unquotedGlob(word) {
				bare[dequoted(word)] = true
			} else {
				quoted[dequoted(word)] = true
			}
		}
	}
	for word := range bare {
		delete(quoted, word)
	}
	return quoted, nil
}

// quotedWords splits command into words with their quotes, as Python's shlex does without POSIX rules: a word that
// starts with a quote ends at the next one, a quote inside a word is a plain character, and a comment may start there.
// closed is false when a quote is left open.
func quotedWords(command string) (words []string, closed bool) {
	var word []byte
	var quote byte
	end := func() {
		if len(word) > 0 {
			words = append(words, string(word))
		}
		word, quote = nil, 0
	}
	for i := 0; i < len(command); i++ {
		c := command[i]
		switch {
		case quote != 0:
			word = append(word, c)
			if c == quote {
				end()
			}
		case strings.IndexByte(" \t\r\n();<>|&", c) >= 0:
			end()
		case c == '#':
			line, _, _ := strings.Cut(command[i:], "\n")
			i += len(line)
		default:
			if len(word) == 0 && (c == '\'' || c == '"') {
				quote = c
			}
			word = append(word, c)
		}
	}
	closed = quote == 0
	end()
	return words, closed
}

func unquotedGlob(word string) bool {
	var quote byte
	for i := 0; i < len(word); i++ {
		switch c := word[i]; {
		case quote != 0:
			if c == quote {
				quote = 0
			}
		case c == '\'' || c == '"':
			quote = c
		case c == '\\':
			i++
		case strings.IndexByte(globChars, c) >= 0:
			return true
		}
	}
	return false
}

// dequoted returns text without quotes, backslashes and line continuations.
func dequoted(text string) string {
	return strings.NewReplacer("\\\n", "", `\`, "", `"`, "", "'", "").Replace(text)
}

func texts(words []shell.Word) []string {
	found := make([]string, len(words))
	for i, word := range words {
		found[i] = word.Text
	}
	return found
}
