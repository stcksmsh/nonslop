// Package config finds, reads and checks .nonslop.toml. It is the Go port of the config part of
// plugin/scripts/nonslop_config.py and answers as that file does, its quirks included;
// tests/test_go_config_parity.py compares the two and lists what may differ.
//
// Reading (Load) and checking (LoadChecked, Check) are separate, as in Python: some commands tolerate a
// mistyped table and report it themselves.
package config

import (
	"fmt"
	"math/big"
	"os"
	"slices"
)

// Name is the file that wires a project.
const Name = ".nonslop.toml"

// Error says what is wrong with the content of a .nonslop.toml: Python's ConfigError.
type Error struct{ Text string }

func (e *Error) Error() string { return e.Text }

// Fault is any other failure. Kind is the name of the exception Python raises there.
type Fault struct{ Kind, Text string }

func (f *Fault) Error() string { return f.Text }

// Table is a TOML table. It keeps the order of its keys, because error texts print whole tables.
//
// A value is a string, bool, int64, *big.Int (an integer beyond 64 bits), float64, Moment, []any or *Table.
type Table struct {
	keys   []string
	values map[string]any
}

func newTable() *Table { return &Table{values: map[string]any{}} }

// Keys returns the keys in the order the file has them.
func (t *Table) Keys() []string { return slices.Clone(t.keys) }

// Get returns the value of key and whether the table has it.
func (t *Table) Get(key string) (any, bool) {
	value, ok := t.values[key]
	return value, ok
}

func (t *Table) set(key string, value any) {
	if _, ok := t.values[key]; !ok {
		t.keys = append(t.keys, key)
	}
	t.values[key] = value
}

// Load returns the config that covers start and the folder that holds it, or a nil table when the
// project is not wired.
func Load(start string) (*Table, string, error) {
	path, err := find(start)
	if err != nil || path == "" {
		return nil, "", err
	}
	table, err := Read(path)
	if err != nil {
		return nil, "", err
	}
	return table, parent(path), nil
}

// LoadChecked is Load followed by Check, for the hooks that read the tables it covers.
func LoadChecked(start string) (*Table, string, error) {
	table, root, err := Load(start)
	if err != nil || table == nil {
		return nil, "", err
	}
	if err := Check(table); err != nil {
		return nil, "", err
	}
	return table, root, nil
}

// Read reads one config file and lays the profile of this side over it.
func Read(path string) (*Table, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, osFault(err, path)
	}
	table, err := parse(data)
	if err != nil {
		return nil, err
	}
	applyProfile(table)
	return table, nil
}

// KeyType says what the value of one key must be.
type KeyType struct {
	Key, Expected string
	Valid         func(any) bool
}

// TableTypes lists the keys of one table that have a type. The table itself must be a table.
type TableTypes struct {
	Table string
	Keys  []KeyType
}

// Types holds what Check checks, in the order it reports: Python's TABLE_KEYS.
var Types = []TableTypes{
	{"commands", nil},
	{"merge", nil},
	{"env", []KeyType{
		{"scratch", "a path string", isString},
		{"audio_sink", "a string", isString},
	}},
	{"done", []KeyType{
		{"branch_prefix", "a string", isString},
		{"min_free_gb", "a number", isNumber},
		{"require", "a list of check names", isStrings},
		{"auto_clean", "true or false", isBool},
		{"plain", "true or false", isBool},
		{"stop_retries", "a whole number", isWhole},
	}},
	{"rules", []KeyType{
		{"notes", "a list of strings", isStrings},
	}},
	{"state", []KeyType{
		{"file", "a path string", isString},
	}},
}

func isString(value any) bool { _, ok := value.(string); return ok }

func isBool(value any) bool { _, ok := value.(bool); return ok }

func isWhole(value any) bool {
	switch value.(type) {
	case int64, *big.Int:
		return true
	}
	return false
}

func isNumber(value any) bool { _, ok := value.(float64); return ok || isWhole(value) }

func isStrings(value any) bool {
	list, ok := value.([]any)
	return ok && !slices.ContainsFunc(list, func(item any) bool { return !isString(item) })
}

// Check returns an *Error for the first wrong type in a table the hooks read. An absent table or key is
// fine, and so is an empty table.
func Check(config *Table) error {
	for _, types := range Types {
		value, ok := config.Get(types.Table)
		if !ok {
			continue
		}
		section, ok := value.(*Table)
		if !ok {
			return &Error{fmt.Sprintf("[%s] must be a table", types.Table)}
		}
		for _, key := range types.Keys {
			if value, ok := section.Get(key.Key); ok && !key.Valid(value) {
				return &Error{fmt.Sprintf("[%s].%s must be %s, got %s", types.Table, key.Key, key.Expected, Repr(value))}
			}
		}
	}
	return nil
}

// Side says which swarm this process runs in: NONSLOP_SIDE when it names a side, else "cloud" in a
// Claude Code cloud session, else "laptop".
func Side() string {
	if chosen := os.Getenv("NONSLOP_SIDE"); chosen == "laptop" || chosen == "cloud" {
		return chosen
	}
	if os.Getenv("CLAUDE_CODE_REMOTE") == "true" {
		return "cloud"
	}
	return "laptop"
}

// applyProfile lays [profile.<side>] over the rest of the config, key by key inside each table. A profile
// value that is not a table replaces the top-level key whole.
func applyProfile(config *Table) {
	profiles, ok := config.values["profile"].(*Table)
	if !ok {
		return
	}
	overlay, ok := profiles.values[Side()].(*Table)
	if !ok {
		return
	}
	for _, name := range overlay.keys {
		value := overlay.values[name]
		over, isTable := value.(*Table)
		base, hasTable := config.values[name].(*Table)
		if isTable && hasTable {
			merged := newTable()
			for _, from := range []*Table{base, over} {
				for _, key := range from.keys {
					merged.set(key, from.values[key])
				}
			}
			value = merged
		}
		config.set(name, value)
	}
}
