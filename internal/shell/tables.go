package shell

import (
	"fmt"
	"slices"
)

const (
	maxDepth      = 3
	runnerUnknown = 16 // options of one runner call read both ways, at most
	maxNesting    = 8  // substitutions open around a `<<`, at most
)

// The tables are slices, not maps, because a map is built each time the program starts.
var (
	separators     = []string{";", "&&", "||", "|", "|&", "&", "(", ")", "\n"}
	outRedirects   = []string{">", ">>", ">|", "&>", "&>>"}
	shells         = []string{"bash", "sh", "zsh", "dash", "ksh", "fish"}
	busyboxShells  = []string{"sh", "ash", "hush"} // `busybox sh ...` runs a shell
	stdinNames     = []string{"/dev/stdin", "/dev/fd/0", "-"}
	shellKeywords  = []string{"if", "then", "elif", "else", "fi", "while", "until", "do", "done", "esac", "{", "}", "!", "coproc", "time"}
	heads          = []string{"for", "select", "case", "function"}
	gitGlobalValue = []string{"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix",
		"--config-env", "--list-cmds", "--attr-source"}

	// runnerFlags are the runner options known to take no value; any other may take one, and both
	// readings are judged.
	runnerFlags = []string{"-y", "--yes", "--no", "-q", "--quiet", "-v", "--verbose", "--frozen", "--locked", "--no-sync",
		"--isolated", "--all-extras", "--no-dev", "--offline", "--active", "--no-project", "--exact",
		"--recursive", "-r", "--parallel", "--silent", "-s"}
	// runnerShell are the runner options that make the rest a shell script: `npx -c '<script>'`.
	runnerShell = []string{"-c", "--call", "--shell-mode"}
)

// program is a command that runs another one, with its options that take a value.
type program struct {
	name, sub  string // sub is the subcommand that runs the other command, "" when it needs none
	takesValue []string
}

// wrappers are the runner prefixes that are taken off a command.
var wrappers = []program{
	{"sudo", "", []string{"-u", "-g", "-C", "-h", "-p", "-U"}},
	{"env", "", []string{"-u", "-C", "-S"}},
	{"nice", "", []string{"-n"}},
	{"ionice", "", []string{"-c", "-n", "-p"}},
	{"timeout", "", []string{"-s", "-k"}},
	{"nohup", "", nil},
	{"time", "", nil},
	{"command", "", nil},
	{"exec", "", []string{"-a"}},
	{"builtin", "", nil},
	{"stdbuf", "", []string{"-i", "-o", "-e"}},
	{"xargs", "", []string{"-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"}},
	{"setsid", "", nil},
	{"chronic", "", nil},
}

// runners are the package managers' ways to run a command.
var runners = []program{
	{"uv", "run", []string{"--with", "-w", "--with-editable", "--with-requirements", "--python", "-p", "--project",
		"--directory", "--package", "--extra", "--group", "--only-group", "--env-file", "--index",
		"--index-url", "-i", "--extra-index-url", "--default-index"}},
	{"npx", "", []string{"-p", "--package", "-w", "--workspace"}},
	{"npm", "exec", []string{"-p", "--package", "-w", "--workspace"}},
	{"pnpm", "exec", []string{"--filter", "-F", "--dir", "-C"}},
	{"pnpm", "dlx", []string{"--package", "--dir", "-C"}},
	{"yarn", "exec", nil},
}

// IsSeparator reports whether op ends a simple command; any other operator is a redirection.
func IsSeparator(op string) bool { return slices.Contains(separators, op) }

// IsShell reports whether name is a shell's program name.
func IsShell(name string) bool { return slices.Contains(shells, name) }

// IsKeyword reports whether word is one of the shell's own that a command may stand behind:
// `then git ...`, `{ rm x; }`.
func IsKeyword(word string) bool { return slices.Contains(shellKeywords, word) }

// IsHead reports whether word is a keyword followed by words of its own, not by a command.
func IsHead(word string) bool { return slices.Contains(heads, word) }

// Tables returns every table and limit under its name in the Python reader, for cmd/shelldump: the
// parity test finds with it an entry that only one of the two readers has.
func Tables() map[string][]string {
	programs := func(list []program) (out []string) {
		for _, p := range list {
			out = append(out, fmt.Sprintf("%s %s:", p.name, p.sub))
			for _, option := range p.takesValue {
				out = append(out, fmt.Sprintf("%s %s: %s", p.name, p.sub, option))
			}
		}
		return out
	}
	return map[string][]string{
		"SEPARATORS": separators, "OUT_REDIRECTS": outRedirects, "SHELLS": shells, "BUSYBOX_SHELLS": busyboxShells,
		"STDIN": stdinNames, "KEYWORDS": shellKeywords, "HEADS": heads, "GIT_GLOBAL_VALUE": gitGlobalValue,
		"RUNNER_FLAGS": runnerFlags, "RUNNER_SHELL": runnerShell,
		"WRAPPERS": programs(wrappers), "RUNNERS": programs(runners),
		"MAX_DEPTH": {fmt.Sprint(maxDepth)}, "RUNNER_UNKNOWN": {fmt.Sprint(runnerUnknown)}, "MAX_NESTING": {fmt.Sprint(maxNesting)},
	}
}
