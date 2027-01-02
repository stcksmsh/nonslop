// Command walkdump prints where the Go guard sees each part of a command run, what each writes, and whether the path
// rule refuses it, for tests/test_go_walk_parity.py to compare with the Python guard. It is a test program and is never
// shipped. It runs no command and writes nowhere.
//
// Each input line is a request, each output line its answer. Every text but cwd is base64 of its bytes, because Go's JSON
// would replace a broken character.
package main

import (
	"time"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command []byte `json:"command"`
	Cwd     string `json:"cwd"`
}

type answer struct {
	Places  [][][]byte `json:"places"` // for each part: folder, "" or "?" and the tail of every place where it may run
	Targets [][][]byte `json:"targets"`
	Reason  []byte     `json:"reason"`
	Failed  bool       `json:"failed"` // the command was not read, or the rule crashed: the call is refused
}

func main() { lines.Serve(judge) }

func judge(req request) (got answer) {
	command, deadline := string(req.Command), time.Now().Add(time.Minute)
	found, err := shell.Commands(command, deadline)
	if err != nil {
		return answer{Failed: true}
	}
	walk, err := shell.Follow(command, req.Cwd, found.Simples, deadline)
	if err != nil {
		return answer{Failed: true}
	}
	for i, part := range found.Simples {
		var places, targets [][]byte
		for _, place := range walk.Of(i) {
			mark := ""
			if place.Unknown {
				mark = "?"
			}
			places = append(places, []byte(place.Folder+mark+place.Tail))
		}
		for _, target := range part.Targets() {
			targets = append(targets, []byte(target))
		}
		got.Places, got.Targets = append(got.Places, places), append(got.Targets, targets)
	}
	defer func() { got.Failed = recover() != nil }()
	reason, err := guard.WriteReason(found, walk, func() (*guard.Project, error) { return project(req.Cwd) }, deadline)
	if err != nil {
		panic(err)
	}
	got.Reason = []byte(reason)
	return got
}

var projects = map[string]*guard.Project{}

// project returns the project of cwd. Git is asked once for each folder: the test asks about thousands of commands.
func project(cwd string) (*guard.Project, error) {
	if known := projects[cwd]; known != nil {
		return known, nil
	}
	found, err := guard.FindProject(cwd, cwd, ".claude/tmp")
	projects[cwd] = found
	return found, err
}
