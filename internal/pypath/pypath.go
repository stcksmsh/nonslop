// Package pypath reads paths as Python's os.path does, so that both guards look at the same file.
package pypath

import (
	"os"
	"os/user"
	"strconv"
	"strings"
	"unicode"
	"unicode/utf8"
)

// Join returns path as seen from base. A path that starts at the root stays as it is.
func Join(base, path string) string {
	if base == "" || strings.HasPrefix(path, "/") {
		return path
	}
	return strings.TrimSuffix(base, "/") + "/" + path
}

// ExpandUser expands a leading `~` or `~name`. One whose home folder is not known stays as written.
func ExpandUser(path string) string {
	rest, tilde := strings.CutPrefix(path, "~")
	if !tilde {
		return path
	}
	name, rest, below := strings.Cut(rest, "/")
	if below {
		rest = "/" + rest
	}
	home, set := os.LookupEnv("HOME")
	if name != "" || !set {
		account, err := accountOf(name)
		if err != nil {
			return path
		}
		home = account.HomeDir
	}
	if path = strings.TrimRight(home, "/") + rest; path == "" {
		return "/"
	}
	return path
}

// accountOf returns the account of this name, or with "" the one this process runs as.
func accountOf(name string) (*user.User, error) {
	if name == "" {
		return user.LookupId(strconv.Itoa(os.Getuid()))
	}
	return user.Lookup(name)
}

// ExpandHome expands every $HOME and ${HOME}, and then a leading `~`, as the shell does.
func ExpandHome(path string) string {
	var expanded strings.Builder
	for {
		before, after, found := strings.Cut(path, "$")
		expanded.WriteString(before)
		if !found {
			return ExpandUser(expanded.String())
		}
		path = after
		if rest, ok := strings.CutPrefix(after, "{HOME}"); ok {
			path = rest
		} else if rest, ok := strings.CutPrefix(after, "HOME"); ok && !startsInWord(rest) {
			path = rest
		} else {
			expanded.WriteByte('$')
			continue
		}
		expanded.WriteString(ExpandUser("~"))
	}
}

func startsInWord(text string) bool {
	r, _ := utf8.DecodeRuneInString(text)
	return r == '_' || unicode.IsLetter(r) || unicode.IsNumber(r)
}

// Real returns the absolute path with every link followed. Unlike filepath.EvalSymlinks it also answers for a
// path that is not there, and leaves a link that leads back to itself as it is.
func Real(path string) (string, error) {
	if !strings.HasPrefix(path, "/") {
		cwd, err := os.Getwd()
		if err != nil {
			return "", err
		}
		path = cwd + "/" + path
	}
	return follow("/", path, map[string]string{}), nil
}

// follow goes from the real folder at along path. known has where each link met so far leads.
func follow(at, path string, known map[string]string) string {
	for part := range strings.SplitSeq(path, "/") {
		switch part {
		case "", ".":
			continue
		case "..":
			at = at[:max(strings.LastIndex(at, "/"), 1)]
			continue
		}
		next := strings.TrimSuffix(at, "/") + "/" + part
		if real, met := known[next]; met {
			at = real
			continue
		}
		target, err := os.Readlink(next)
		if err != nil { // not a link, or not there
			at = next
			continue
		}
		known[next] = next // for a loop
		if strings.HasPrefix(target, "/") {
			at = "/"
		}
		at = follow(at, target, known)
		known[next] = at
	}
	return at
}
