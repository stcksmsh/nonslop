// Command pathdump prints what the Go guard's path rule answers, for tests/test_go_path_parity.py to compare with the
// Python one. It is a test program and is never shipped.
//
// Each input line is a request, each output line its answer. The path and the reason are base64 of their bytes,
// because Go's JSON would replace a broken character.
package main

import (
	"log"
	"os"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Path    []byte             `json:"path"`
	Cwd     string             `json:"cwd"`
	Root    string             `json:"root"`
	Scratch string             `json:"scratch"`
	Env     map[string]*string `json:"env"` // null unsets a variable
}

type answer struct {
	Reason []byte `json:"reason"`
	Failed bool   `json:"failed"` // the rule crashed, which refuses the call
}

func main() { lines.Serve(judge) }

func judge(req request) (got answer) {
	for name, value := range req.Env {
		var err error
		if value == nil {
			err = os.Unsetenv(name)
		} else {
			err = os.Setenv(name, *value)
		}
		if err != nil {
			log.Fatal(err)
		}
	}
	defer func() { got.Failed = recover() != nil }()
	project, err := guard.FindProject(req.Cwd, req.Root, req.Scratch)
	if err != nil {
		panic(err)
	}
	return answer{Reason: []byte(project.PathReason(string(req.Path), shell.Place{Folder: req.Cwd}))}
}
