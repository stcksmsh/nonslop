package main

import (
	"bytes"
	"errors"
	"os"
	"os/exec"
	"strings"
	"testing"
)

// TestMain runs the program itself when a test starts this binary again.
func TestMain(m *testing.M) {
	if os.Getenv("RUN_MAIN") == "1" {
		os.Args = []string{os.Args[0], "guard"}
		main()
	}
	os.Exit(m.Run())
}

func TestGuardAllowsRead(t *testing.T) {
	var stdout, stderr bytes.Buffer
	input := `{"tool_name":"Read","tool_input":{"file_path":"x"},"cwd":"/tmp"}`
	code := run([]string{"guard"}, strings.NewReader(input), &stdout, &stderr)
	if code != 0 || stdout.Len() != 0 || stderr.Len() != 0 {
		t.Errorf("exit %d, stdout %q, stderr %q, want a silent allow", code, stdout.String(), stderr.String())
	}
}

// A refusal to a reader that is gone must still block, which a death by SIGPIPE does not.
func TestClosedPipeBlocks(t *testing.T) {
	folder := t.TempDir()
	if err := os.WriteFile(folder+"/.nonslop.toml", []byte("a ="), 0o600); err != nil {
		t.Fatal(err)
	}
	for name, input := range map[string]string{
		"refusal": `{"tool_name":"Bash","cwd":"` + folder + `"}`,
		"crash":   `{"cwd":3}`,
	} {
		reader, writer, err := os.Pipe()
		if err != nil {
			t.Fatal(err)
		}
		reader.Close()
		command := exec.Command(os.Args[0])
		command.Env = append(os.Environ(), "RUN_MAIN=1", "SLOP_FAIL_OPEN=")
		command.Stdin, command.Stdout, command.Stderr = strings.NewReader(input), writer, writer
		err = command.Run()
		writer.Close()
		var exit *exec.ExitError
		if !errors.As(err, &exit) || exit.ExitCode() != 2 {
			t.Errorf("%s: %v, want exit 2", name, err)
		}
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
