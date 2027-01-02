// Package machine judges heavy builds: gradle, maven and cargo runs that do not go through `nonslop heavy`, which waits
// until the machine has the memory for one more. It is the Go port of the guard's part of plugin/scripts/machine.py and
// gives its answers; tests/test_go_heavy_parity.py compares the two and lists the differences.
package machine

import (
	"os"
	"path"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

var (
	infoOnly   = []string{"--stop", "--status", "--version", "-v", "-V", "--help", "-h", "-?"}
	cargoHeavy = []string{"build", "test", "check", "clippy", "run", "bench", "doc", "nextest"}
	// the global options of each tool that take a value in the next word
	cargoValue  = []string{"--manifest-path", "--color", "--config", "-Z", "-C", "--target-dir", "--lockfile-path", "--explain"}
	gradleValue = []string{"-x", "--exclude-task", "-p", "--project-dir", "-b", "--build-file", "-c", "--settings-file",
		"--tests", "-P", "-D", "--init-script", "-I", "--console", "--warning-mode", "-g", "--gradle-user-home"}
	mavenValue = []string{"-pl", "--projects", "-f", "--file", "-s", "--settings", "-P", "--activate-profiles", "-D", "-rf",
		"--resume-from", "-T", "--threads", "-gs", "--global-settings", "-t", "--toolchains", "-l", "--log-file"}
	// the gradle tasks that only report, and their options that take a value
	infoTasks = []string{"tasks", "help", "projects", "properties", "dependencies", "dependencyInsight", "buildEnvironment"}
	taskValue = []string{"--configuration", "--dependency", "--group", "--property", "--task"}
	execs     = []string{"-exec", "-execdir", "-ok", "-okdir"} // of `find`

	infoGoal = lazy(`^(?:help:[\p{L}\p{N}_-]+|dependency:(?:tree|list))$`)
	lookup   = lazy(`^-[A-Za-z]*[vV][A-Za-z]*$`) // the options of `command` that make it a lookup
	// lookupCommand is a `command` with such an option behind it, and the character in front.
	lookupCommand = lazy(`(^|[^\p{L}\p{N}_./-])command([ \t]+-[A-Za-z]*[vV])`)
)

// lazy compiles expr at its first use: most guard calls need none of these.
func lazy(expr string) func() *regexp.Regexp {
	return sync.OnceValue(func() *regexp.Regexp { return regexp.MustCompile(expr) })
}

// Tables returns the tables under their names in machine.py, for cmd/heavydump.
func Tables() map[string][]string {
	return map[string][]string{"INFO_ONLY": infoOnly, "CARGO_HEAVY": cargoHeavy, "CARGO_VALUE": cargoValue,
		"GRADLE_VALUE": gradleValue, "MAVEN_VALUE": mavenValue, "INFO_TASKS": infoTasks, "INFO_TASK_VALUE": taskValue}
}

// ConfigPath returns where the machine owner's machine.toml is.
func ConfigPath() string {
	folder := os.Getenv("XDG_CONFIG_HOME")
	if !filepath.IsAbs(folder) {
		folder = pypath.ExpandUser("~/.config")
	}
	return folder + "/nonslop/machine.toml"
}

// Enforced is false only when the machine owner's machine.toml says `enforce = false`. A file that is missing or cannot
// be read leaves the rule on.
func Enforced() bool {
	table, err := config.Read(ConfigPath())
	if err != nil {
		return true
	}
	// config.Read lays a [profile.<side>] over the file, but the profiles of this file are another thing and may not
	// turn the rule off.
	profiles, _ := table["profile"].(config.Table)
	own, _ := profiles[config.Side()].(config.Table)
	_, laid := own["enforce"]
	return laid || table["enforce"] != false
}

// Builds returns the heavy builds that command runs outside `nonslop heavy`, each once, by its program and first
// argument. It returns an error when the command cannot be read before deadline.
func Builds(command string, deadline time.Time) (names []string, err error) {
	// The reader takes `command -v gradle` for `gradle`; `type gradle` is the same lookup, and runs nothing.
	found, err := shell.Commands(lookupCommand().ReplaceAllString(command, "${1}type${2}"), deadline)
	if err != nil {
		return nil, err
	}
	simples := found.Simples
	for _, simple := range found.Simples {
		for _, script := range findRuns(texts(simple)) {
			inside, err := shell.Commands(script, deadline)
			if err != nil {
				return nil, err
			}
			simples = append(simples, inside.Simples...)
		}
	}
	for _, simple := range simples {
		if argv := texts(simple); Kind(argv) != "" {
			if name := buildName(argv); !slices.Contains(names, name) {
				names = append(names, name)
			}
		}
	}
	return names, nil
}

func texts(simple *shell.Simple) []string {
	argv := make([]string, len(simple.Argv))
	for i, word := range simple.Argv {
		argv[i] = word.Text
	}
	return argv
}

// Kind returns the kind of a build that needs memory from the pool, "gradle", "cargo" or "default", and "" for any
// other command.
func Kind(argv []string) string {
	prefix, argv := shell.PastWrappers(argv)
	names := make([]string, len(prefix))
	for i, word := range prefix {
		names[i] = path.Base(word)
	}
	if at := slices.Index(names, "command"); at >= 0 && slices.ContainsFunc(prefix[at+1:], lookup().MatchString) {
		return ""
	}
	if len(argv) == 0 {
		return ""
	}
	name, args := path.Base(argv[0]), argv[1:]
	switch name {
	case "cargo":
		if i := cargoSub(args); i < len(args) && slices.Contains(cargoHeavy, args[i]) {
			return "cargo"
		}
	case "gradle", "gradlew", "mvn":
		// xargs appends words that are not seen here
		if !slices.Contains(names, "xargs") && onlyReports(name == "mvn", args) {
			return ""
		}
		if name == "mvn" {
			return "default"
		}
		return "gradle"
	}
	return ""
}

// onlyReports reports whether a gradle or maven call builds nothing: it has no task and asks for information, or all its
// tasks only report. A word that the shell expands may be a task.
func onlyReports(maven bool, args []string) bool {
	if slices.ContainsFunc(args, func(arg string) bool { return strings.ContainsAny(arg, "$`") }) {
		return false
	}
	builds := func(task string) bool { return !slices.Contains(infoTasks, task[strings.LastIndexByte(task, ':')+1:]) }
	valued := slices.Concat(gradleValue, taskValue)
	if maven {
		builds = func(goal string) bool { return !infoGoal().MatchString(goal) }
		valued = mavenValue
	}
	var tasks []string
	for i := 0; i < len(args); i++ {
		if slices.Contains(valued, args[i]) {
			i++
		} else if !strings.HasPrefix(args[i], "-") {
			tasks = append(tasks, args[i])
		}
	}
	if len(tasks) == 0 {
		return slices.ContainsFunc(args, func(arg string) bool { return slices.Contains(infoOnly, arg) })
	}
	return !slices.ContainsFunc(tasks, builds)
}

// cargoSub returns where the subcommand stands in the arguments of cargo, behind `+toolchain` and the global options.
func cargoSub(args []string) int { return pastOptions(args, "-+", cargoValue) }

// pastOptions returns the index of the first of args that does not start with one of marks and is no option's value. It
// may be past their end.
func pastOptions(args []string, marks string, valued []string) (i int) {
	for i < len(args) && args[i] != "" && strings.Contains(marks, args[i][:1]) {
		if slices.Contains(valued, args[i]) {
			i++
		}
		i++
	}
	return i
}

// buildName is the program of a build and its first argument that is no option.
func buildName(argv []string) string {
	program, args := argv[0], argv[1:]
	at := 0
	switch path.Base(program) {
	case "cargo":
		at = cargoSub(args)
	case "mvn":
		at = pastOptions(args, "-", mavenValue)
	default:
		at = pastOptions(args, "-", gradleValue)
	}
	if at < len(args) {
		return program + " " + args[at]
	}
	return program
}

// findRuns returns each command that a `find` runs, as shell text.
func findRuns(argv []string) (scripts []string) {
	if len(argv) == 0 || path.Base(argv[0]) != "find" {
		return nil
	}
	for i, arg := range argv {
		if !slices.Contains(execs, arg) {
			continue
		}
		var script strings.Builder
		for _, word := range argv[i+1:] {
			if word == ";" || word == "+" {
				break
			}
			script.WriteString("'" + strings.ReplaceAll(word, "'", `'"'"'`) + "' ")
		}
		scripts = append(scripts, script.String())
	}
	return scripts
}
