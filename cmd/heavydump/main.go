// Command heavydump prints what the Go guard's rules for Bash answer, for tests/test_go_heavy_parity.py to compare
// heavy-build and stdin-wait with the Python ones. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer: the tables, for a request without a command. All text is
// base64 of its bytes, because Go's JSON would replace a lone surrogate.
package main

import (
	"maps"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command  *[]byte `json:"command"` // null asks for the tables
	Subagent bool    `json:"subagent"`
}

// settings turn ci-polling off, which has a test of its own.
var settings = config.Table{"rules": config.Table{"ci_polling": false}}

type answer struct {
	Reason []byte              `json:"reason"` // of the refusal
	Kind   string              `json:"kind"`   // machine.Kind of the command split at its spaces
	Waits  bool                `json:"waits"`  // shell.CatWaits, also when another rule refuses the command
	Tables map[string][]string `json:"tables,omitempty"`
}

func main() { lines.Serve(judge) }

func judge(req request) answer {
	if req.Command == nil {
		tables := machine.Tables()
		maps.Copy(tables, shell.StdinTables())
		return answer{Tables: tables}
	}
	command := string(*req.Command)
	_, reason := guard.Resources(command, false, req.Subagent, time.Now().Add(time.Minute), settings)
	return answer{Reason: []byte(reason), Kind: machine.Kind(strings.Split(command, " ")), Waits: shell.CatWaits(command)}
}
