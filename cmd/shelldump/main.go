// Command shelldump prints what internal/shell returns, for tests/test_go_shell_parity.py to compare
// with the Python reader. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer, or {"error": "OutOfTime"}. All text is
// base64 of its bytes, because Go's JSON would replace a lone surrogate.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Call     string `json:"call"` // parse, commands or tables
	Command  []byte `json:"command"`
	Expanded bool   `json:"expanded"`
	// for commands: what to ask of each simple command found
	Options []struct {
		Short string
		Long  []string
	} `json:"options"`
	HasLong []struct {
		Full    string
		Minimum int
	} `json:"has_long"`
	UsedAgain int `json:"used_again"` // for this many simple commands, and as many words of each
}

type answer struct {
	// argv, env, writes, reads, heredocs, prefix; a word is [text, expanded] and env is [name, word] pairs
	Simples  [][6][]any          `json:"simples,omitempty"`
	Heredocs [][2]any            `json:"heredocs,omitempty"` // body, quoted
	Scripts  [][]byte            `json:"scripts,omitempty"`
	Calls    [][]any             `json:"calls,omitempty"` // for each simple command: git call, script, options
	Used     []bool              `json:"used,omitempty"`
	Tables   map[string][]string `json:"tables,omitempty"`
	Error    string              `json:"error,omitempty"`
}

func main() {
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "shelldump:", err)
		os.Exit(1)
	}
}

func run(stdin io.Reader, stdout io.Writer) error {
	in := json.NewDecoder(bufio.NewReader(stdin))
	buffered := bufio.NewWriter(stdout)
	out := json.NewEncoder(buffered)
	for {
		var req request
		if err := in.Decode(&req); err == io.EOF {
			return buffered.Flush()
		} else if err != nil {
			return err
		}
		found, err := dump(req)
		if errors.Is(err, shell.ErrOutOfTime) {
			found = answer{Error: "OutOfTime"}
		} else if err != nil {
			return err
		}
		if err := out.Encode(found); err != nil {
			return err
		}
	}
}

func dump(req request) (answer, error) {
	switch req.Call {
	case "tables":
		return answer{Tables: shell.Tables()}, nil
	case "parse":
		simples, err := shell.Parse(shell.Word{Text: string(req.Command), Expanded: req.Expanded}, false)
		return answer{Simples: dumpSimples(simples)}, err
	case "commands":
		return dumpCommands(req)
	}
	return answer{}, fmt.Errorf("unknown call %q", req.Call)
}

func dumpCommands(req request) (answer, error) {
	deadline := time.Now().Add(time.Hour)
	read, err := shell.Commands(string(req.Command), deadline)
	if err != nil {
		return answer{}, err
	}
	found := answer{Simples: dumpSimples(read.Simples)}
	for _, doc := range read.Heredocs {
		found.Heredocs = append(found.Heredocs, [2]any{[]byte(doc.Body), doc.Quoted})
	}
	for _, script := range read.Scripts {
		found.Scripts = append(found.Scripts, []byte(script))
	}
	for i, s := range read.Simples {
		found.Calls = append(found.Calls, dumpCalls(s, req))
		if i >= req.UsedAgain {
			continue
		}
		targets := slices.Concat(s.Writes, s.Argv)
		for _, target := range targets[:min(len(targets), req.UsedAgain)] {
			used, err := shell.UsedAgain(target, s, read.Simples, deadline)
			if err != nil {
				return answer{}, err
			}
			found.Used = append(found.Used, used)
		}
	}
	return found, nil
}

func dumpCalls(s *shell.Simple, req request) []any {
	var git, script any
	if call := s.GitCall(); call != nil {
		config := [][]byte{}
		for _, override := range call.Config {
			config = append(config, []byte(override))
		}
		git = []any{word(call.Sub), words(call.Args), config, word(call.Directory)}
	}
	if body, ok := s.ShellBody(); ok {
		script = word(body)
	}
	calls := []any{git, script}
	for _, spec := range req.Options {
		shorts, longs, positional := shell.Options(s.Argv, spec.Short, spec.Long...)
		letters, names, has := [][]byte{}, [][]byte{}, []bool{}
		for letter := range shorts {
			letters = append(letters, []byte(letter))
		}
		slices.SortFunc(letters, slices.Compare)
		for _, name := range longs {
			names = append(names, []byte(name))
		}
		for _, long := range req.HasLong {
			has = append(has, shell.HasLong(longs, long.Full, long.Minimum))
		}
		calls = append(calls, letters, names, words(positional), has)
	}
	return calls
}

func dumpSimples(simples []*shell.Simple) [][6][]any {
	var found [][6][]any
	for _, s := range simples {
		env, heredocs := []any{}, []any{}
		for _, a := range s.Env {
			env = append(env, []any{[]byte(a.Name), word(a.Value)})
		}
		for _, text := range s.Heredocs {
			heredocs = append(heredocs, word(shell.Word{Text: text}))
		}
		found = append(found, [6][]any{words(s.Argv), env, words(s.Writes), words(s.Reads), heredocs, words(s.Prefix)})
	}
	return found
}

func words(list []shell.Word) []any {
	out := []any{}
	for _, w := range list {
		out = append(out, word(w))
	}
	return out
}

func word(w shell.Word) any {
	return []any{[]byte(w.Text), w.Expanded}
}
