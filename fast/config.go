package main

import (
	"bytes"
	"encoding/json"
	"io"
	"os"
	"strings"
	"unicode/utf8"
)

const configName = ".nonslop.toml"

// hookInput is the call as the hooks get it on stdin. Whatever Python would read differently, or
// what is missing or of another type than usual, is Python's to answer.
type hookInput struct {
	raw  []byte
	all  map[string]any
	args map[string]any // tool_input
}

func readInput(raw []byte) *hookInput {
	if !utf8.Valid(raw) {
		giveUp("input is not UTF-8")
	}
	in := &hookInput{raw: raw}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	if d.Decode(&in.all) != nil || in.all == nil {
		giveUp("input is not a JSON object")
	}
	if _, err := d.Token(); err != io.EOF {
		giveUp("more than one JSON value")
	}
	switch v := in.all["tool_input"].(type) {
	case nil:
	case map[string]any:
		in.args = v
	default:
		giveUp("tool_input is not an object")
	}
	return in
}

// text is a string of the input, "" when it is absent.
func (in *hookInput) text(from map[string]any, key string) string {
	v, found := from[key]
	if !found || v == nil {
		return ""
	}
	s, ok := v.(string)
	if !ok || strings.ContainsRune(s, utf8.RuneError) {
		giveUp(key + " is not plain text")
	}
	return s
}

func (in *hookInput) get(key string) string { return in.text(in.all, key) }
func (in *hookInput) arg(key string) string { return in.text(in.args, key) }

// cwd is where the call runs. A symlink on the way makes "above" mean two things, so it is not judged here.
func (in *hookInput) cwd() string {
	dir := in.get("cwd")
	if dir == "" {
		var err error
		if dir, err = os.Getwd(); err != nil {
			giveUp("no working directory")
		}
	}
	if !strings.HasPrefix(dir, "/") || dir != normPath(dir) || !plainPath(dir) || realPath(dir) != dir {
		giveUp("unusual working directory")
	}
	if info, err := os.Stat(dir); err != nil || !info.IsDir() {
		giveUp("the working directory is missing")
	}
	return dir
}

func plainPath(p string) bool {
	return plainText(p) && !strings.ContainsAny(p, "\n\t")
}

func isFile(p string) bool {
	info, err := os.Stat(p)
	return err == nil && info.Mode().IsRegular()
}

func isDir(p string) bool {
	info, err := os.Stat(p)
	return err == nil && info.IsDir()
}

// findConfig is find_config: the folder whose .nonslop.toml covers dir, or "".
func findConfig(dir string) string {
	inRepo := false
	for at := dir; ; at = parent(at) {
		if isFile(joinPath(at, configName)) {
			return at
		}
		if exists(joinPath(at, ".git")) {
			inRepo = true
		}
		if inRepo || at == "/" {
			break
		}
	}
	if !inRepo { // the hooks then use the one wired repository directly below, if there is one
		entries, err := os.ReadDir(dir)
		if err != nil {
			giveUp("cannot list the working directory")
		}
		for _, e := range entries {
			if child := joinPath(dir, e.Name()); exists(joinPath(child, ".git")) && exists(joinPath(child, configName)) {
				giveUp("wired repository below the working directory")
			}
		}
	}
	return ""
}

type table = map[string]any

func loadConfig(root string) table {
	data, err := os.ReadFile(joinPath(root, configName))
	if err != nil {
		giveUp("cannot read the config")
	}
	config := parseTOML(string(data))
	if _, found := config["profile"]; found {
		giveUp("config profile")
	}
	return config
}

// section is a table of the config, empty when absent.
func section(config table, name string) table {
	switch v := config[name].(type) {
	case nil:
		return table{}
	case table:
		return v
	}
	giveUp("[" + name + "] is not a table")
	return nil
}

func stringKey(t table, key, or string) string {
	switch v := t[key].(type) {
	case nil:
		return or
	case string:
		return v
	}
	giveUp(key + " is not a string")
	return ""
}

func boolKey(t table, key string, or bool) bool {
	switch v := t[key].(type) {
	case nil:
		return or
	case bool:
		return v
	}
	giveUp(key + " is not true or false")
	return false
}

func intKey(t table, key string) (int64, bool) {
	switch v := t[key].(type) {
	case nil:
		return 0, false
	case int64:
		return v, true
	}
	giveUp(key + " is not a whole number")
	return 0, false
}

func listKey(t table, key string) []string {
	switch v := t[key].(type) {
	case nil:
		return nil
	case []string:
		return v
	}
	giveUp(key + " is not a list of strings")
	return nil
}

// scratchDir is `[env].scratch` without its slashes, for paths relative to the project.
func scratchDir(config table) string {
	dir := strings.Trim(stringKey(section(config, "env"), "scratch", ".claude/tmp"), "/")
	if dir == "" || dir != normPath(dir) || strings.HasPrefix(dir, "..") || strings.HasPrefix(dir, "~") || dir == "." {
		giveUp("unusual scratch folder")
	}
	return dir
}

// parseTOML reads the TOML that .nonslop.toml files are written in: tables, and keys that hold a
// string, a boolean, a whole number or a list of strings. Anything else is Python's to read.
func parseTOML(text string) table {
	if !plainText(strings.ReplaceAll(text, "\r\n", "\n")) {
		giveUp("config is not plain text")
	}
	p := &tomlReader{s: strings.ReplaceAll(text, "\r\n", "\n")}
	root := table{}
	at, seen := root, map[string]bool{}
	for {
		p.blank()
		if p.at >= len(p.s) {
			return root
		}
		if p.s[p.at] == '[' {
			p.at++
			at = root
			name := ""
			for {
				p.spaces()
				key := p.key()
				name += "." + key
				next, ok := at[key].(table)
				if !ok {
					if at[key] != nil {
						giveUp("config table over a key")
					}
					next = table{}
					at[key] = next
				}
				at = next
				p.spaces()
				if !p.take('.') {
					break
				}
			}
			if !p.take(']') || seen[name] {
				giveUp("config table")
			}
			seen[name] = true
		} else {
			key := p.key()
			p.spaces()
			if !p.take('=') || at[key] != nil {
				giveUp("config key")
			}
			p.spaces()
			at[key] = p.value()
		}
		p.lineEnd()
	}
}

type tomlReader struct {
	s  string
	at int
}

func (p *tomlReader) take(c byte) bool {
	if p.at < len(p.s) && p.s[p.at] == c {
		p.at++
		return true
	}
	return false
}

func (p *tomlReader) spaces() {
	for p.take(' ') || p.take('\t') {
	}
}

func (p *tomlReader) comment() {
	if p.take('#') {
		for p.at < len(p.s) && p.s[p.at] != '\n' {
			p.at++
		}
	}
}

// blank skips empty lines and comments.
func (p *tomlReader) blank() {
	for {
		p.spaces()
		p.comment()
		if !p.take('\n') {
			return
		}
	}
}

func (p *tomlReader) lineEnd() {
	p.spaces()
	p.comment()
	if p.at < len(p.s) && !p.take('\n') {
		giveUp("config line")
	}
}

func (p *tomlReader) key() string {
	start := p.at
	for p.at < len(p.s) && (isLetter(p.s[p.at]) || isDigit(p.s[p.at]) || p.s[p.at] == '_' || p.s[p.at] == '-') {
		p.at++
	}
	if start == p.at {
		giveUp("config key")
	}
	return p.s[start:p.at]
}

func (p *tomlReader) str() string {
	quote := p.s[p.at]
	if strings.HasPrefix(p.s[p.at:], strings.Repeat(string(quote), 3)) {
		giveUp("long string in the config")
	}
	p.at++
	var out strings.Builder
	for p.at < len(p.s) && p.s[p.at] != '\n' {
		c := p.s[p.at]
		p.at++
		if c == quote {
			return out.String()
		}
		if c == '\\' && quote == '"' {
			i := -1
			if p.at < len(p.s) {
				i = strings.IndexByte(`"\nt`, p.s[p.at])
			}
			if i < 0 {
				giveUp("escape in the config")
			}
			c = "\"\\\n\t"[i]
			p.at++
		}
		out.WriteByte(c)
	}
	giveUp("open string in the config")
	return ""
}

func (p *tomlReader) value() any {
	rest := p.s[p.at:]
	if rest == "" {
		giveUp("config value")
	}
	switch c := rest[0]; {
	case c == '"' || c == '\'':
		return p.str()
	case c == '[':
		p.at++
		list := []string{}
		for {
			p.blank()
			if p.take(']') {
				return list
			}
			if p.at >= len(p.s) || p.s[p.at] != '"' && p.s[p.at] != '\'' {
				giveUp("list in the config")
			}
			list = append(list, p.str())
			p.blank()
			if !p.take(',') {
				if p.take(']') {
					return list
				}
				giveUp("list in the config")
			}
		}
	}
	end := strings.IndexAny(rest, " \t\n#")
	if end < 0 {
		end = len(rest)
	}
	if end == 0 {
		giveUp("config key without a value")
	}
	p.at += end
	switch rest[:end] {
	case "true":
		return true
	case "false":
		return false
	}
	n := int64(0)
	for i, c := range []byte(rest[:end]) {
		if !isDigit(c) || i == 0 && c == '0' && end > 1 || i > 15 {
			giveUp("config value")
		}
		n = n*10 + int64(c-'0')
	}
	return n
}
