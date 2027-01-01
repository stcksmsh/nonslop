// Command polldump prints what internal/polling answers, for tests/test_go_polling_parity.py to compare
// with the Python rule. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer: first the tables, for a request without a
// command. All text is base64 of its bytes, because Go's JSON would replace a lone surrogate.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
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
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "polldump:", err)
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
		var found answer
		if req.Command == nil {
			found.Tables = polling.Tables()
		} else {
			start := time.Now()
			reason, err := polling.Reason(string(*req.Command), req.Background, start.Add(time.Duration(req.Seconds*float64(time.Second))))
			found.Reason, found.Micros = []byte(reason), time.Since(start).Microseconds()
			if err != nil {
				found.Error = err.Error()
			}
		}
		if err := out.Encode(found); err != nil {
			return err
		}
	}
}
