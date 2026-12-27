package main

// A port of plugin/tools/slopstop/shellcmd.py. Every function here answers exactly what the Python
// one of the same name answers, or hands over; tests/test_guard_fast.py compares the two. Commands
// with characters that Python and Go class differently never get here (see plainText in main.go).

import (
	"slices"
	"sort"
	"strings"
	"time"
)

const (
	maxDepth      = 3
	maxNesting    = 8
	runnerUnknown = 16
	mark          = "NONSLOP\x00MARK" // a word no command holds
)

// handOver is the panic value that sends the call to the Python program.
type handOver struct{ why string }

func giveUp(why string) { panic(handOver{why}) }

// word is an argument; opaque when it held a substitution, whose output is not in it.
type word struct {
	s      string
	opaque bool
}

func set(names ...string) map[string]bool {
	m := map[string]bool{}
	for _, n := range names {
		m[n] = true
	}
	return m
}

var (
	separators   = set(";", "&&", "||", "|", "|&", "&", "(", ")", "\n")
	outRedirects = set(">", ">>", ">|", "&>", "&>>")
	shells       = set("bash", "sh", "zsh", "dash", "ksh", "fish")
	busyboxShell = set("sh", "ash", "hush")
	stdinNames   = set("/dev/stdin", "/dev/fd/0", "-")
	wrappers     = map[string]map[string]bool{
		"sudo": set("-u", "-g", "-C", "-h", "-p", "-U"), "env": set("-u", "-C", "-S"), "nice": set("-n"),
		"ionice": set("-c", "-n", "-p"), "timeout": set("-s", "-k"), "nohup": set(), "time": set(),
		"command": set(), "exec": set("-a"), "builtin": set(), "stdbuf": set("-i", "-o", "-e"),
		"xargs": set("-I", "-n", "-P", "-d", "-L", "-s", "-a", "-E"), "setsid": set(), "chronic": set(),
	}
	keywords = set("if", "then", "elif", "else", "fi", "while", "until", "do", "done", "esac", "{", "}", "!",
		"coproc", "time")
	runners = []struct {
		prog, sub string
		values    map[string]bool
	}{
		{"uv", "run", set("--with", "-w", "--with-editable", "--with-requirements", "--python", "-p", "--project",
			"--directory", "--package", "--extra", "--group", "--only-group", "--env-file", "--index",
			"--index-url", "-i", "--extra-index-url", "--default-index")},
		{"npx", "", set("-p", "--package", "-w", "--workspace")},
		{"npm", "exec", set("-p", "--package", "-w", "--workspace")},
		{"pnpm", "exec", set("--filter", "-F", "--dir", "-C")},
		{"pnpm", "dlx", set("--package", "--dir", "-C")},
		{"yarn", "exec", set()},
	}
	runnerFlags = set("-y", "--yes", "--no", "-q", "--quiet", "-v", "--verbose", "--frozen", "--locked",
		"--no-sync", "--isolated", "--all-extras", "--no-dev", "--offline", "--active", "--no-project",
		"--exact", "--recursive", "-r", "--parallel", "--silent", "-s")
	runnerShell = set("-c", "--call", "--shell-mode")
	operators   = []string{"&>>", "<<<", "&&", "||", "|&", "&>", ">>", ">|", ">&", "<&", ";", "|", "&", "(", ")", ">", "<"}
)

// simple is one simple command: `A=1 prog arg ... > out`.
type simple struct {
	argv     []word
	env      map[string]word
	writes   []word
	reads    []word
	heredocs []string
	prefix   []word
}

func newSimple() *simple { return &simple{env: map[string]word{}} }

func lastPart(s string) string { return s[strings.LastIndexByte(s, '/')+1:] }

func (c *simple) prog() string {
	if len(c.argv) == 0 {
		return ""
	}
	return lastPart(c.argv[0].s)
}

func isLetter(c byte) bool { return c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' }
func isDigit(c byte) bool  { return c >= '0' && c <= '9' }

// assignEnd is the index of the `=` of `NAME=...`, or -1.
func assignEnd(s string) int {
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c == '=':
			if i == 0 {
				return -1
			}
			return i
		case c == '_' || isLetter(c) || isDigit(c) && i > 0:
		default:
			return -1
		}
	}
	return -1
}

func matchingParen(text string, start int) int {
	depth := 1
	var quote byte
	for j := start; j < len(text); j++ {
		c := text[j]
		switch {
		case quote != 0:
			if c == '\\' && quote == '"' {
				j++
			} else if c == quote {
				quote = 0
			}
		case c == '\'' || c == '"':
			quote = c
		case c == '\\':
			j++
		case c == '(':
			depth++
		case c == ')':
			depth--
			if depth == 0 {
				return j
			}
		}
	}
	return len(text)
}

type token struct {
	op bool
	w  word
}

type docAt struct {
	at   int
	body string
}

func indexFrom(s, sub string, from int) int {
	if from > len(s) {
		return -1
	}
	if i := strings.Index(s[from:], sub); i >= 0 {
		return from + i
	}
	return -1
}

func orEnd(i, n int) int {
	if i < 0 {
		return n
	}
	return i
}

func allDigits(s string) bool {
	for i := 0; i < len(s); i++ {
		if !isDigit(s[i]) {
			return false
		}
	}
	return s != ""
}

// delimiterClass is `[^\s'"<>|;&()]`.
func delimiterClass(c byte) bool { return strings.IndexByte(" \t\n\r\f\v'\"<>|;&()", c) < 0 }

// delimiterWord matches `(['"]?)([^\s'"<>|;&()]+)\1` at the start of s: the word and the length matched.
func delimiterWord(s string) (string, int) {
	i := 0
	var quote byte
	if s != "" && (s[0] == '\'' || s[0] == '"') {
		quote = s[0]
		i = 1
	}
	j := i
	for j < len(s) && delimiterClass(s[j]) {
		j++
	}
	if j == i {
		return "", 0
	}
	if quote != 0 {
		if j >= len(s) || s[j] != quote {
			return "", 0
		}
		return s[i:j], j + 1
	}
	return s[i:j], j
}

func lex(source word) (tokens []token, subs []string, bodies []docAt) {
	text := source.s
	n := len(text)
	outside, expanded, inWord := source.opaque, source.opaque, false
	var buf []byte
	type open struct {
		delimiter string
		tabs      bool
		at        int
	}
	var docs []open
	flush := func() {
		if inWord {
			tokens = append(tokens, token{w: word{string(buf), expanded}})
			buf = buf[:0]
			inWord, expanded = false, outside
		}
	}
	substitution := func(j int) int {
		expanded = true
		end := matchingParen(text, j+1)
		subs = append(subs, text[min(j+1, n):end])
		return end + 1
	}
	tick := func(i int) int {
		end := orEnd(indexFrom(text, "`", i+1), n)
		subs = append(subs, text[min(i+1, n):end])
		expanded = true
		return end + 1
	}
	for i := 0; i < n; {
		c := text[i]
		switch {
		case c == '\n':
			flush()
			tokens = append(tokens, token{op: true, w: word{s: "\n"}})
			i++
			for _, d := range docs { // the bodies start on the next line
				var lines []string
				for i < n {
					end := orEnd(indexFrom(text, "\n", i), n)
					line := text[i:end]
					i = min(end+1, n)
					stripped := line
					if d.tabs {
						stripped = strings.TrimLeft(line, "\t")
					}
					if stripped == d.delimiter {
						break
					}
					lines = append(lines, line)
				}
				bodies = append(bodies, docAt{d.at, strings.Join(lines, "\n")})
			}
			docs = nil
			continue
		case c == ' ' || c == '\t':
			flush()
			i++
			continue
		case c == '#' && !inWord:
			i = orEnd(indexFrom(text, "\n", i), n)
			continue
		case c == '\\':
			if i+1 < n && text[i+1] == '\n' {
				i += 2
				continue
			}
			if i+1 < n {
				buf = append(buf, text[i+1])
			}
			inWord = true
			i += 2
			continue
		case c == '\'':
			end := orEnd(indexFrom(text, "'", i+1), n)
			buf = append(buf, text[min(i+1, n):end]...)
			inWord = true
			i = end + 1
			continue
		case c == '"':
			inWord = true
			i++
			for i < n && text[i] != '"' {
				switch {
				case text[i] == '\\' && i+1 < n:
					buf = append(buf, text[i+1])
					i += 2
				case strings.HasPrefix(text[i:], "$("):
					i = substitution(i + 1)
				case text[i] == '`':
					i = tick(i)
				default:
					buf = append(buf, text[i])
					i++
				}
			}
			i++
			continue
		case strings.HasPrefix(text[i:], "$("), strings.HasPrefix(text[i:], "<("), strings.HasPrefix(text[i:], ">("):
			inWord = true
			i = substitution(i + 1)
			continue
		case c == '`':
			inWord = true
			i = tick(i)
			continue
		case strings.HasPrefix(text[i:], "<<") && !strings.HasPrefix(text[i:], "<<<"):
			flush()
			i += 2
			tabs := strings.HasPrefix(text[i:], "-")
			if tabs {
				i++
			}
			rest := strings.TrimLeft(text[i:], " \t")
			if name, length := delimiterWord(rest); length > 0 {
				docs = append(docs, open{strings.TrimLeft(name, "\\"), tabs, len(tokens)})
				i = n - len(rest) + length
			}
			continue
		}
		matched := ""
		for _, op := range operators {
			if strings.HasPrefix(text[i:], op) {
				matched = op
				break
			}
		}
		if matched != "" {
			switch matched {
			case ">", ">>", ">|", ">&", "<", "<&":
				if inWord && allDigits(string(buf)) { // the fd number of `2>file`
					buf = buf[:0]
					inWord = false
				}
			}
			flush()
			tokens = append(tokens, token{op: true, w: word{s: matched}})
			i += len(matched)
			continue
		}
		buf = append(buf, c)
		inWord = true
		i++
	}
	flush()
	return
}

// durationWord is `[\d.]+[smhd]?` in full.
func durationWord(s string) bool {
	if s != "" && strings.IndexByte("smhd", s[len(s)-1]) >= 0 {
		s = s[:len(s)-1]
	}
	return s != "" && strings.Trim(s, "0123456789.") == ""
}

func unwrap(argv []word, env map[string]word) []word {
	for len(argv) > 0 {
		name := lastPart(argv[0].s)
		takesValue, known := wrappers[name]
		if !known {
			return argv
		}
		i := 1
		for i < len(argv) {
			arg := argv[i].s
			if at := assignEnd(arg); name == "env" && at >= 0 {
				env[arg[:at]] = word{s: arg[at+1:]}
			} else if strings.HasPrefix(arg, "-") && arg != "-" {
				if takesValue[arg] {
					i++
				}
			} else if name != "timeout" || !durationWord(arg) {
				break
			}
			i++
		}
		argv = argv[min(i, len(argv)):]
	}
	return argv
}

func pastKeywords(argv []word, env map[string]word) []word {
	for {
		argv = unwrap(argv, env)
		if len(argv) == 0 {
			return argv
		}
		first := argv[0]
		if first.s == "function" || first.s == "coproc" && len(argv) > 2 && argv[2].s == "{" {
			argv = argv[min(2, len(argv)):]
		} else if at := assignEnd(first.s); at >= 0 {
			env[first.s[:at]] = word{first.s[at+1:], first.opaque}
			argv = argv[1:]
		} else if keywords[first.s] {
			argv = argv[1:]
		} else {
			return argv
		}
	}
}

func parse(command word, depth int, past bool) []*simple {
	if depth > 2*maxDepth {
		giveUp("nested too deeply")
	}
	tokens, subs, bodies := lex(command)
	fed := map[int][]string{}
	for _, b := range bodies {
		fed[b.at] = append(fed[b.at], b.body)
	}
	var out []*simple
	current := newSimple()
	pending := ""
	done := func() {
		c := current
		if len(c.argv)+len(c.env)+len(c.writes)+len(c.reads)+len(c.heredocs) > 0 {
			out = append(out, unwrapped(c, past))
		}
		current = newSimple()
	}
	for index, t := range tokens {
		current.heredocs = append(current.heredocs, fed[index]...)
		delete(fed, index)
		if t.op {
			if separators[t.w.s] {
				done()
				pending = ""
			} else {
				pending = t.w.s
			}
			continue
		}
		if pending != "" {
			if outRedirects[pending] {
				current.writes = append(current.writes, t.w)
			} else if pending == "<" {
				current.reads = append(current.reads, t.w)
			}
			pending = ""
			continue
		}
		if at := assignEnd(t.w.s); len(current.argv) == 0 && at >= 0 {
			current.env[t.w.s[:at]] = word{t.w.s[at+1:], t.w.opaque}
			continue
		}
		current.argv = append(current.argv, t.w)
	}
	current.heredocs = append(current.heredocs, fed[len(tokens)]...) // a `<<` at the very end
	done()
	var inner []word
	for _, c := range out {
		if body, ok := shellBody(c); ok {
			inner = append(inner, body)
		}
	}
	for _, s := range subs {
		inner = append(inner, word{s, command.opaque})
	}
	for _, body := range inner {
		out = append(out, parse(body, depth+1, past)...)
	}
	return out
}

func unwrapped(c *simple, past bool) *simple {
	words := c.argv
	if past {
		c.argv = pastKeywords(words, c.env)
	} else {
		c.argv = unwrap(words, c.env)
	}
	c.prefix = words[:len(words)-len(c.argv)]
	return c
}

func shellArgv(c *simple) []word {
	if c.prog() == "busybox" && len(c.argv) > 1 && busyboxShell[c.argv[1].s] {
		return c.argv[1:]
	}
	if shells[c.prog()] {
		return c.argv
	}
	return nil
}

func runsStdin(c *simple) bool {
	if p := c.prog(); p == "source" || p == "." {
		return len(c.argv) < 2 || stdinNames[c.argv[1].s]
	}
	return c.prog() == "eval" || shellArgv(c) != nil
}

func joined(words []word) string {
	parts := make([]string, len(words))
	for i, w := range words {
		parts[i] = w.s
	}
	return strings.Join(parts, " ")
}

func anyOpaque(words []word) bool {
	return slices.ContainsFunc(words, func(w word) bool { return w.opaque })
}

// commandFlag is `-[A-Za-z]*c[A-Za-z]*` in full.
func commandFlag(s string) bool {
	if len(s) < 2 || s[0] != '-' || !strings.Contains(s, "c") {
		return false
	}
	for i := 1; i < len(s); i++ {
		if !isLetter(s[i]) {
			return false
		}
	}
	return true
}

func shellBody(c *simple) (word, bool) {
	if c.prog() == "eval" {
		return word{joined(c.argv[1:]), anyOpaque(c.argv)}, true
	}
	argv := shellArgv(c)
	for i := 1; i < len(argv)-1; i++ {
		if commandFlag(argv[i].s) {
			script := i + 1
			if argv[script].s == "--" && script+1 < len(argv) {
				script++
			}
			return argv[script], true
		}
	}
	return word{}, false
}

func heredocOperator(prefix string) bool {
	for range maxNesting {
		tokens, subs, _ := lex(word{s: prefix + " " + mark})
		if len(tokens) > 0 && !tokens[len(tokens)-1].op && tokens[len(tokens)-1].w.s == mark {
			return true
		}
		if len(subs) == 0 || !strings.HasSuffix(subs[len(subs)-1], " "+mark) {
			return false
		}
		prefix = strings.TrimSuffix(subs[len(subs)-1], " "+mark)
	}
	giveUp("nested too deeply")
	return false
}

type doc struct {
	body   string
	quoted bool
}

// hereWord matches `(?:'[^']*'|"[^"]*"|[^\s<>|;&()'"])*` at the start of s.
func hereWord(s string) string {
	i := 0
	for i < len(s) {
		if s[i] == '\'' || s[i] == '"' {
			end := strings.IndexByte(s[i+1:], s[i])
			if end < 0 {
				break
			}
			i += end + 2
		} else if delimiterClass(s[i]) {
			i++
		} else {
			break
		}
	}
	return s[:i]
}

// plainDelimiter removes the quotes of a delimiter as the shell does, when it is of a form that can be trusted.
func plainDelimiter(s string) (string, bool) {
	if s == "" {
		return "", false
	}
	var out []byte
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c == '\'' || c == '"':
			end := strings.IndexByte(s[i+1:], c)
			if end < 0 {
				return "", false
			}
			part := s[i+1 : i+1+end]
			if c == '"' && strings.ContainsAny(part, "\\$`") {
				return "", false
			}
			out = append(out, part...)
			i += end + 1
		case c == '\\':
			if i+1 >= len(s) {
				return "", false
			}
			i++
			out = append(out, s[i])
		case c == '_' || isLetter(c) || isDigit(c) || strings.IndexByte(".@%+=:,/-", c) >= 0:
			out = append(out, c)
		case c >= 0x80:
			giveUp("heredoc delimiter")
		default:
			return "", false
		}
	}
	return string(out), true
}

func heredocs(command string, deadline time.Time) []doc {
	lines := strings.Split(command, "\n")
	var out []doc
	offset := 0
	for i := 0; i < len(lines); {
		line, start := lines[i], offset
		offset += len(line) + 1
		i++
		for from := 0; ; {
			at := indexFrom(line, "<<", from)
			if at < 0 {
				break
			}
			if at > 0 && line[at-1] == '<' || at+2 < len(line) && line[at+2] == '<' {
				from = at + 1
				continue
			}
			rest := line[at+2:]
			dash := strings.HasPrefix(rest, "-")
			if dash {
				rest = rest[1:]
			}
			rest = strings.TrimLeft(rest, " \t")
			name := hereWord(rest)
			from = len(line) - len(rest) + len(name)
			if time.Now().After(deadline) {
				giveUp("out of time")
			}
			if !heredocOperator(command[:start+at]) {
				continue
			}
			delimiter, trusted := plainDelimiter(name)
			if parsed, length := delimiterWord(name); length == 0 || length != len(name) ||
				strings.TrimLeft(parsed, "\\") != delimiter {
				trusted = false
			}
			var body []string
			for i < len(lines) {
				l := lines[i]
				if dash {
					l = strings.TrimLeft(l, "\t")
				}
				if trusted && l == delimiter {
					break
				}
				body = append(body, lines[i])
				offset += len(lines[i]) + 1
				i++
			}
			if i < len(lines) {
				offset += len(lines[i]) + 1
			}
			i++
			out = append(out, doc{strings.Join(body, "\n"), trusted && name != delimiter})
		}
	}
	return out
}

func substitutions(body string, deadline time.Time) []string {
	var found []string
	var ticks []int
	for i := 0; i < len(body); i++ {
		if strings.HasPrefix(body[i:], "$(") {
			if time.Now().After(deadline) {
				giveUp("out of time")
			}
			found = append(found, body[i+2:matchingParen(body, i+2)])
		}
		if body[i] == '`' {
			ticks = append(ticks, i)
		}
	}
	for i := 1; i < len(ticks); i++ {
		found = append(found, body[ticks[i-1]+1:ticks[i]])
	}
	return found
}

func optionEnds(args []word, values map[string]bool) []int {
	todo, seen, found, unknown := []int{0}, map[int]bool{}, map[int]bool{}, 0
	for len(todo) > 0 {
		i := todo[len(todo)-1]
		todo = todo[:len(todo)-1]
		if seen[i] || i >= len(args) {
			continue
		}
		seen[i] = true
		arg := args[i].s
		switch {
		case arg == "--":
			found[i+1] = true
		case !strings.HasPrefix(arg, "-") || arg == "-":
			found[i] = true
		case values[arg]:
			todo = append(todo, i+2)
		case runnerFlags[arg] || strings.HasPrefix(arg, "--") && strings.Contains(arg, "="):
			todo = append(todo, i+1)
		default:
			unknown++
			if unknown > runnerUnknown {
				giveUp("runner options")
			}
			todo = append(todo, i+1, i+2)
		}
	}
	var out []int
	for i := range found {
		if i < len(args) {
			out = append(out, i)
		}
	}
	sort.Ints(out)
	return out
}

func runnerReads(c *simple) [][]word {
	var reads [][]word
	argv := c.argv
	sh := func(script word) []word { return []word{{s: "sh"}, {s: "-c"}, script} }
	for _, r := range runners {
		if c.prog() != r.prog {
			continue
		}
		starts := []int{1}
		if r.sub != "" {
			starts = nil
			for j := 1; j < len(argv); j++ {
				if argv[j].s == r.sub {
					starts = append(starts, j+1)
				}
			}
		}
		for _, j := range starts {
			args := argv[min(j, len(argv)):]
			for _, i := range optionEnds(args, r.values) {
				reads = append(reads, args[i:])
			}
			for k, a := range args {
				if runnerShell[a.s] {
					reads = append(reads, sh(word{joined(args[k+1:]), anyOpaque(args)}))
				}
			}
			for _, a := range args {
				if strings.HasPrefix(a.s, "--call=") {
					reads = append(reads, sh(word{a.s[len("--call="):], a.opaque}))
				}
			}
		}
	}
	return reads
}

func readKey(argv []word, c *simple) string {
	var b strings.Builder
	put := func(words []word, flags bool) {
		b.WriteByte(1)
		for _, w := range words {
			b.WriteByte(2)
			if flags && w.opaque {
				b.WriteByte(3)
			}
			b.WriteString(w.s)
		}
	}
	put(argv, true)
	put(c.writes, false)
	put(c.reads, false)
	names := make([]string, 0, len(c.env))
	for k, v := range c.env {
		names = append(names, k+"="+v.s)
	}
	sort.Strings(names)
	b.WriteByte(1)
	b.WriteString(strings.Join(names, "\x02"))
	return b.String()
}

func withRunners(simples []*simple, deadline time.Time, seen map[string]int, depth int) []*simple {
	var out []*simple
	for _, c := range simples {
		out = append(out, c)
		for _, argv := range runnerReads(c) {
			if time.Now().After(deadline) {
				giveUp("out of time")
			}
			key := readKey(argv, c)
			if before, ok := seen[key]; ok && before <= depth {
				continue
			}
			if depth >= maxDepth {
				giveUp("nested runners")
			}
			seen[key] = depth
			env := map[string]word{}
			for k, v := range c.env {
				env[k] = v
			}
			read := unwrapped(&simple{argv: argv, env: env, writes: c.writes, reads: c.reads}, true)
			inner := []*simple{read}
			if body, ok := shellBody(read); ok {
				inner = append(inner, parse(body, 1, true)...)
			}
			out = append(out, withRunners(inner, deadline, seen, depth+1)...)
		}
	}
	return out
}

func waitsForScript(c *simple) bool {
	argv := shellArgv(c)
	if argv == nil {
		argv = c.argv
	}
	words := argv[min(1, len(argv)):]
	_, hasBody := shellBody(c)
	unknown := func(w word) bool { return w.opaque || strings.ContainsAny(w.s, "$`*?[{") }
	if slices.ContainsFunc(words, unknown) || slices.ContainsFunc(c.reads, unknown) {
		return !hasBody || slices.ContainsFunc(words, func(w word) bool { return w.opaque || strings.ContainsAny(w.s, "$`") })
	}
	if slices.ContainsFunc(c.prefix, func(w word) bool { return lastPart(w.s) == "xargs" }) {
		return true
	}
	file, dash := false, false
	for _, w := range words {
		if !strings.HasPrefix(w.s, "-") && !strings.HasPrefix(w.s, "+") && !strings.HasPrefix(w.s, "/dev/") && !strings.HasPrefix(w.s, "/proc/") {
			file = true
		}
		dash = dash || w.s == "-s" || w.s == "-"
	}
	return !(hasBody || file && !dash || len(c.reads) > 0 || len(c.heredocs) > 0)
}

func usedAgain(target word, writer *simple, simples []*simple, deadline time.Time) bool {
	if target.opaque || strings.ContainsAny(target.s, "$`*?[{") || strings.HasPrefix(target.s, "/dev/") || strings.HasPrefix(target.s, "/proc/") {
		return target.s != "/dev/null"
	}
	path := normPath(target.s)
	name := lastPart(path)
	for _, other := range simples {
		if time.Now().After(deadline) {
			giveUp("out of time")
		}
		if other == writer {
			continue
		}
		has := func(w word) bool { return strings.Contains(w.s, name) }
		if slices.ContainsFunc(other.argv, has) || slices.ContainsFunc(other.reads, has) ||
			slices.ContainsFunc(other.heredocs, func(s string) bool { return strings.Contains(s, name) }) {
			return true
		}
		for _, v := range other.env {
			if has(v) {
				return true
			}
		}
		if slices.ContainsFunc(other.prefix, func(w word) bool { return lastPart(w.s) == "xargs" }) {
			return true
		}
		switch other.prog() {
		case "cd", "pushd", "mkdir", "echo", "printf":
			continue
		}
		for _, words := range [][]word{other.argv, other.reads} {
			for _, w := range words {
				if w.opaque || strings.ContainsAny(w.s, "$`{") || w.s == "." || w.s == "./" || w.s == ".." || w.s == "/" {
					return true
				}
				dir := w.s
				if dir == "" {
					dir = "-"
				}
				if strings.HasPrefix(path, normPath(dir)+"/") {
					return true
				}
				for _, part := range strings.FieldsFunc(w.s, func(r rune) bool { return strings.ContainsRune(" \t\n\r\f\v/=:,'\"", r) }) {
					if strings.ContainsAny(part, "*?[") && globMatch(part, name) {
						return true
					}
				}
			}
		}
	}
	return false
}

func scriptsFed(docs []doc, simples []*simple, deadline time.Time) []string {
	var bodies []string
	for _, d := range docs {
		bodies = append(bodies, d.body)
	}
	any, waits := false, false
	for _, c := range simples {
		if runsStdin(c) {
			any = true
			waits = waits || waitsForScript(c)
		}
	}
	if !any {
		return nil
	}
	if waits {
		return bodies
	}
	given := map[string][]*simple{}
	for _, c := range simples {
		for _, body := range c.heredocs {
			given[body] = append(given[body], c)
		}
	}
	namesShell := func(w word) bool { return shells[lastPart(w.s)] }
	text := func(c *simple) bool {
		if c.prog() == "" || runsStdin(c) || slices.ContainsFunc(c.argv, namesShell) || slices.ContainsFunc(c.prefix, namesShell) {
			return false
		}
		for _, w := range c.writes {
			if usedAgain(w, c, simples, deadline) {
				return false
			}
		}
		for _, w := range c.argv[1:] {
			if !strings.HasPrefix(w.s, "-") && usedAgain(w, c, simples, deadline) {
				return false
			}
		}
		return true
	}
	var out []string
	for _, body := range bodies {
		to, known := given[body]
		if !known || slices.ContainsFunc(to, func(c *simple) bool { return !text(c) }) {
			out = append(out, body)
		}
	}
	return out
}

// commands is what a shell runs for command; see `commands` in shellcmd.py.
func commands(command string, deadline time.Time, depth int) ([]*simple, []doc, []string) {
	if time.Now().After(deadline) {
		giveUp("out of time")
	}
	simples := withRunners(parse(word{s: command}, 0, true), deadline, map[string]int{}, 0)
	docs := heredocs(command, deadline)
	var scripts []string
	for _, d := range docs {
		if !d.quoted {
			scripts = append(scripts, substitutions(d.body, deadline)...)
		}
	}
	scripts = append(scripts, scriptsFed(docs, simples, deadline)...)
	if len(scripts) > 0 && depth >= maxDepth {
		giveUp("nested scripts")
	}
	for _, script := range slices.Clone(scripts) {
		s, d, more := commands(script, deadline, depth+1)
		simples, docs, scripts = append(simples, s...), append(docs, d...), append(scripts, more...)
	}
	return simples, docs, scripts
}

// ---------------------------------------------------------------- git

var gitGlobalValue = set("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix",
	"--config-env", "--list-cmds", "--attr-source")

type gitCall struct {
	sub       string
	args      []word
	config    []string
	directory string
	moved     bool // whether a -C was given
}

func gitOf(c *simple) *gitCall {
	if c.prog() != "git" {
		return nil
	}
	g := &gitCall{}
	for i := 1; i < len(c.argv); {
		arg := c.argv[i].s
		switch {
		case gitGlobalValue[arg] && i+1 < len(c.argv):
			value := c.argv[i+1].s
			if arg == "-c" {
				g.config = append(g.config, value)
			} else if arg == "-C" && value != "" {
				if g.directory != "" {
					value = joinPath(g.directory, value)
				}
				g.directory, g.moved = value, true
			}
			i += 2
		case strings.HasPrefix(arg, "-c") && strings.Contains(arg, "=") && !strings.HasPrefix(arg, "--"):
			g.config = append(g.config, arg[2:])
			i++
		case strings.HasPrefix(arg, "-"):
			i++
		default:
			g.sub, g.args = arg, c.argv[i+1:]
			return g
		}
	}
	return nil
}
