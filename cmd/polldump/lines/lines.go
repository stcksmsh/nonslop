// Package lines is the loop of the test programs polldump and heavydump: a JSON request on each input line, its
// answer on each output line.
package lines

import (
	"encoding/json"
	"log"
	"os"
)

// Serve answers each request on standard input with judge.
func Serve[Request, Answer any](judge func(Request) Answer) {
	in, out := json.NewDecoder(os.Stdin), json.NewEncoder(os.Stdout)
	for in.More() {
		var req Request
		if err := in.Decode(&req); err != nil {
			log.Fatal(err)
		}
		if err := out.Encode(judge(req)); err != nil {
			log.Fatal(err)
		}
	}
}
