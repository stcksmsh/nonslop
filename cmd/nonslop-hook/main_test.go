package main

import (
	"bytes"
	"strings"
	"testing"
)

func TestGuardAllowsRead(t *testing.T) {
	var stdout, stderr bytes.Buffer
	input := `{"tool_name":"Read","tool_input":{"file_path":"x"},"cwd":"/tmp"}`
	code := run([]string{"guard"}, strings.NewReader(input), &stdout, &stderr)
	if code != 0 || stdout.Len() != 0 || stderr.Len() != 0 {
		t.Errorf("exit %d, stdout %q, stderr %q, want a silent allow", code, stdout.String(), stderr.String())
	}
}

func TestUsage(t *testing.T) {
	for _, args := range [][]string{nil, {"gaurd"}, {"guard", "extra"}} {
		var stdout, stderr bytes.Buffer
		code := run(args, strings.NewReader(""), &stdout, &stderr)
		if code != 2 || stdout.Len() != 0 || stderr.String() != "usage: nonslop-hook guard\n" {
			t.Errorf("run(%q): exit %d, stdout %q, stderr %q", args, code, stdout.String(), stderr.String())
		}
	}
}
