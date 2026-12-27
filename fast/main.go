package main

import (
	"bufio"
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

func main() {
	if len(os.Args) > 1 && os.Args[1] == "read" {
		readAll()
	}
}
