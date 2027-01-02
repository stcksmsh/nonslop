// Command linkdump prints why the Go guard refuses a command that may delete through a symlink, for
// tests/test_go_symlink_parity.py to compare with the Python guard. It is a test program and is never shipped. It runs no
// command and writes nowhere.
//
// Each input line is a request, each output line its answer. A command and a reason are base64 of their bytes, because
// Go's JSON would replace a broken character.
package main

import (
	"time"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command []byte `json:"command"`
	Cwd     string `json:"cwd"`
	Scratch string `json:"scratch"`
}

type answer struct {
	Reason []byte `json:"reason"`
	Failed bool   `json:"failed"` // the command was not read, or the rule crashed: the call is refused
}

// projects holds one answer of git for each folder: the test asks about thousands of commands in the same few.
var projects = map[string]*guard.Project{}

func main() { lines.Serve(judge) }

func judge(req request) (got answer) {
	defer func() { got.Failed = recover() != nil }()
	command, deadline := string(req.Command), time.Now().Add(time.Minute)
	found := must(shell.Commands(command, deadline))
	walk := must(shell.Follow(command, req.Cwd, found.Simples, deadline))
	got.Reason = []byte(must(guard.SymlinkReason(found, walk, func() (*guard.Project, error) { return project(req) }, deadline)))
	return got
}

func project(req request) (*guard.Project, error) {
	key := req.Cwd + "\n" + req.Scratch
	if projects[key] == nil {
		_, root, err := config.Load(must(config.StartDir(req.Cwd)))
		if err != nil {
			return nil, err
		}
		if projects[key], err = guard.FindProject(req.Cwd, root, req.Scratch); err != nil {
			return nil, err
		}
	}
	return projects[key], nil
}

func must[T any](got T, err error) T {
	if err != nil {
		panic(err)
	}
	return got
}
