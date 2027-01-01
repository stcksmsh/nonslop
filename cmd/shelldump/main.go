// Command shelldump prints what shell.Parse returns, for tests/test_go_shell_parity.py to compare with
// the Python reader. It is a test program and is never shipped.
//
// Each input line is {"command": ..., "expanded": bool, "keywords": bool}; each output line is
// {"simples": [...]} or {"error": "OutOfTime"}. All text is base64 of its bytes, because Go's JSON
// would replace a lone surrogate.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"

	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command  []byte `json:"command"`
	Expanded bool   `json:"expanded"`
	Keywords bool   `json:"keywords"`
}

type answer struct {
	// argv, env, writes, reads, heredocs, prefix; a word is [text, expanded] and env is [name, word] pairs
	Simples [][6][]any `json:"simples"`
	Error   string     `json:"error,omitempty"`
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
		if err := out.Encode(dump(req)); err != nil {
			return err
		}
	}
}

func dump(req request) answer {
	simples, err := shell.Parse(shell.Word{Text: string(req.Command), Expanded: req.Expanded}, req.Keywords)
	if errors.Is(err, shell.ErrOutOfTime) {
		return answer{Error: "OutOfTime"}
	} else if err != nil {
		return answer{Error: err.Error()}
	}
	found := answer{Simples: [][6][]any{}}
	for _, s := range simples {
		env, heredocs := []any{}, []any{}
		for _, a := range s.Env {
			env = append(env, []any{[]byte(a.Name), word(a.Value)})
		}
		for _, text := range s.Heredocs {
			heredocs = append(heredocs, word(shell.Word{Text: text}))
		}
		found.Simples = append(found.Simples,
			[6][]any{words(s.Argv), env, words(s.Writes), words(s.Reads), heredocs, words(s.Prefix)})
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
