// Command configdump prints what package config returns, for tests/test_go_config_parity.py to compare with
// the Python reader. It is a test program and is never shipped.
//
// Each input line is {"call": ..., "start": ..., "env": {...}}; each output line is {"result": ...} or
// {"kind": ..., "text": ...} with the name and the text of the Python exception that the error stands for.
// A config is printed as Python's repr of it, which shows types and key order.
package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"

	"github.com/stcksmsh/nonslop/internal/config"
)

type request struct {
	Call  string             `json:"call"`
	Start any                `json:"start"`
	Env   map[string]*string `json:"env"` // null unsets a variable
}

type answer struct {
	Result any    `json:"result"`
	Kind   string `json:"kind,omitempty"`
	Text   string `json:"text,omitempty"`
}

func main() {
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "configdump:", err)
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
		for name, value := range req.Env {
			var err error
			if value == nil {
				err = os.Unsetenv(name)
			} else {
				err = os.Setenv(name, *value)
			}
			if err != nil {
				return err
			}
		}
		if err := out.Encode(dump(req)); err != nil {
			return err
		}
	}
}

func dump(req request) answer {
	result, err := call(req)
	var wrong *config.Error
	var fault *config.Fault
	switch {
	case errors.As(err, &wrong):
		return answer{Kind: "ConfigError", Text: wrong.Text}
	case errors.As(err, &fault):
		return answer{Kind: fault.Kind, Text: fault.Text}
	case err != nil:
		return answer{Kind: "unknown", Text: err.Error()}
	}
	return answer{Result: result}
}

func call(req request) (any, error) {
	start, _ := req.Start.(string)
	switch req.Call {
	case "start_dir":
		return config.StartDir(req.Start)
	case "wired_elsewhere":
		where, err := config.WiredElsewhere(start)
		if where == "" {
			return nil, err
		}
		return where, err
	case "load_config":
		return loaded(config.Load(start))
	case "load_checked_config":
		return loaded(config.LoadChecked(start))
	case "side":
		return config.Side(), nil
	case "types":
		return types(), nil
	}
	return nil, fmt.Errorf("unknown call %q", req.Call)
}

func loaded(table *config.Table, root string, err error) (any, error) {
	if err != nil || table == nil {
		return nil, err
	}
	return []string{config.Repr(table), root}, nil
}

func types() any {
	tables := []any{}
	for _, t := range config.Types {
		keys := [][2]string{}
		for _, k := range t.Keys {
			keys = append(keys, [2]string{k.Key, k.Expected})
		}
		tables = append(tables, []any{t.Table, keys})
	}
	return tables
}
