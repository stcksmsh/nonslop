// Command nonslop-hook is nonslop's hooks as one binary, started by Claude Code without a shell.
package main

import (
	"fmt"
	"io"
	"os"

	"github.com/stcksmsh/nonslop/internal/guard"
	"github.com/stcksmsh/nonslop/internal/hook"
)

func main() {
	os.Exit(run(os.Args[1:], os.Stdin, os.Stdout, os.Stderr))
}

func run(args []string, stdin io.Reader, stdout, stderr io.Writer) int {
	if len(args) == 1 && args[0] == "guard" {
		return hook.Run(guard.Check, stdin, stdout, stderr)
	}
	fmt.Fprintln(stderr, "usage: nonslop-hook guard")
	return 2
}
