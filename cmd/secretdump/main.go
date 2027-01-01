// Command secretdump prints what the functions of internal/secret and internal/pypath return, for
// tests/test_go_secret_parity.py to compare with the Python ones. It is a test program and is never shipped.
//
// It first prints the tables. Then each input line is [function, name, base, whether a public file passes], and each
// output line is the result.
package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"os"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/secret"
)

func main() {
	if err := run(os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "secretdump:", err)
		os.Exit(1)
	}
}

func run(stdin io.Reader, stdout io.Writer) error {
	in := json.NewDecoder(bufio.NewReader(stdin))
	buffered := bufio.NewWriter(stdout)
	out := json.NewEncoder(buffered)
	if err := out.Encode([]any{secret.Forms, secret.ExemptEnds, secret.Stems}); err != nil {
		return err
	}
	for {
		var function, name, base string
		var publicOK bool
		if err := in.Decode(&[]any{&function, &name, &base, &publicOK}); err == io.EOF {
			return buffered.Flush()
		} else if err != nil {
			return err
		}
		result, err := call(function, name, base, publicOK)
		if err != nil {
			return err
		}
		if err := out.Encode(result); err != nil {
			return err
		}
	}
}

func call(function, name, base string, publicOK bool) (any, error) {
	switch function {
	case "is_secret":
		return secret.IsSecret(name, base, publicOK), nil
	case "names_secret":
		return secret.NamesSecret(name, base, publicOK), nil
	case "glob_secret":
		return secret.GlobSecret(name), nil
	case "braces":
		return secret.Braces(name), nil
	case "expand_home":
		return pypath.ExpandHome(name), nil
	case "realpath":
		return pypath.Real(pypath.Join(base, pypath.ExpandUser(name)))
	}
	return nil, fmt.Errorf("no function %q", function)
}
