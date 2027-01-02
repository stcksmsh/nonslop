// Command secretdump prints what the functions of internal/secret and internal/pypath return, and why the Go guard refuses a
// command that would read a secret file, for tests/test_go_secret_parity.py, tests/test_go_reader_parity.py,
// tests/test_go_code_parity.py and tests/test_go_bash_secret_parity.py to compare with the Python ones. It is a test
// program and is never shipped.
//
// It first prints the tables of the names. Then each input line is [function, name, base, whether a public file passes]
// with the command's words behind them where the function takes some, and each output line is the result.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/secret"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// words are the arguments of a function that judges a command.
type words struct {
	Argv, Reads, Texts []string
	Heredoc, Piped     bool
	Literal            map[string]bool
	Segments           [][]string
	Relative           string
	Docs               []shell.Heredoc
	TextOnly           bool
}

func main() {
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "secretdump:", err)
		os.Exit(1)
	}
}

func run(stdin io.Reader, stdout io.Writer) error {
	in := json.NewDecoder(bufio.NewReader(stdin))
	buffered := bufio.NewWriter(stdout)
	out := json.NewEncoder(buffered)
	if err := out.Encode([]any{secret.Forms, secret.ExemptEnds, secret.Stems}); err != nil {
		return err
	}
	for {
		var function, name, base string
		var publicOK bool
		var given words
		if err := in.Decode(&[]any{&function, &name, &base, &publicOK, &given}); err == io.EOF {
			return buffered.Flush()
		} else if err != nil {
			return err
		}
		result, err := call(function, name, base, publicOK, given)
		if err != nil {
			return err
		}
		if err := out.Encode(result); err != nil {
			return err
		}
	}
}

func call(function, name, base string, publicOK bool, given words) (any, error) {
	switch function {
	case "is_secret":
		return secret.IsSecret(name, base, publicOK), nil
	case "names_secret":
		return secret.NamesSecret(name, base, publicOK), nil
	case "glob_secret":
		return secret.GlobSecret(name), nil
	case "braces":
		return secret.Braces(name), nil
	case "expand_home":
		return pypath.ExpandHome(name), nil
	case "realpath":
		return pypath.Real(pypath.Join(base, pypath.ExpandUser(name)))
	case "bash_secret":
		return bashSecret(name, base)
	}
	return judge(function, name, base, publicOK, given)
}

// bashSecret returns why the guard refuses command in a session in cwd, nil when it cannot read the command.
func bashSecret(command, cwd string) (any, error) {
	deadline := time.Now().Add(time.Minute)
	found, err := shell.Commands(command, deadline)
	if err == shell.ErrOutOfTime {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	walk, err := shell.Follow(command, cwd, found.Simples, deadline)
	if err != nil {
		return nil, err
	}
	reason, err := guard.SecretReason(command, cwd, found, walk, deadline, git)
	if err == shell.ErrOutOfTime {
		return nil, nil
	}
	return reason, err
}

var answers = map[string]bool{}

// git asks git each question once, as the test asks about thousands of commands in the same few folders. The rule only
// needs to know whether git succeeded.
func git(limit time.Duration, cwd string, args ...string) (string, bool) {
	key := cwd + "\n" + strings.Join(args, "\n")
	if _, asked := answers[key]; !asked {
		_, answers[key] = config.Git(limit, cwd, args...)
	}
	return "", answers[key]
}

// judge calls a function that reads a command.
func judge(function, name, base string, publicOK bool, given words) (any, error) {
	deadline := time.Now().Add(time.Minute)
	simple := &shell.Simple{Argv: toWords(given.Argv), Reads: toWords(given.Reads)}
	if given.Heredoc {
		simple.Heredocs = []string{"body"}
	}
	switch function {
	case "tables":
		return secret.Tables(), nil
	case "raw_segments":
		return secret.RawSegments(name, deadline)
	case "only_reads":
		return secret.OnlyReads(given.Segments), nil
	case "runs_one_script":
		return secret.RunsOneScript(given.Segments), nil
	case "reader_secret":
		return secret.ReaderSecret(simple, given.Literal, base, publicOK, deadline)
	case "search_words":
		return searchWords(given.Argv), nil
	case "short_flags":
		return secret.ShortFlags(name, base), nil
	case "substituted_secret":
		return secret.SubstitutedSecret(given.Texts, publicOK, deadline)
	case "revision_secret":
		call := &shell.Git{Sub: shell.Word{Text: name}, Args: toWords(given.Argv)}
		return secret.RevisionSecret(call, publicOK, deadline)
	case "quoted_globs":
		found, err := secret.QuotedGlobs(given.Texts, deadline)
		return slices.Sorted(maps.Keys(found)), err
	case "recursive_search":
		search, err := secret.RecursiveSearch(simple, base, given.Piped, deadline)
		if search == nil || err != nil {
			return nil, err
		}
		return []any{search.Tops, search.LeaveOut}, nil
	case "reads_ignored":
		return secret.ReadsIgnored(simple), nil
	case "is_translation":
		return secret.IsTranslation(name), nil
	case "search_skips":
		return secret.SearchSkips(simple, name, given.Relative, deadline)
	case "secrets_below":
		return secret.SecretsBelow(base, publicOK, deadline)
	case "piped_argvs":
		return secret.PipedArgvs(given.Texts, deadline)
	case "assigned_secret":
		return secret.AssignedSecret(given.Texts, base, publicOK, deadline)
	case "interpreter_secret":
		return secret.InterpreterSecret(simple, name, base, publicOK, deadline)
	case "without_code_keys":
		return secret.WithoutCodeKeys(name, base, deadline)
	case "heredoc_secret":
		return secret.HeredocSecret(given.Docs, given.TextOnly, base, publicOK, deadline)
	}
	return nil, fmt.Errorf("no function %q", function)
}

func toWords(texts []string) []shell.Word {
	var found []shell.Word
	for _, text := range texts {
		found = append(found, shell.Word{Text: text})
	}
	return found
}

// searchWords returns what SearchWords does in the shape of the Python function: no value and no letter are null.
func searchWords(argv []string) any {
	files, options := secret.SearchWords(argv)
	triples := [][3]any{}
	for _, option := range options {
		triple := [3]any{option.Word}
		if option.TakesValue {
			triple[1] = option.Letter
		}
		if option.HasValue {
			triple[2] = option.Value
		}
		triples = append(triples, triple)
	}
	return []any{append([]string{}, files...), triples}
}
