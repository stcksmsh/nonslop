// Command removaldump prints what each part of a command takes away, and whether the Go guard refuses it for the worktrees
// and slice records that would go, for tests/test_go_removal_parity.py to compare with the Python guard. It is a test
// program and is never shipped. It runs no command and writes nowhere.
//
// Each input line is a request, each output line its answer. Every text but the folders is base64 of its bytes, because
// Go's JSON would replace a broken character.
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
	Command []byte `json:"command"`
	Cwd     string `json:"cwd"`
	Scratch string `json:"scratch"`
}

type answer struct {
	Removed [][][]byte `json:"removed"` // of each part
	Rule    string     `json:"rule"`
	Reason  []byte     `json:"reason"`
	Failed  bool       `json:"failed"` // the command was not read, or the rule crashed: the call is refused
}

func main() { lines.Serve(judge) }

func judge(req request) (got answer) {
	defer func() { got.Failed = recover() != nil }()
	command, deadline := string(req.Command), time.Now().Add(time.Minute)
	found := must(shell.Commands(command, deadline))
	walk := must(shell.Follow(command, req.Cwd, found.Simples, deadline))
	for _, part := range found.Simples {
		var removed [][]byte
		for _, path := range part.Removed() {
			removed = append(removed, []byte(path))
		}
		got.Removed = append(got.Removed, removed)
	}
	project := func() (*guard.Project, error) {
		table, root, err := config.Load(must(config.StartDir(req.Cwd)))
		if err == nil && table == nil {
			err = errors.New("no config for " + req.Cwd)
		}
		if err != nil {
			return nil, err
		}
		return guard.FindProject(req.Cwd, root, req.Scratch)
	}
	rule, reason, err := guard.RemovalReason(command, found, walk, kept(projects, req.Cwd+"\n"+req.Scratch, project), deadline, git)
	if err != nil {
		panic(err)
	}
	got.Rule, got.Reason = rule, []byte(reason)
	return got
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
