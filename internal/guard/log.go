package guard

import (
	"bytes"
	"encoding/json"
	"os"
	"strings"
	"time"

	"github.com/stcksmsh/nonslop/internal/config"
)

// A logger adds lines to <scratch>/nonslop/<event>.jsonl in the main checkout, so they outlive a worktree.
type logger struct {
	table config.Table
	root  string
	input map[string]any
}

func (l logger) crash(text string) {
	if runes := []rune(text); len(runes) > 300 {
		text = string(runes[:300])
	}
	l.add("guard", map[string]any{"session": l.field("session_id"), "decision": "crash", "error": text})
}

// deny logs the rule and the tool only: a command line can carry tokens or message bodies.
func (l logger) deny(rule string) {
	event := "guard"
	if rule == "merge-guard" {
		event = rule
	}
	l.add(event, map[string]any{"session": l.field("session_id"), "agent": l.field("agent_id"),
		"decision": "deny", "rule": rule, "tool": l.field("tool_name")})
}

func (l logger) field(name string) any {
	if value, ok := l.input[name]; ok {
		return value
	}
	return ""
}

// add drops the line when it cannot be written: that must not change the answer.
func (l logger) add(event string, record map[string]any) {
	env, _ := l.table["env"].(config.Table)
	scratch, ok := env["scratch"].(string)
	if !ok {
		if env["scratch"] != nil {
			return
		}
		scratch = ".claude/tmp"
	}
	if !strings.HasPrefix(scratch, "/") {
		top, err := config.StateRoot(l.root)
		if err != nil {
			return
		}
		scratch = top + "/" + scratch
	}
	record["ts"] = time.Now().Format("2006-01-02T15:04:05-0700")
	record["event"] = event
	var line bytes.Buffer
	encoder := json.NewEncoder(&line)
	encoder.SetEscapeHTML(false)
	if encoder.Encode(record) != nil || os.MkdirAll(scratch+"/nonslop", 0o777) != nil {
		return
	}
	file, err := os.OpenFile(scratch+"/nonslop/"+event+".jsonl", os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0o666)
	if err != nil {
		return
	}
	defer file.Close()
	_, _ = file.Write(line.Bytes()) // in one write, so lines of two hooks do not mix
}
