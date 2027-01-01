package config

import (
	"errors"
	"fmt"
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/BurntSushi/toml"
)

// parse reads a config with the TOML library, whose verdict and values stand, but for what reader.check
// refuses. ACCEPTED in tests/test_go_config_parity.py lists how they differ from Python's tomllib.
func parse(data []byte) (table Table, err error) {
	if !utf8.Valid(data) {
		return nil, &Fault{"UnicodeDecodeError", Name + " is not UTF-8"}
	}
	defer func() {
		if r := recover(); r != nil { // the library panics on what it takes for its own bugs; refuse the file
			table, err = nil, &Error{fmt.Sprintf("%s: %v", Name, r)}
		}
	}()
	// as Python does, so that a multi-line string is the same with either line ending
	meta, err := toml.Decode(strings.ReplaceAll(string(data), "\r\n", "\n"), &table)
	if err == nil {
		r := reader{found: map[string]int{}, plain: map[string]bool{}}
		r.normal(nil, table)
		err = r.check(&meta)
	}
	if err != nil {
		return nil, &Error{fmt.Sprintf("%s: %v", Name, err)}
	}
	return table, nil
}

// reader notes what the library returned. A key inside an array has one path for all elements.
type reader struct {
	found map[string]int  // how many values are at a path
	plain map[string]bool // the paths with a value that is not a table
}

// normal gives every array one Go type and every time Python's precision.
func (r reader) normal(path toml.Key, value any) any {
	switch v := value.(type) {
	case map[string]any:
		for key, item := range v {
			path := append(path, key) // every name is taken before a sibling reuses the array
			name := path.String()
			v[key] = r.normal(path, item)
			_, isTable := v[key].(map[string]any)
			r.found[name]++
			r.plain[name] = r.plain[name] || !isTable
		}
	case []any:
		for i, item := range v {
			v[i] = r.normal(path, item)
		}
	case []map[string]any:
		r.found[path.String()] += len(v) - 1 // the file has a header for each
		list := make([]any, len(v))
		for i, item := range v {
			list[i] = r.normal(path, item)
		}
		return list
	case time.Time:
		return v.Truncate(time.Microsecond)
	}
	return value
}

// check refuses the files of which the library returns less than they say, without an error. Where a dotted
// key opened a table (`a.b = 1`) and it is declared again (`a = 2`, `a = {c = 2}`), one of the two is dropped.
// Under an empty key, an array in an array loses a level. Not seen here: a value dropped inside one element of
// an array of tables, when another element has that key as well. No key that nonslop reads is in such an array.
func (r reader) check(meta *toml.MetaData) error {
	if slices.ContainsFunc(meta.Keys(), func(key toml.Key) bool { return slices.Contains(key, "") }) {
		return errors.New("an empty key is not supported")
	}
	declared := map[string]int{}
	for _, key := range meta.Keys() {
		name, kind := key.String(), meta.Type(key...)
		declared[name]++
		if declared[name] > r.found[name] || !r.plain[name] && kind != "Hash" && kind != "ArrayHash" {
			return fmt.Errorf("%s is declared twice", name)
		}
	}
	return nil
}
