package main

// Python's posixpath and fnmatch rules, which the guard's verdicts are written in.

import (
	"os"
	"strings"
)

// normPath is os.path.normpath.
func normPath(p string) string {
	if p == "" {
		return "."
	}
	slashes := 0
	if p[0] == '/' {
		slashes = 1
		if strings.HasPrefix(p, "//") && !strings.HasPrefix(p, "///") {
			slashes = 2
		}
	}
	var out []string
	for _, part := range strings.Split(p, "/") {
		if part == "" || part == "." {
			continue
		}
		if part != ".." || slashes == 0 && len(out) == 0 || len(out) > 0 && out[len(out)-1] == ".." {
			out = append(out, part)
		} else if len(out) > 0 {
			out = out[:len(out)-1]
		}
	}
	if s := strings.Repeat("/", slashes) + strings.Join(out, "/"); s != "" {
		return s
	}
	return "."
}

// joinPath is os.path.join of two parts.
func joinPath(a, b string) string {
	if strings.HasPrefix(b, "/") || a == "" {
		return b
	}
	if strings.HasSuffix(a, "/") {
		return a + b
	}
	return a + "/" + b
}

// realPath is os.path.realpath of an absolute path: what is missing stays as it is written.
func realPath(p string) string {
	if !strings.HasPrefix(p, "/") {
		giveUp("relative path")
	}
	todo, at, links := strings.Split(p, "/"), "/", 0
	for len(todo) > 0 {
		part := todo[0]
		todo = todo[1:]
		if part == "" || part == "." {
			continue
		}
		if part == ".." {
			at = parent(at)
			continue
		}
		next := joinPath(at, part)
		info, err := os.Lstat(next)
		if err == nil && info.Mode()&os.ModeSymlink != 0 {
			target, err := os.Readlink(next)
			if links++; links > 40 || err != nil {
				giveUp("symlink loop")
			}
			if strings.HasPrefix(target, "/") {
				at = "/"
			}
			todo = append(strings.Split(target, "/"), todo...)
			continue
		}
		at = next
	}
	return at
}

func parent(p string) string {
	if i := strings.LastIndexByte(p, '/'); i > 0 {
		return p[:i]
	}
	return "/"
}

// within says whether p is dir or lies under it; both are resolved.
func within(p, dir string) bool {
	return p == dir || dir == "/" || strings.HasPrefix(p, dir+"/")
}

func exists(p string) bool {
	_, err := os.Stat(p)
	return err == nil
}

// globMatch is fnmatch.fnmatchcase(name, pattern).
func globMatch(pattern, name string) bool {
	return globRunes([]rune(pattern), []rune(name))
}

func globRunes(p, s []rune) bool {
	for len(p) > 0 {
		switch p[0] {
		case '*':
			for len(p) > 0 && p[0] == '*' {
				p = p[1:]
			}
			if len(p) == 0 {
				return true
			}
			for i := 0; i <= len(s); i++ {
				if globRunes(p, s[i:]) {
					return true
				}
			}
			return false
		case '?':
			if len(s) == 0 {
				return false
			}
			p, s = p[1:], s[1:]
		case '[':
			j := 1
			if j < len(p) && p[j] == '!' {
				j++
			}
			if j < len(p) && p[j] == ']' {
				j++
			}
			for j < len(p) && p[j] != ']' {
				j++
			}
			if j >= len(p) {
				if len(s) == 0 || s[0] != '[' {
					return false
				}
				p, s = p[1:], s[1:]
				continue
			}
			if len(s) == 0 || !classHas(p[1:j], s[0]) {
				return false
			}
			p, s = p[j+1:], s[1:]
		default:
			if len(s) == 0 || s[0] != p[0] {
				return false
			}
			p, s = p[1:], s[1:]
		}
	}
	return len(s) == 0
}

func classHas(class []rune, c rune) bool {
	negated := class[0] == '!'
	if negated {
		class = class[1:]
	}
	found := false
	for i := 0; i < len(class); i++ {
		if i+2 < len(class) && class[i+1] == '-' {
			found = found || class[i] <= c && c <= class[i+2]
			i += 2
		} else {
			found = found || class[i] == c
		}
	}
	return found != negated
}
