// Command polldump prints what internal/polling answers, for tests/test_go_polling_parity.py to compare
// with the Python rule. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer: first the tables, for a request without a
// command. All text is base64 of its bytes, because Go's JSON would replace a lone surrogate.
package main

import (
	"encoding/json"
	"log"
	"os"
	"time"

	"github.com/stcksmsh/nonslop/internal/polling"
)

type request struct {
	Command    *[]byte `json:"command"` // null asks for the tables
	Background bool    `json:"background"`
	Seconds    float64 `json:"seconds"` // until the deadline
}

type answer struct {
	Reason []byte              `json:"reason"`
	Error  string              `json:"error,omitempty"`
	Micros int64               `json:"micros"` // how long it took
	Tables map[string][]string `json:"tables,omitempty"`
}

func main() {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for in.More() {
		var req request
		if err := in.Decode(&req); err != nil {
			log.Fatal("polldump: ", err)
		}
		if err := out.Encode(judge(req)); err != nil {
			log.Fatal("polldump: ", err)
		}
	}
}

func judge(req request) answer {
	if req.Command == nil {
		return answer{Tables: polling.Tables()}
	}
	start := time.Now()
	deadline := start.Add(time.Duration(req.Seconds * float64(time.Second)))
	reason, err := polling.Reason(string(*req.Command), req.Background, deadline)
	found := answer{Reason: []byte(reason), Micros: time.Since(start).Microseconds()}
	if err != nil {
		found.Error = err.Error()
	}
	return found
}
