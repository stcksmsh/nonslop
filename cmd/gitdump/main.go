// Command gitdump prints whether the Go guard refuses a command by its rules on git, files and secrets, for
// tests/test_go_git_parity.py to compare with the Python guard. It is a test program and is never shipped. It runs no
// command and writes nowhere.
//
// Each input line is a request, each output line its answer. The texts are base64 of their bytes, because Go's JSON would
// replace a broken character.
package main

import (
	"fmt"
	"sync"
	"time"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command  []byte `json:"command"`
	Cwd      string `json:"cwd"`
	Root     string `json:"root"` // the folder of the config
	Scratch  string `json:"scratch"`
	Subagent bool   `json:"subagent"`
	Hangs    bool   `json:"hangs"` // git never answers: wait for it only once, and not for long
}

type answer struct {
	Rule   string `json:"rule"`
	Reason []byte `json:"reason"`
	Failed bool   `json:"failed"` // the command was not read, or the rule crashed: the call is refused
}

func main() {
	type two struct{ top, main string }
	known := map[string]func() (two, error){}
	guard.Roots = func(cwd string) (string, string, error) {
		found, err := once(known, cwd, func() (got two, err error) {
			got.top, got.main, err = config.Roots(cwd)
			return got, err
		})()
		return found.top, found.main, err
	}
	lines.Serve(judge)
}

func judge(req request) (got answer) {
	defer func() { got.Failed = got.Failed || recover() != nil }()
	if req.Hangs && config.GitDeadline.IsZero() {
		config.GitDeadline = time.Now().Add(time.Second / 4)
	}
	rule, reason, err := refused(req, string(req.Command), time.Now().Add(time.Minute))
	return answer{Rule: rule, Reason: []byte(reason), Failed: err != nil}
}

func refused(req request, command string, deadline time.Time) (rule, reason string, err error) {
	found, err := shell.Commands(command, deadline)
	if err != nil {
		return "", "", err
	}
	walk, err := shell.Follow(command, req.Cwd, found.Simples, deadline)
	if err != nil {
		return "", "", err
	}
	project := once(projects, req.Cwd, func() (*guard.Project, error) { return guard.FindProject(req.Cwd, req.Root, req.Scratch) })
	return guard.GitReason(command, req.Cwd, req.Scratch, found, walk, project, req.Subagent, deadline, git)
}

// git is asked each question once: the test has thousands of commands in the same few folders.
var (
	projects = map[string]func() (*guard.Project, error){}
	answers  = map[string]func() (string, bool){}
)

func git(limit time.Duration, cwd string, args ...string) (string, bool) {
	return once(answers, fmt.Sprintf("%q %q", cwd, args), func() (string, bool) { return config.Git(limit, cwd, args...) })()
}

func once[A, B any](known map[string]func() (A, B), key string, find func() (A, B)) func() (A, B) {
	if known[key] == nil {
		known[key] = sync.OnceValues(find)
	}
	return known[key]
}
