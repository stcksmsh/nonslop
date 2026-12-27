package main

import (
	"regexp"
	"slices"
	"strings"
)

// The Python programs read a command a second time with what it runs through variables, pipes, functions
// and scripts written out (plainly.py). Here nothing is written out: a command in which that second
// reading may see more than the first goes to Python.

var (
	// a definition may follow any keyword (`do f() {`), so the name form is taken wherever it stands
	function = regexp.MustCompile(`(?:^|[;&|({!\s])function[ \t]+[^\s(){}]+(?:[\s\\]|#[^\n]*\n)*[({]|[^\s(){};&|][\s\\]*\([\s\\]*\)(?:[\s\\]|#[^\n]*\n)*[{(]`)
	variable = regexp.MustCompile(`\$\{?[#!]?([\pL\pN_]+)`)
	assigned = regexp.MustCompile(`^([A-Za-z_][A-Za-z0-9_]*)\+?=`)
	fallback = regexp.MustCompile(`\$\{[\pL\pN_]+(?:\[[^\]]*\])?:?-|\$'`)
	starts   = regexp.MustCompile(`system|popen|Popen|call|check_output|run|getoutput|getstatusoutput|exec|spawn|qx|passthru|` + "`")

	declares = set("export", "declare", "typeset", "local", "readonly", "read", "mapfile", "readarray", "getopts")
	carriers = set("flock", "setpriv", "prlimit", "taskset", "chrt", "unshare", "strace", "ltrace", "watch", "script")
	findActs = regexp.MustCompile(`^-(?:delete|exec|execdir|ok|okdir|fprint.*|fls)$`)
	// what xargs may run on a list of names: these print no file's text
	safeXargs = set("wc", "ls", "echo", "basename", "dirname", "stat", "file", "du", "md5sum", "sha256sum")
	copies    = set("tee", "cp", "mv")
)

// checkRoundabout gives up when `text`, the command without heredoc bodies that no shell runs, may run
// more than its words show.
func checkRoundabout(text string, simples []*simple) {
	if function.MatchString(text) {
		giveUp("shell function")
	}
	if fallback.MatchString(text) {
		giveUp("variable with a fallback")
	}
	checkVariables(text, simples)
	saves := slices.ContainsFunc(simples, func(c *simple) bool { return len(c.writes) > 0 || copies[c.prog()] })
	for _, c := range simples {
		prog := c.prog()
		if carriers[prog] || prog == "eval" || prog == "set" {
			giveUp("program: " + prog)
		}
		for i, w := range c.prefix {
			switch lastPart(w.s) {
			case "xargs":
				if !safeXargs[prog] {
					giveUp("xargs")
				}
			case "env":
				if slices.ContainsFunc(c.prefix[i:], func(o word) bool {
					return strings.HasPrefix(o.s, "-S") || strings.HasPrefix(o.s, "--s")
				}) {
					giveUp("env that splits a string")
				}
			}
		}
		if len(c.argv) == 0 {
			continue
		}
		args := texts(c.argv[1:])
		if runsStdin(c) {
			if anyOpaque(c.argv) {
				giveUp("a shell given a substitution")
			}
			if _, has := shellBody(c); has {
				if strings.Contains(strings.Join(args, " "), "$") {
					giveUp("variable in a shell script")
				}
			} else if !slices.ContainsFunc(args, func(a string) bool { return a != "-" && !strings.HasPrefix(a, "/dev/") && !strings.HasPrefix(a, "-") }) ||
				slices.Contains(args, "-s") || slices.Contains(args, "-") {
				giveUp("a shell that reads its input")
			}
		}
		if saves && (shells[prog] || prog == "source" || prog == "." || strings.Contains(c.argv[0].s, "/")) {
			giveUp("runs a file it may have written")
		}
		if (interpreter.MatchString(prog) && !shells[prog] || awks[prog]) && slices.ContainsFunc(args, starts.MatchString) {
			giveUp("code that starts a program")
		}
		if prog == "find" && slices.ContainsFunc(args, findActs.MatchString) {
			giveUp("find that acts")
		}
	}
}

// checkVariables gives up when a word is built from a variable the command itself sets.
func checkVariables(text string, simples []*simple) {
	used := map[string]bool{}
	for _, m := range variable.FindAllStringSubmatch(text, -1) {
		used[m[1]] = true
	}
	if len(used) == 0 {
		return
	}
	for _, c := range simples {
		for name := range c.env {
			if used[strings.TrimSuffix(name, "+")] {
				giveUp("variable set in the command")
			}
		}
		prog := c.prog()
		if !declares[prog] && prog != "for" && prog != "select" && prog != "printf" {
			continue
		}
		for _, w := range c.argv[1:] {
			if m := assigned.FindStringSubmatch(w.s); m != nil && used[m[1]] || used[w.s] {
				giveUp("variable set in the command")
			}
		}
	}
}
