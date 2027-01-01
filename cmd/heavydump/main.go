// Command heavydump prints what the Go guard answers to a Bash call, for tests/test_go_heavy_parity.py to compare the
// rules heavy-build and stdin-wait with the Python ones. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer: the tables, for a request without a command. All text is
// base64 of its bytes, because Go's JSON would replace a lone surrogate.
package main

import (
	"encoding/json"
	"log"
	"maps"
	"os"
	"strings"

	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command *[]byte `json:"command"` // null asks for the tables
	Agent   string  `json:"agent"`   // the subagent's id, "" in the main session
	Folder  string  `json:"folder"`  // of the project
}

type answer struct {
	Reason []byte              `json:"reason"` // of the refusal
	Kind   string              `json:"kind"`   // machine.Kind of the command split at its spaces
	Waits  bool                `json:"waits"`  // shell.CatWaits, also when another rule refuses the command
	Tables map[string][]string `json:"tables,omitempty"`
}

func main() {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for in.More() {
		var req request
		if err := in.Decode(&req); err != nil {
			log.Fatal("heavydump: ", err)
		}
		if err := out.Encode(judge(req)); err != nil {
			log.Fatal("heavydump: ", err)
		}
	}
}

func judge(req request) answer {
	if req.Command == nil {
		tables := machine.Tables()
		maps.Copy(tables, shell.StdinTables())
		return answer{Tables: tables}
	}
	command := string(*req.Command)
	reason := guard.Check(map[string]any{
		"cwd": req.Folder, "session_id": "s", "agent_id": req.Agent, "tool_name": "Bash", "tool_input": map[string]any{"command": command},
	})
	return answer{Reason: []byte(reason), Kind: machine.Kind(strings.Split(command, " ")), Waits: shell.CatWaits(command)}
}
