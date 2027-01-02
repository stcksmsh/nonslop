// Package guard is the PreToolUse check of a tool call: the Go port of plugin/scripts/guard.py. PENDING in
// tests/guard_diff.py lists the rules that are not ported yet. This file is the frame around the rules: whether
// the project is wired, what a call gets when its config cannot be read, and the types of the input.
package guard

import (
	"errors"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/hook"
	"github.com/stcksmsh/nonslop/internal/shell"
)

// gitLimit is what all git calls of one run may take together. Claude Code lets a call through when its
// hook has not answered after 120 s.
var gitLimit = 50 * time.Second

var editTools = []string{"Edit", "Write", "MultiEdit", "NotebookEdit"}

// Check returns why a tool call is refused, or "" to allow it.
func Check(input map[string]any) string { return check(input, verdict) }

// A rules function returns the rule that refuses a call and why, or "" twice. cwd is the folder the call is made
// from, also when the config is that of a repository below it. root is the folder of the config.
type rules func(input map[string]any, table config.Table, cwd, root string) (rule, reason string)

func check(input map[string]any, judge rules) string {
	config.GitDeadline = time.Now().Add(gitLimit)
	unread, _ := input[hook.Unread].(string)
	if cwd, _ := input["cwd"].(string); unread != "" && strings.ContainsRune(cwd, utf8.RuneError) {
		crash("ValueError", unread) // the folder is not the one that will be used
	}
	cwd, err := config.Cwd(input["cwd"])
	if err != nil {
		fail(err)
	}
	start, err := config.StartDir(cwd)
	if err != nil {
		fail(err)
	}
	table, root, err := config.Load(start)
	if err != nil || table == nil {
		return unchecked(input, start, err)
	}
	log := logger{table, root, input}
	defer func() {
		if crash := recover(); crash != nil {
			log.crash(hook.CrashText(crash))
			panic(crash)
		}
	}()
	if unread != "" {
		crash("ValueError", unread)
	}
	rule, reason := judge(input, table, cwd, root)
	if rule != "" {
		log.deny(rule)
	}
	return reason
}

// unchecked says why a call is refused when there is no config to check it with: the file cannot be read,
// or a subagent's worktree lost the one that its main checkout or origin still has.
func unchecked(input map[string]any, start string, problem error) string {
	subagent := !config.Empty(input["agent_id"])
	if problem == nil {
		if !subagent {
			return ""
		}
		where, err := config.WiredElsewhere(start)
		if err != nil {
			fail(err)
		}
		if where == "" {
			return ""
		}
		return ".nonslop.toml is missing from this worktree, but " + where + " has one, so this project is wired " +
			"and the guard cannot check this call. Do not delete or move .nonslop.toml; report BLOCKED to " +
			"the coordinator."
	}
	if !subagent && repairs(input, start) {
		return ""
	}
	var wrong *config.Error
	if !errors.As(problem, &wrong) {
		fail(problem)
	}
	if subagent {
		return wrong.Text + ". The guard cannot check calls until it parses; report BLOCKED to the coordinator."
	}
	return wrong.Text + ". The guard cannot check calls until it parses. Fix .nonslop.toml in the main checkout " +
		"(Read and Edit of that file are let through), or ask the owner to."
}

// repairs reports whether a call reads or edits the config itself, in the main checkout.
func repairs(input map[string]any, start string) bool {
	tool, _ := input["tool_name"].(string)
	if input[hook.Unread] != nil || tool != "Read" && tool != "Grep" && !slices.Contains(editTools, tool) {
		return false
	}
	named, _ := input["tool_input"].(map[string]any)
	target, ok := named["file_path"].(string)
	if !ok {
		target, _ = named["path"].(string)
	}
	if target == "" {
		return false
	}
	same, err := config.IsMainConfig(start, target)
	if err != nil {
		fail(err)
	}
	return same
}

// verdict asks the rules for the tool. It refuses, by a crash, a call whose input or settings are not of the type they
// read.
func verdict(input map[string]any, table config.Table, cwd, root string) (rule, reason string) {
	scratch := ".claude/tmp"
	if value, given := section(table, "env")["scratch"]; given {
		if scratch, given = value.(string); !given {
			crash("TypeError", "[env].scratch must be a path string, got "+config.Repr(value))
		}
	}
	if strings.ContainsRune(cwd, 0) {
		crash("ValueError", "embedded null byte")
	}
	fields, ok := input["tool_input"].(map[string]any)
	if !ok && !config.Empty(input["tool_input"]) {
		crash("TypeError", "tool_input is not an object")
	}
	settings := section(table, "guard")
	tool, ok := input["tool_name"].(string)
	if !ok && input["tool_name"] != nil {
		crash("TypeError", "tool_name is not a string")
	}
	switch {
	case slices.Contains(editTools, tool):
		path := fields["file_path"]
		if config.Empty(path) {
			path = fields["notebook_path"]
		}
		name, ok := path.(string)
		if !ok && !config.Empty(path) {
			crash("TypeError", "file_path is not a string")
		}
		if name == "" {
			return "", ""
		}
		p, err := FindProject(cwd, root, scratch)
		if err != nil {
			fail(err)
		}
		if reason := p.PathReason(name, shell.Place{Folder: cwd}); reason != "" {
			return "path-guard", reason
		}
	case tool == "Read" || tool == "Grep":
		hit := secretFile(tool, fields, cwd)
		if on, given := settings["secret_read"].(bool); hit != "" && (on || !given) {
			return "secret-read", secretMessage(hit)
		}
	case tool == "Bash":
		command, ok := fields["command"].(string)
		if _, given := fields["command"]; given && !ok {
			crash("TypeError", "command is not a string")
		}
		return bash(command, cwd, root, scratch, !config.Empty(fields["run_in_background"]), !config.Empty(input["agent_id"]), table)
	}
	return "", ""
}

// section returns a table of the config, which may be absent.
func section(table config.Table, name string) config.Table {
	value, given := table[name]
	found, ok := value.(config.Table)
	if given && !ok {
		crash("TypeError", "["+name+"] must be a table")
	}
	return found
}

func crash(kind, text string) { panic(hook.Crash(kind + ": " + text)) }

// fail crashes with an error of the config package.
func fail(err error) {
	var fault *config.Fault
	if errors.As(err, &fault) {
		crash(fault.Kind, fault.Text)
	}
	panic(err)
}
