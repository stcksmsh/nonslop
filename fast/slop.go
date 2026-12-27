package main

// The allow paths of slopstop's edit and shell hooks (plugin/tools/slopstop/slop.py hook pre, hook
// post). Like the guard's, they answer only what slop.py would let pass without a word.

import (
	"encoding/json"
	"fmt"
	"os"
	"path"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

// PROTECTED_DEFAULT in slop.py; tests/test_guard_fast.py compares the two lists.
var protectedDefault = []string{
	".slop.toml", ".nonslop.toml", ".slop/**", ".claude/settings.json", ".claude/settings.local.json",
	".claude/hooks/**",
	"clippy.toml", ".clippy.toml", "ruff.toml", ".ruff.toml", "pyrightconfig.json",
	"biome.json", "biome.jsonc", ".eslintrc*", "eslint.config.*",
	"detekt.yml", "detekt.yaml", "config/detekt/**", "selene.toml", ".jscpd.json",
	".gitleaks.toml", "sgconfig.yml", ".golangci.yml", ".golangci.yaml", ".clang-tidy",
	".pre-commit-config.yaml", "lefthook.yml", ".github/workflows/**", ".git/hooks/**",
	"pytest.ini", "tox.ini", "conftest.py", "setup.cfg", "mypy.ini", ".mypy.ini", ".flake8", ".coveragerc",
	"jest.config.*", "vitest.config.*", "vitest.workspace.*", ".mocharc*", "karma.conf.*",
	"rustfmt.toml", ".rustfmt.toml", "deny.toml", ".cargo/config.toml", ".cargo/config",
	".husky/**", "lefthook-local.yml", ".lefthook.yml",
	".git/slopstop/**", "*/slopstop/stop.json", "*/slopstop/released.json", "*/slopstop/hits.jsonl",
}

var excludeDefault = []string{"target/**", "build/**", "dist/**", "node_modules/**", ".git/**",
	"**/generated/**", "**/*.min.js", "vendor/**", ".venv/**", "venv/**"}

type slop struct {
	root      string
	repo      *repo // nil outside a repository
	home      string
	protected []string
	exclude   []string
	lax       bool // allow_suppressions
}

// slopAt is hook_root, opted_in and load_config; nil when slopstop does not act here.
func slopAt(in *hookInput) *slop {
	if os.Getenv("SLOP_ALL") == "1" {
		giveUp("SLOP_ALL")
	}
	s := &slop{root: in.cwd(), home: os.Getenv("HOME")}
	if s.repo = repoAt(s.root); s.repo != nil {
		s.root = s.repo.top
	} else {
		entries, err := os.ReadDir(s.root)
		if err != nil {
			giveUp("cannot list the folder")
		}
		for _, e := range entries {
			if exists(joinPath(s.root, e.Name()+"/"+configName)) {
				giveUp("a project below the folder")
			}
		}
	}
	if !exists(joinPath(s.root, configName)) {
		if _, err := os.Lstat(joinPath(s.root, ".slop.toml")); err == nil {
			giveUp(".slop.toml")
		}
		return nil
	}
	if !strings.HasPrefix(s.home, "/") || !plainPath(s.home) {
		giveUp("no home folder")
	}
	config := loadConfig(s.root)
	own := section(config, "slop")
	s.protected = slices.Concat(protectedDefault, listKey(own, "protected"), gateScripts(section(config, "commands"), s.root))
	s.exclude = slices.Concat(excludeDefault, listKey(own, "exclude"))
	s.lax = boolKey(own, "allow_suppressions", false)
	return s
}

var taskFiles = map[string][]string{"make": {"Makefile", "makefile", "GNUmakefile"},
	"just": {"justfile", "Justfile", ".justfile"}, "task": {"Taskfile.yml", "Taskfile.yaml"}}

func gateScripts(commands table, root string) (out []string) {
	for name := range commands {
		words := strings.Fields(stringKey(commands, name, ""))
		if len(words) == 0 {
			continue
		}
		for _, w := range words {
			switch path.Ext(w) {
			case ".sh", ".bash", ".zsh", ".ps1", ".cmd", ".bat":
				if isFile(joinPath(root, w)) {
					out = append(out, strings.TrimPrefix(w, "./"))
				}
			}
		}
		for _, n := range taskFiles[lastPart(words[0])] {
			if isFile(joinPath(root, n)) {
				out = append(out, n)
			}
		}
	}
	return out
}

// rel is p below the project, with symlinks followed, or p itself when it is elsewhere.
func (s *slop) rel(p string) string {
	p = strings.TrimPrefix(p, "file://")
	if !plainPath(p) {
		giveUp("unusual path")
	}
	root := realPath(s.root)
	at := realPath(p)
	if at == root {
		return "."
	}
	if within(at, root) {
		return strings.TrimPrefix(strings.TrimPrefix(at, root), "/")
	}
	return p
}

func (s *slop) isProtected(p string) bool {
	return slices.ContainsFunc(s.protected, func(g string) bool { return globMatch(g, p) || globMatch(g, lastPart(p)) })
}

// namesGate says whether tok is a protected path, or a folder that holds one, from any of the bases.
func (s *slop) namesGate(tok string, bases []string) bool {
	if strings.HasPrefix(tok, "~") {
		if tok != "~" && !strings.HasPrefix(tok, "~/") {
			giveUp("another user's home")
		}
		tok = strings.TrimRight(s.home, "/") + tok[1:]
	}
	for _, base := range bases {
		p := s.rel(normPath(joinPath(base, tok)))
		if strings.ContainsAny(p, "/.") && (s.isProtected(p) || s.isProtected(p+"/_") ||
			slices.ContainsFunc(s.protected, func(g string) bool { return strings.HasPrefix(g, p+"/") })) {
			return true
		}
	}
	return false
}

var (
	mutateAll  = set("tee", "mv", "rm", "truncate", "touch", "chmod", "chown", "unlink", "shred", "patch", "rmdir")
	mutateLast = set("cp", "ln", "install", "rsync", "scp")
	inlineCode = set("python", "python3", "node", "perl", "ruby", "php", "deno", "bun")
	awks       = set("awk", "gawk", "mawk", "nawk")

	inPlace     = regexp.MustCompile(`^-[A-Za-z]*i`)
	intoFolder  = regexp.MustCompile(`^(?:-[A-Za-z]*t|--target-directory)`)
	codeWord    = regexp.MustCompile(`[\pL\pN_./@-]+`)
	writingCode = regexp.MustCompile(`open\([^)]*,\s*['"][wax+]|\bwrite|unlink|\bremove|\brename|\breplace\(|shutil|truncate|rmSync|['"]\+?>`)
	osCall      = regexp.MustCompile(`\bos\.([\pL\pN_]*)`)
	readingCall = set("path", "environ", "getcwd", "getenv", "listdir", "scandir", "stat", "walk")
)

// codeWrites is CODE_WRITES in slop.py.
func codeWrites(code string) bool {
	return writingCode.MatchString(code) || slices.ContainsFunc(osCall.FindAllStringSubmatch(code, -1),
		func(m []string) bool { return !readingCall[m[1]] })
}

// writeTargets is write_targets: the paths a command writes, moves or deletes as far as it shows.
func writeTargets(c *simple) []string {
	out := texts(c.writes)
	if len(c.argv) == 0 {
		return out
	}
	prog, argv := c.prog(), texts(c.argv[1:])
	var args []string
	for _, a := range argv {
		if !strings.HasPrefix(a, "-") {
			args = append(args, a)
		}
	}
	if prog == "cp" || prog == "mv" || prog == "ln" || prog == "install" {
		if slices.ContainsFunc(argv, intoFolder.MatchString) {
			giveUp("target directory")
		}
	}
	edits := func(a string) bool {
		return inPlace.MatchString(a) || prog == "sed" && strings.HasPrefix(a, "--in-place")
	}
	switch {
	case mutateAll[prog], (prog == "sed" || prog == "perl") && slices.ContainsFunc(argv, edits):
		out = append(out, args...)
	case mutateLast[prog]:
		out = append(out, args[max(0, len(args)-1):]...)
	case prog == "dd":
		for _, a := range argv {
			if to, ok := strings.CutPrefix(a, "of="); ok {
				out = append(out, to)
			}
		}
	}
	if inlineCode[prog] {
		for i := 0; i+1 < len(argv); i++ {
			if a := argv[i]; (a == "-c" || a == "-e" || a == "--eval" || a == "-p") && codeWrites(argv[i+1]) {
				out = append(out, codeWord.FindAllString(argv[i+1], -1)...)
			}
		}
	}
	if g := gitOf(c); g != nil && (g.sub == "checkout" || g.sub == "restore" || g.sub == "rm" || g.sub == "mv") {
		for _, a := range texts(g.args) {
			if !strings.HasPrefix(a, "-") {
				if g.directory != "" {
					a = joinPath(g.directory, a)
				}
				out = append(out, a)
			}
		}
	}
	return out
}

var (
	hookSkips = set("HUSKY", "HUSKY_SKIP_HOOKS", "LEFTHOOK", "LEFTHOOK_EXCLUDE", "SKIP", "PRE_COMMIT_ALLOW_NO_CONFIG",
		"GIT_CONFIG_COUNT", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_PARAMETERS")
	hooked   = set("commit", "push", "merge", "rebase", "am", "cherry-pick", "revert", "pull")
	pathWord = regexp.MustCompile(`[\pL\pN_./@~+-]+`)
)

// checkBypass gives up on whatever may switch a git hook off.
func checkBypass(c *simple) {
	for name := range c.env {
		if hookSkips[name] {
			giveUp("a variable that skips hooks")
		}
	}
	for _, w := range c.argv {
		name, _, _ := strings.Cut(w.s, "=")
		if hookSkips[name] || strings.Contains(strings.ToLower(w.s), "hook") && (c.prog() == "git" || c.prog() == "chmod") {
			giveUp("may switch a hook off")
		}
	}
	g := gitOf(c)
	if g == nil {
		return
	}
	if len(g.config) > 0 || g.sub == "apply" || g.sub == "am" {
		giveUp("git " + g.sub)
	}
	for _, a := range texts(g.args) {
		if hooked[g.sub] && (strings.HasPrefix(a, "--no-v") || g.sub == "commit" && strings.HasPrefix(a, "-") &&
			!strings.HasPrefix(a, "--") && strings.Contains(a, "n")) {
			giveUp("may skip the git hooks")
		}
	}
}

func opaqueProgram(c *simple, xargs bool) bool {
	prog := c.prog()
	return awks[prog] || prog == "find" || shells[prog] || inlineCode[prog] || interpreter.MatchString(prog) ||
		xargs && (mutateAll[prog] || mutateLast[prog] || prog == "sed" || prog == "perl" || prog == "dd")
}

func (s *slop) bash(command, cwd string) {
	if !plainText(command) || len(command) > maxCommand {
		giveUp("not plain text")
	}
	deadline := time.Now().Add(time.Second)
	simples, docs, scripts := commands(command, deadline, 0)
	outside := command
	if len(scripts) == 0 {
		for _, d := range docs {
			outside = strings.Replace(outside, d.body, "\n", 1)
		}
	}
	checkRoundabout(outside, simples)
	plain := parse(word{s: command}, 0, false)
	bases := []string{cwd}
	for _, reading := range [][]*simple{plain, simples} {
		last := cwd
		for _, c := range reading {
			if prog := c.prog(); (prog == "cd" || prog == "pushd") && len(c.argv) > 1 && !strings.HasPrefix(c.argv[1].s, "-") {
				to := c.argv[1].s
				if strings.HasPrefix(to, "~") && to != "~" && !strings.HasPrefix(to, "~/") {
					giveUp("another user's home")
				}
				if strings.HasPrefix(to, "~") {
					to = strings.TrimRight(s.home, "/") + to[1:]
				}
				last = normPath(joinPath(last, to))
				if !slices.Contains(bases, last) {
					bases = append(bases, last)
				}
			}
		}
	}
	assigns := map[string]bool{}
	for _, c := range append(slices.Clone(plain), simples...) {
		for name := range c.env {
			assigns[name] = true
		}
	}
	xargs, opaque := strings.Contains(command, "xargs"), false
	for _, c := range simples {
		checkBypass(c)
		if c.prog() == "patch" {
			giveUp("patch") // slop.py reads the patch for the files it names
		}
		opaque = opaque || opaqueProgram(c, xargs)
		if g := gitOf(c); g != nil && (g.sub == "rm" || anyOpaque(c.argv)) || (mutateAll[c.prog()] || mutateLast[c.prog()]) && anyOpaque(c.argv) || anyOpaque(c.writes) {
			giveUp("changes what a listing or substitution names")
		}
		for _, t := range writeTargets(c) {
			if strings.Contains(t, "$") {
				opaque = true
				for _, m := range variable.FindAllStringSubmatch(t, -1) {
					if assigns[m[1]] {
						giveUp("writes to a variable")
					}
				}
			}
			if s.namesGate(t, bases) {
				giveUp("writes a gate file")
			}
		}
	}
	if opaque {
		seen := map[string]bool{}
		for _, w := range pathWord.FindAllString(command, -1) {
			if seen[w] {
				continue
			}
			seen[w] = true
			if s.namesGate(w, bases) || (strings.HasPrefix(w, "a/") || strings.HasPrefix(w, "b/")) && len(w) > 2 && s.namesGate(w[2:], bases) {
				giveUp("names a gate file")
			}
		}
	}
	if time.Now().After(deadline) {
		giveUp("too slow")
	}
}

// LANG_BY_EXT in slop.py, only its keys.
var codeEnds = set(".rs", ".py", ".pyi", ".kt", ".kts", ".java", ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx",
	".ts", ".mts", ".cts", ".tsx", ".js", ".mjs", ".cjs", ".jsx", ".astro", ".svelte", ".vue", ".go", ".lua", ".sh", ".bash",
	".zsh", ".glsl", ".vert", ".frag", ".comp", ".wgsl", ".css", ".scss", ".rb", ".php", ".swift", ".cs", ".dart")

var (
	manifests = set("Cargo.toml", "pyproject.toml", "package.json", "build.gradle.kts", "build.gradle", "tsconfig.json")
	testPath  = regexp.MustCompile(`(?:^|/)(?:tests?|__tests__|spec|androidTest|testFixtures)/`)
	testName  = regexp.MustCompile(`^(?:test_.*\.py|.*_test\.(?:py|go|rs)|.*\.(?:test|spec)\.[jt]sx?|.*Test\.(?:kt|java))$`)
	// every marker SUPPRESS in slop.py knows holds one of these, in small letters
	quiets = regexp.MustCompile(`ignore|disable|skip|xfail|noqa|nolint|nosec|nosonar|suppress|slop-|expect|allow\(|only\(|todo\(|` +
		`\b[xf](?:it|describe|context|specify)\b|fixme\(|fails\(|assume|pragma|cfg\(`)
)

// language says whether slop.py reads p as code; a file without an ending goes by its first line.
func language(p string) bool {
	name := lastPart(p)
	dot := strings.LastIndexByte(name, '.')
	if dot <= 0 || dot == len(name)-1 {
		return true
	}
	return codeEnds[strings.ToLower(name[dot:])]
}

// edit gives up unless slop.py lets the edit pass.
func (s *slop) edit(in *hookInput) {
	p := in.arg("file_path")
	if p == "" {
		p = in.arg("notebook_path")
	}
	if p == "" {
		return
	}
	if !strings.HasPrefix(p, "/") {
		giveUp("relative path")
	}
	var added []string
	if _, found := in.args["content"]; found {
		added = []string{in.arg("content")}
	} else {
		one := func(e map[string]any) {
			in.text(e, "old_string")
			added = append(added, in.text(e, "new_string"), in.text(e, "new_source"))
		}
		switch edits := in.args["edits"].(type) {
		case nil:
			one(in.args)
		case []any:
			if len(edits) == 0 {
				giveUp("no edits")
			}
			for _, e := range edits {
				m, ok := e.(map[string]any)
				if !ok {
					giveUp("an edit is not an object")
				}
				one(m)
			}
		default:
			giveUp("edits is not a list")
		}
	}
	name := s.rel(p)
	if info, err := os.Lstat(p); err == nil && !info.Mode().IsRegular() || strings.HasSuffix(p, "/") {
		giveUp("not a plain file")
	}
	if s.isProtected(name) || manifests[lastPart(name)] {
		giveUp("a gate file")
	}
	code := language(name)
	if code && (testPath.MatchString(name) || testName.MatchString(lastPart(name))) {
		giveUp("a test")
	}
	if !code || s.lax {
		return
	}
	for _, text := range added {
		if quiets.MatchString(fold(text)) {
			giveUp("may silence a check")
		}
	}
}

func slopPre(in *hookInput, began time.Time) {
	s := slopAt(in)
	if s == nil {
		return
	}
	if in.get("tool_name") == "Bash" {
		s.bash(in.arg("command"), in.cwd())
	} else {
		s.edit(in)
	}
	s.log(in, "pre", began)
}

// slopPost answers for a file no check looks at; the rest needs slop.py and its tools.
func slopPost(in *hookInput, began time.Time) {
	s := slopAt(in)
	if s == nil {
		return
	}
	p := in.arg("file_path")
	if p == "" {
		p = in.arg("notebook_path")
	}
	if p != "" && s.repo != nil {
		if !strings.HasPrefix(p, "/") {
			giveUp("relative path")
		}
		name := s.rel(p)
		if !slices.ContainsFunc(s.exclude, func(g string) bool { return globMatch(g, name) }) && isFile(joinPath(s.root, name)) {
			giveUp("a file to check")
		}
	}
	s.log(in, "post", began)
}

// log adds the line that `stats` counts hook calls by. It comes last: once it is written the call is
// answered, so a failed write is dropped, as slop.py does.
func (s *slop) log(in *hookInput, event string, began time.Time) {
	if s.repo == nil {
		return
	}
	if v, found := in.all["session_id"]; found && v == nil {
		giveUp("no session id")
	}
	session, branch := in.get("session_id"), s.repo.branch()
	for _, v := range []string{session, branch} {
		if strings.ContainsFunc(v, func(r rune) bool { return r < 0x20 || r > 0x7e || strings.ContainsRune(`"\<>&`, r) }) {
			giveUp("unusual session or branch name")
		}
	}
	ts := strconv.FormatFloat(float64(time.Now().UnixMilli())/1000, 'f', -1, 64)
	if !strings.Contains(ts, ".") {
		ts += ".0"
	}
	quoted := func(v string) string { b, _ := json.Marshal(v); return string(b) }
	line := fmt.Sprintf(`{"ts": %s, "session": %s, "event": %s, "branch": %s, "rule": null, "decision": "pass", "ms": %d}`+"\n",
		ts, quoted(session), quoted(event), quoted(branch), time.Since(began).Milliseconds())
	dir := joinPath(s.repo.common, "slopstop")
	if os.MkdirAll(dir, 0o777) != nil {
		return
	}
	f, err := os.OpenFile(dir+"/hits.jsonl", os.O_WRONLY|os.O_APPEND|os.O_CREATE, 0o644)
	if err != nil {
		return
	}
	defer f.Close()
	f.WriteString(line)
}
