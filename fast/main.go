package main

import (
	"bufio"
	"crypto/sha256"
	_ "embed"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"strings"
	"time"
	"unicode"
)

// plainText says whether Python and Go class every character of s alike: the port works on bytes and
// ASCII classes, so text with other spaces, digits or control characters goes to the Python program.
func plainText(s string) bool {
	for _, r := range s {
		if r < 0x20 && r != '\n' && r != '\t' || r == 0x7f || r == unicode.ReplacementChar ||
			r >= 0x80 && (unicode.IsSpace(r) || unicode.IsNumber(r) || unicode.IsControl(r) || unicode.Is(unicode.Cf, r)) {
			return false
		}
	}
	return true
}

func attempt(f func()) (why string) {
	defer func() {
		if r := recover(); r != nil {
			if h, ok := r.(handOver); ok {
				why = h.why
			} else {
				why = fmt.Sprint("crash: ", r)
			}
		}
	}()
	f()
	return ""
}

// readAll answers the differential tester: for each command on stdin, separated by \x1e, what the
// shell reader makes of it, as one JSON line, or a string that says why it hands over.
func readAll() {
	in, _ := io.ReadAll(os.Stdin)
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	words := func(ws []word) [][2]any {
		r := [][2]any{}
		for _, w := range ws {
			r = append(r, [2]any{w.s, w.opaque})
		}
		return r
	}
	enc := json.NewEncoder(out)
	enc.SetEscapeHTML(false)
	for _, c := range strings.Split(string(in), "\x1e") {
		var answer any
		if !plainText(c) {
			enc.Encode("not plain text")
			continue
		}
		why := attempt(func() {
			simples, docs, scripts := commands(c, time.Now().Add(time.Minute), 0)
			all := []any{}
			for _, s := range simples {
				env := map[string][2]any{}
				for k, v := range s.env {
					env[k] = [2]any{v.s, v.opaque}
				}
				all = append(all, []any{words(s.argv), env, words(s.writes), words(s.reads), append([]string{}, s.heredocs...), words(s.prefix)})
			}
			ds := [][2]any{}
			for _, d := range docs {
				ds = append(ds, [2]any{d.body, d.quoted})
			}
			answer = []any{all, ds, append([]string{}, scripts...)}
		})
		if why != "" {
			answer = why
		}
		enc.Encode(answer)
	}
}

// version is the plugin release this program was built from (-ldflags "-X main.version=...").
var version string

const (
	answered = 42 // what the launcher takes for "allowed, nothing to say"; no accident ends with it
	unsure   = 43 // the launcher asks the Python program

	inputMax = 32 << 20
	patience = 1500 * time.Millisecond
)

// rules lists every Python file this program answers for, with its checksum: written by tests/guard_fuzz.py record,
// once the two were compared.
//
//go:embed rules.txt
var rules string

// checkRules hands over when the Python rules are not the ones this program was compared with. The version alone
// would miss a pull between two releases.
func checkRules(plugin string) {
	var manifest struct{ Version string }
	data, err := os.ReadFile(joinPath(plugin, ".claude-plugin/plugin.json"))
	if err != nil || json.Unmarshal(data, &manifest) != nil || version == "" || manifest.Version != version {
		giveUp("built for another version of the plugin")
	}
	if rules == "" {
		giveUp("built without the checksums of the rules")
	}
	for line := range strings.Lines(rules) {
		sum, name, _ := strings.Cut(strings.TrimSuffix(line, "\n"), "  ")
		data, err := os.ReadFile(joinPath(plugin, name))
		if err != nil || fmt.Sprintf("%x", sha256.Sum256(data)) != sum {
			giveUp("the rules changed since this program was compared with them: " + name)
		}
	}
}

// hook answers one hook call: args are the plugin folder and then what launch.py would get.
func hook(args []string, input io.Reader) {
	began := time.Now()
	if pythonOnly || len(args) < 2 {
		giveUp("nothing to answer here")
	}
	plugin := realPath(args[0])
	checkRules(plugin)
	raw, err := io.ReadAll(io.LimitReader(input, inputMax))
	if err != nil || len(raw) == inputMax {
		giveUp("cannot read the whole input")
	}
	in := readInput(raw)
	switch strings.Join(args[1:], " ") {
	case "scripts/guard.py":
		guardHook(in, plugin)
	case "tools/slopstop/slop.py hook pre":
		slopPre(in, began)
	case "tools/slopstop/slop.py hook post":
		slopPost(in, began)
	case "scripts/log_event.py worktree-owner":
		worktreeOwner(in)
	case "scripts/session_start.py --late":
		lateStart(in)
	case "scripts/context_budget.py":
		contextBudget(in)
	default:
		giveUp("unknown hook")
	}
}

func main() {
	mode := ""
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	switch mode {
	case "hook":
		time.AfterFunc(patience, func() { os.Exit(unsure) })
		if why := attempt(func() { hook(os.Args[2:], os.Stdin) }); why != "" {
			if os.Getenv("NONSLOP_FAST_WHY") != "" {
				fmt.Fprintln(os.Stderr, why)
			}
			os.Exit(unsure)
		}
		os.Exit(answered)
	case "version":
		fmt.Println(version)
	case "read":
		readAll()
	case "toml": // for the differential tester: settings files separated by \x1e, each as JSON or a string with why not
		in, _ := io.ReadAll(os.Stdin)
		for _, text := range strings.Split(string(in), "\x1e") {
			var answer any
			if why := attempt(func() { answer = parseTOML(text) }); why != "" {
				answer = why
			}
			data, _ := json.Marshal(answer)
			fmt.Println(string(data))
		}
	case "hooks": // for the differential tester: hook calls separated by \x1e, a line each with why it hands over
		in, _ := io.ReadAll(os.Stdin)
		for _, call := range strings.Split(string(in), "\x1e") {
			fmt.Println(strings.ReplaceAll(attempt(func() { hook(os.Args[2:], strings.NewReader(call)) }), "\n", " "))
		}
	}
}
