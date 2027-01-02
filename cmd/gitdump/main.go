// Command gitdump prints whether the Go guard refuses a command by its rules on git, files and secrets, for
// tests/test_go_git_parity.py to compare with the Python guard. It is a test program and is never shipped. It runs no
// command and writes nowhere.
//
// Each input line is a request, each output line its answer. The texts are base64 of their bytes, because Go's JSON would
// replace a broken character.
package main

import (
	"errors"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/cmd/polldump/lines"
	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/shell"
)

type request struct {
	Command  []byte `json:"command"`
	Cwd      string `json:"cwd"`
	Scratch  string `json:"scratch"`
	Subagent bool   `json:"subagent"`
}

type answer struct {
	Rule   string `json:"rule"`
	Reason []byte `json:"reason"`
	Failed bool   `json:"failed"` // the command was not read, or the rule crashed: the call is refused
}

func main() { lines.Serve(judge) }

func judge(req request) (got answer) {
	defer func() { got.Failed = recover() != nil }()
	command, deadline := string(req.Command), time.Now().Add(time.Minute)
	found := must(shell.Commands(command, deadline))
	walk := must(shell.Follow(command, req.Cwd, found.Simples, deadline))
	project := kept(projects, req.Cwd+"\n"+req.Scratch, func() (*guard.Project, error) {
		table, root, err := config.Load(must(config.StartDir(req.Cwd)))
		if err == nil && table == nil {
			err = errors.New("no config for " + req.Cwd)
		}
		if err != nil {
			return nil, err
		}
		return guard.FindProject(req.Cwd, root, req.Scratch)
	})
	rule, reason, err := guard.GitReason(command, req.Cwd, found, walk, project, req.Subagent, deadline, git)
	if err != nil {
		panic(err)
	}
	return answer{Rule: rule, Reason: []byte(reason)}
}

func must[T any](got T, err error) T {
	if err != nil {
		panic(err)
	}
	return got
}

type said struct {
	out string
	ok  bool
}

var (
	projects = map[string]*guard.Project{}
	answers  = map[string]*said{}
)

// git asks git each question once: the test asks about thousands of commands in the same few folders.
func git(limit time.Duration, cwd string, args ...string) (string, bool) {
	answer, _ := kept(answers, cwd+"\n"+strings.Join(args, "\n"), func() (*said, error) {
		out, ok := config.Git(limit, cwd, args...)
		return &said{out, ok}, nil
	})()
	return answer.out, answer.ok
}

// kept returns find, which is only called when its answer is not yet in known.
func kept[T any](known map[string]*T, key string, find func() (*T, error)) func() (*T, error) {
	return func() (found *T, err error) {
		if known[key] == nil {
			known[key], err = find()
		}
		return known[key], err
	}
}
