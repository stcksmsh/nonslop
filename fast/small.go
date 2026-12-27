package main

// The common paths of the small hooks: log_event.py worktree-owner, session_start.py --late and
// context_budget.py. They leave the same files behind as the Python programs do. When there is something
// to say they give up, with nothing written that Python would not write itself (tests/guard_small.py).

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

func worktreeOwner(in *hookInput) {
	if in.get("agent_id") != "" && strings.Contains(in.arg("command"), "worktree") {
		giveUp("a subagent's worktree")
	}
}

// checkTypes gives up where check_types in nonslop_config.py raises.
func checkTypes(config table) {
	for _, name := range []string{"commands", "merge"} {
		section(config, name)
	}
	stringKey(section(config, "env"), "scratch", "")
	stringKey(section(config, "env"), "audio_sink", "")
	stringKey(section(config, "state"), "file", "")
	done, rules := section(config, "done"), section(config, "rules")
	stringKey(done, "branch_prefix", "")
	listKey(done, "require")
	intKey(done, "min_free_gb")
	intKey(done, "stop_retries")
	boolKey(done, "auto_clean", false)
	boolKey(done, "plain", false)
	listKey(rules, "notes")
}

var notInName = regexp.MustCompile(`[^A-Za-z0-9_-]`)

// sessionFile is session_file: it makes the scratch folder too, as that does.
func sessionFile(config table, root, session, suffix string) string {
	dir := joinPath(root, scratchDir(config)+"/nonslop")
	if os.MkdirAll(dir, 0o777) != nil {
		giveUp("cannot make the scratch folder")
	}
	return dir + "/sessions/" + notInName.ReplaceAllString(session, "_") + suffix
}

func remote() bool { return os.Getenv("CLAUDE_CODE_REMOTE") == "true" }

func lateStart(in *hookInput) {
	session := in.get("session_id")
	if session == "" || in.get("agent_id") != "" {
		return
	}
	if in.get("hook_event_name") != "PostToolUse" || in.get("tool_name") == "Skill" {
		giveUp("may start the coordinator")
	}
	root := findConfig(in.cwd())
	if root == "" {
		return
	}
	config := loadConfig(root)
	checkTypes(config)
	if isFile(joinPath(root, ".git")) {
		return
	}
	suffix := ".txt"
	if remote() {
		suffix = ".late"
	}
	if !exists(sessionFile(config, root, session, suffix)) {
		giveUp("the session has not had its start context")
	}
}

const (
	defaultBudget = 200_000
	tailBytes     = 4 << 20
	localBase     = 30_000
	cloudBase     = 150_000
	headroom      = 20_000
)

// envNumber is a variable that holds a plain whole number; 0 and false when it does not.
func envNumber(name string) (int64, bool) {
	text := strings.TrimSpace(os.Getenv(name))
	n, err := strconv.ParseInt(text, 10, 64)
	if err != nil && strings.ContainsAny(text, "0123456789") || n > 1<<40 || n < -1<<40 {
		giveUp("odd number in " + name)
	}
	return n, err == nil
}

// windowSize is `context_window.context_window_size` when it is a positive whole number, else 0.
func windowSize(in *hookInput) int64 {
	window, _ := in.all["context_window"].(map[string]any)
	if number, ok := window["context_window_size"].(json.Number); ok {
		if n, err := number.Int64(); err == nil && n < 1<<40 {
			return max(n, 0)
		} else if !strings.ContainsAny(number.String(), ".eE") {
			giveUp("odd window size")
		}
	}
	return 0
}

// storedNumber reads a count one of the hooks left in scratch; false when there is none.
func storedNumber(p string) (int64, bool) {
	data, err := os.ReadFile(p)
	if err != nil {
		return 0, false
	}
	n, err := strconv.ParseInt(string(data), 10, 64)
	if err != nil || n < 0 || n > 1<<50 {
		giveUp("odd number in scratch")
	}
	return n, true
}

func store(p string, n int64) {
	if os.MkdirAll(parent(p), 0o777) == nil {
		os.WriteFile(p, []byte(strconv.FormatInt(n, 10)), 0o666)
	}
}

func contextBudget(in *hookInput) {
	if in.get("agent_id") != "" {
		return
	}
	event := in.get("hook_event_name")
	if event != "PostToolBatch" && event != "PostToolUse" {
		giveUp("a prompt")
	}
	root := findConfig(in.cwd())
	if root == "" {
		return
	}
	config, session := loadConfig(root), in.get("session_id")
	if session == "" {
		giveUp("no session id")
	}
	own := section(config, "context")
	window, stored := windowSize(in), sessionFile(config, root, session, ".window")
	if window > 0 {
		store(stored, window)
	} else {
		window, _ = storedNumber(stored)
	}

	limit, given := envNumber("NONSLOP_BUDGET_TOKENS")
	if !given {
		if limit, given = intKey(own, "budget_tokens"); !given {
			limit = defaultBudget
			if window > 0 {
				limit = min(limit, window*3/4)
			}
		}
	}
	if limit <= 0 {
		return
	}
	base := int64(localBase)
	if remote() {
		base = cloudBase
		if n, ok := intKey(own, "cloud_base_tokens"); ok && n > 0 {
			base = n
		}
		host, _ := envNumber("CLAUDE_CODE_AUTO_COMPACT_WINDOW")
		percent := int64(100)
		if _, set := os.LookupEnv("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"); set {
			percent, _ = envNumber("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE")
		}
		if percent > 1000 {
			giveUp("odd compaction share")
		}
		if host > headroom && percent > 0 && (host-headroom)*percent/100 > 0 {
			limit = min(limit, max((host-headroom)*percent/100*9/10, 1))
		}
	}

	sent := sessionFile(config, root, session, ".sent")
	told := exists(sent)
	if transcript := in.get("transcript_path"); transcript != "" {
		if used, known := contextTokens(transcript); known && used >= limit {
			if !told {
				giveUp("over the budget")
			}
			return
		}
	} else {
		count := sessionFile(config, root, session, ".context")
		chars, _ := storedNumber(count)
		chars += addedText(in, event)
		over := base+chars/4 >= limit
		if over && !told {
			giveUp("over the budget") // before the count is written, or the characters would count twice
		}
		store(count, chars)
		if over {
			return
		}
	}
	os.Remove(sent)
}

func addedText(in *hookInput, event string) (n int64) {
	calls := []any{in.all}
	if event == "PostToolBatch" {
		calls, _ = in.all["tool_calls"].([]any)
	}
	for _, c := range calls {
		if call, ok := c.(map[string]any); ok {
			for _, key := range []string{"tool_input", "tool_response"} {
				if v, found := call[key]; found {
					n += dumpedLength(v)
				} else {
					n += 2 // `""`
				}
			}
		}
	}
	return n
}

var (
	plainInt = regexp.MustCompile(`^(?:0|-?[1-9][0-9]*)$`)
	// numbers short enough that Python prints them as they came
	plainFloat = regexp.MustCompile(`^-?(?:[1-9][0-9]{0,7}|0)\.(?:0|[0-9]{0,3}[1-9])$`)
)

// dumpedLength is len(json.dumps(v, ensure_ascii=False)) in characters.
func dumpedLength(v any) (n int64) {
	switch v := v.(type) {
	case nil:
		return 4
	case bool:
		if v {
			return 4
		}
		return 5
	case json.Number:
		s := v.String()
		if !plainInt.MatchString(s) && !plainFloat.MatchString(s) {
			giveUp("a number that Python may print another way")
		}
		return int64(len(s))
	case string:
		n = 2
		for _, r := range v {
			switch {
			case r == utf8.RuneError:
				giveUp("half a character")
			case strings.ContainsRune("\"\\\n\r\t\f\b", r):
				n += 2
			case r < 0x20:
				n += 6
			default:
				n++
			}
		}
		return n
	case []any:
		n = 2 + 2*int64(max(0, len(v)-1))
		for _, item := range v {
			n += dumpedLength(item)
		}
		return n
	case map[string]any:
		n = 2 + 2*int64(max(0, len(v)-1))
		for key, item := range v {
			n += dumpedLength(key) + 2 + dumpedLength(item)
		}
		return n
	}
	giveUp("unknown JSON value")
	return 0
}

// contextTokens is context_tokens: the context at the last main-chain assistant message.
func contextTokens(transcript string) (int64, bool) {
	f, err := os.Open(transcript)
	if err != nil {
		return 0, false
	}
	defer f.Close()
	size, err := f.Seek(0, io.SeekEnd)
	if err != nil {
		return 0, false
	}
	f.Seek(max(0, size-tailBytes), io.SeekStart)
	data, err := io.ReadAll(f)
	if err != nil {
		return 0, false
	}
	for len(data) > 0 {
		cut := bytes.LastIndexAny(data, "\n\r")
		line := data[cut+1:]
		data = data[:max(cut, 0)]
		if !bytes.Contains(line, []byte(`"usage"`)) && !bytes.Contains(line, []byte("compact_boundary")) {
			continue
		}
		var entry map[string]any
		d := json.NewDecoder(bytes.NewReader(line))
		d.UseNumber()
		if err := d.Decode(&entry); err != nil || !utf8.Valid(line) || d.More() {
			if data == nil || cut < 0 { // the first line may be the end of a longer one
				return 0, false
			}
			giveUp("a transcript line that is not JSON")
		}
		if entry["type"] == "system" && entry["subtype"] == "compact_boundary" {
			return 0, false
		}
		if side, found := entry["isSidechain"]; found && side != false && side != nil {
			if side != true {
				giveUp("odd transcript line")
			}
			continue
		}
		message, ok := entry["message"].(map[string]any)
		if entry["type"] != "assistant" || !ok || message["model"] == "<synthetic>" {
			continue
		}
		usage, ok := message["usage"].(map[string]any)
		if !ok {
			continue
		}
		total := int64(0)
		for _, key := range []string{"input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"} {
			switch v := usage[key].(type) {
			case nil:
			case json.Number:
				n, err := v.Int64()
				if err != nil || n > 1<<40 {
					giveUp("odd usage")
				}
				total += n
			default:
				giveUp("odd usage")
			}
		}
		return total, true
	}
	return 0, false
}
