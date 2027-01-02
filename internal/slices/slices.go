// Package slices reads the records that nonslop keeps of the slices of a project.
package slices

import (
	"encoding/json"
	"os"
	"slices"
	"strings"
	"unicode/utf8"

	"github.com/stcksmsh/nonslop/internal/config"
)

// open are the statuses of a slice that is not finished: its record is still needed.
var open = []any{"open", "blocked", "released"}

// AnyOpen reports whether folder holds the record of a slice that is not finished. A file that is no record does not
// count, nor one that cannot be read, but one that is no UTF-8 does: Python fails on it, and then refuses.
func AnyOpen(folder string) bool {
	entries, _ := os.ReadDir(folder)
	return slices.ContainsFunc(entries, func(entry os.DirEntry) bool {
		if !strings.HasSuffix(entry.Name(), ".json") {
			return false
		}
		data, err := os.ReadFile(folder + "/" + entry.Name())
		var record map[string]json.RawMessage // raw, so that a number too big for Go is no error
		var branch, status any
		return err == nil && (!utf8.Valid(data) || json.Unmarshal(data, &record) == nil &&
			json.Unmarshal(record["branch"], &branch) == nil && !config.Empty(branch) &&
			json.Unmarshal(record["status"], &status) == nil && slices.Contains(open, status))
	})
}
