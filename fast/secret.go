package main

import (
	"os"
	"regexp"
	"slices"
	"strings"
)

// fold lowers s with the letters Python's IGNORECASE also takes for an ASCII one.
func fold(s string) string {
	return strings.ToLower(strings.Map(func(r rune) rune {
		switch r {
		case 'ı', 'İ':
			return 'i'
		case 'ſ':
			return 's'
		case '\u212a': // the Kelvin sign
			return 'k'
		}
		return r
	}, s))
}

// secretText finds what every secret file name holds (SECRET_GLOBS and SECRET_PATH in guard.py). A
// command without it in any spelling names no secret file; one with it is Python's to judge.
var secretText = regexp.MustCompile(`\.env(?:rc|[^\pL\pN_]|$)|\.secrets|\.netrc|\.npmrc|\.pypirc|\.pgpass|` +
	`id_rsa|id_dsa|id_ecdsa|id_ed25519|\.(?:pem|key|tfvars)(?:[^\pL\pN_]|$)|credentials|client_secret|secrets\.y|\.ssh/`)

// a program's own environment, which is no file
var envObject = regexp.MustCompile(`(^|[^$\pL\pN_{.])(?:process|import\.meta)\.env\b`)

func namesSecretText(s string) bool {
	return secretText.MatchString(envObject.ReplaceAllString(fold(s), "$1"))
}

var exemptEnds = []string{".example", ".sample", ".template", ".dist", ".defaults", ".pub"}

var secretNames = []string{".env", ".env.?*", ".envrc", ".secrets", ".netrc", ".npmrc", ".pypirc", ".pgpass", "id_rsa",
	"id_dsa", "id_ecdsa", "id_ed25519", "?*.pem", "?*.key", "credentials*.json", "client_secret*.json",
	"secrets.yml", "secrets.yaml", "?*.tfvars"}

var (
	sshFile   = regexp.MustCompile(`(?:^|/)\.ssh/[^/]+$`)
	sshPublic = regexp.MustCompile(`(?:^|/)\.ssh/(?:known_hosts[^/]*|authorized_keys|config)$`)
)

// isSecret is is_secret, without its exceptions for public .pem files and for folders: those are Python's.
func isSecret(p string) bool {
	low := fold(p)
	name := lastPart(strings.TrimRight(low, "/"))
	for _, e := range exemptEnds {
		if strings.HasSuffix(name, e) {
			return false
		}
	}
	for _, g := range secretNames {
		if globMatch(g, name) {
			return true
		}
	}
	return strings.HasSuffix(low, ".aws/credentials") || sshFile.MatchString(low) && !sshPublic.MatchString(p)
}

// namesSecret says whether word can name a secret file once the shell expands it; true when it is
// not sure (names_secret walks every reading of a glob).
func namesSecret(word string) bool {
	if !strings.ContainsAny(word, "*?[{") {
		return isSecret(word)
	}
	if strings.Contains(word, "{") && strings.Contains(word, ",") {
		return true
	}
	name := fold(lastPart(strings.TrimRight(word, "/")))
	if !strings.ContainsAny(name, "*?[{") {
		return isSecret(word)
	}
	if strings.Trim(name, "*?") == "" {
		return false
	}
	if strings.ContainsAny(name, "[{") || name[0] == '.' {
		return true
	}
	for _, exact := range []string{"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "secrets.yml", "secrets.yaml"} {
		if globMatch(name, exact) {
			return true
		}
	}
	// guard.py takes these forms only when the glob itself spells their beginning or their ending
	spelled, _, _ := strings.Cut(name, "*")
	for _, stem := range []string{"credentials", "client_secret"} {
		if len(spelled) >= len(stem) && globMatch(spelled[:len(stem)], stem) {
			return true
		}
	}
	letters := strings.ReplaceAll(name, "*", "")
	for _, end := range []string{".pem", ".key", ".tfvars"} {
		if len(letters) >= len(end) && globMatch(letters[len(letters)-len(end):], end) {
			return true
		}
	}
	return false
}

// ---------------------------------------------------------------- searches

var (
	readers = set("cat", "less", "more", "head", "tail", "grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "cut",
		"sort", "uniq", "strings", "xxd", "od", "hexdump", "base64", "nl", "tac", "bat", "jq", "yq", "source", ".",
		"diff", "cmp", "tee", "envsubst", "dotenv", "paste", "column", "fold", "rev", "join", "comm", "expand",
		"unexpand", "fmt", "pr", "iconv", "cp", "dd")
	patternFirst   = set("grep", "egrep", "fgrep", "rg", "ag", "awk", "sed", "jq", "yq")
	greps          = set("grep", "egrep", "fgrep")
	shortValued    = map[string]string{"grep": "efABCmdD", "egrep": "efABCmdD", "fgrep": "efABCmdD", "rg": "efABCmtTgjMErd", "ag": "ABCmGg"}
	agLongOptional = set("--after", "--before", "--context")
	agLongValued   = set("--ignore", "--ignore-dir", "--depth", "--path-to-ignore")
	longValued     = set("--after-context", "--before-context", "--context", "--max-count", "--type", "--type-not",
		"--glob", "--iglob", "--replace", "--max-depth", "--threads", "--max-columns", "--encoding", "--sort", "--sortr",
		"--include", "--exclude", "--exclude-dir", "--file-search-regex", "--label", "--devices",
		"--directories", "--binary-files", "--colors", "--type-add", "--pre", "--pre-glob")
	patternOption = regexp.MustCompile(`^--(regexp|expression|file|from-file)(?:=[^\n]*)?$`)
	jqNamed       = set("--arg", "--argjson", "--slurpfile", "--rawfile", "--argfile")
)

func texts(words []word) []string {
	out := make([]string, len(words))
	for i, w := range words {
		out[i] = w.s
	}
	return out
}

// searchWords is search_words: the files a program whose first operand is a pattern reads, the values of
// its --include, and whether it may search folders.
func searchWords(argv []string) (files, includes []string, recursive bool) {
	prog := lastPart(argv[0])
	recursive = !greps[prog]
	valued := shortValued[prog]
	if valued == "" {
		valued = "ef"
	}
	var operands []string
	given := false
	for i := 1; i < len(argv); {
		arg := argv[i]
		i++
		if arg == "--" {
			operands = append(operands, argv[i:]...)
			break
		}
		if prog == "jq" && jqNamed[arg] {
			if arg != "--arg" && arg != "--argjson" && i+1 < len(argv) {
				files = append(files, argv[i+1])
			}
			i += 2
			continue
		}
		if !strings.HasPrefix(arg, "-") || arg == "-" {
			operands = append(operands, arg)
			continue
		}
		name, value, has := strings.Cut(arg, "=")
		kind := "" // the letter of an option that takes a value, "long" for a long one
		if m := patternOption.FindStringSubmatch(arg); m != nil {
			kind = "e"
			if strings.Contains(m[1], "file") {
				kind = "f"
			}
		} else if strings.HasPrefix(arg, "--") {
			if longValued[arg] && !(prog == "ag" && agLongOptional[arg]) || prog == "ag" && agLongValued[arg] {
				kind = "long"
			}
		} else if k := strings.IndexAny(arg[1:], valued) + 1; k > 0 {
			kind, value = arg[k:k+1], arg[k+1:]
			has = value != ""
		}
		if kind != "" && !has {
			following := ""
			if i < len(argv) {
				following = argv[i]
			}
			if !(prog == "ag" && strings.Contains("ABC", kind) && (following == "" || !allDigits(following))) {
				value = following
				i++
			}
		}
		if kind == "f" {
			files = append(files, value)
		}
		if name == "--include" {
			includes = append(includes, value)
		}
		given = given || kind == "e" || kind == "f"
		recursive = recursive || value == "recurse" || strings.Contains(arg, "recurs") ||
			!strings.HasPrefix(arg, "--") && strings.ContainsAny(arg, "rR")
	}
	if !given && len(operands) > 0 {
		operands = operands[1:]
	}
	return append(files, operands...), includes, recursive
}

// checkSearch gives up on a recursive search that would read a secret file (recursive_reason). It does not
// know which files git ignores, whether rg reads a pipe, nor what options but --include leave out: Python
// may still allow those.
func (g *guard) checkSearch(c *simple) {
	prog := c.prog()
	if !greps[prog] && prog != "rg" && prog != "ag" {
		return
	}
	operands, includes, recursive := searchWords(texts(c.argv))
	if !recursive {
		return
	}
	for _, place := range g.places {
		var tops []string
		paths := false
		for _, a := range operands {
			at := joinPath(place, g.expandHome(a))
			_, err := os.Lstat(at)
			glob := strings.ContainsAny(a, "*?[{")
			if glob && err != nil {
				giveUp("search of a glob") // the shell gives it the folders the glob matches
			}
			paths = paths || glob || strings.Contains(a, "/") || err == nil
			if isDir(at) {
				tops = append(tops, at)
			}
		}
		if !paths {
			tops = []string{place}
		}
		for _, top := range tops {
			top = strings.TrimRight(top, "/")
			for _, found := range secretsBelow(top) {
				if !greps[prog] || len(includes) == 0 || slices.ContainsFunc(includes, func(pattern string) bool {
					short := strings.TrimPrefix(pattern, "**/")
					name, relative := lastPart(found), strings.TrimPrefix(found, top+"/")
					return globMatch(pattern, name) || globMatch(pattern, relative) || globMatch(short, name) || globMatch(short, relative)
				}) {
					giveUp("search over a secret file")
				}
			}
		}
	}
}

const scanMax = 2000

// secretsBelow is secrets_below, in the same order, as it stops after scanMax entries.
func secretsBelow(top string) (found []string) {
	type folder struct {
		path  string
		depth int
	}
	todo, seen := []folder{{top, 0}}, 0
	for len(todo) > 0 {
		at := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		entries, err := os.ReadDir(at.path + "/")
		if err != nil {
			continue
		}
		for _, e := range entries {
			if seen++; seen > scanMax {
				return found
			}
			if e.IsDir() {
				if at.depth == 0 && e.Name() != ".git" {
					todo = append(todo, folder{at.path + "/" + e.Name(), 1})
				}
			} else if isSecret(at.path + "/" + e.Name()) {
				found = append(found, at.path+"/"+e.Name())
			}
		}
	}
	return found
}
