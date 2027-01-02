// Command attribdump prints what internal/attribution answers, for tests/test_go_attribution_parity.py to compare
// with the Python rule. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer. All text is base64 of its bytes, because Go's JSON
// would replace those that are not UTF-8.
package main

import (
	"encoding/json"
	"log"
	"os"
	"time"

	"github.com/stcksmsh/nonslop/internal/attribution"
	"github.com/stcksmsh/nonslop/internal/shell"
)

func main() {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for in.More() {
		var call struct {
			Command []byte
			Cwd     string
			Roots   []string
			Seconds float64 // until the deadline
		}
		if err := in.Decode(&call); err != nil {
			log.Fatal(err)
		}
		roots := func() ([]string, error) { return call.Roots, nil }
		start, command := time.Now(), string(call.Command)
		deadline := start.Add(time.Duration(call.Seconds * 1e9))
		found, err := shell.Commands(command, deadline)
		var walk shell.Walk
		if err == nil {
			walk, err = shell.Follow(command, call.Cwd, found.Simples, deadline)
		}
		reason := ""
		if err == nil {
			reason, err = attribution.Reason(command, walk.Folders(), roots, deadline)
		}
		took := time.Since(start)
		if err := out.Encode(map[string]any{"reason": []byte(reason), "judged": err == nil, "micros": took.Microseconds()}); err != nil {
			log.Fatal(err)
		}
	}
}
