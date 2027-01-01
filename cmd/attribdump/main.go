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
)

type request struct {
	Command []byte   `json:"command"`
	Cwd     string   `json:"cwd"`
	Roots   []string `json:"roots"`
	Seconds float64  `json:"seconds"` // until the deadline
}

type answer struct {
	Reason []byte `json:"reason"`
	Error  string `json:"error,omitempty"`
	Micros int64  `json:"micros"` // how long it took
}

func main() {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for in.More() {
		var req request
		if err := in.Decode(&req); err != nil {
			log.Fatal("attribdump: ", err)
		}
		if err := out.Encode(judge(req)); err != nil {
			log.Fatal("attribdump: ", err)
		}
	}
}

func judge(req request) answer {
	start := time.Now()
	deadline := start.Add(time.Duration(req.Seconds * float64(time.Second)))
	reason, err := attribution.Reason(string(req.Command), req.Cwd, req.Roots, deadline)
	found := answer{Reason: []byte(reason), Micros: time.Since(start).Microseconds()}
	if err != nil {
		found.Error = err.Error()
	}
	return found
}
