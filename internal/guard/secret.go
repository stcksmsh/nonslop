package guard

import (
	"strings"

	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/secret"
)

// secretFile returns the secret file that a Read or Grep made from start names, or "".
func secretFile(tool string, fields map[string]any, start string) string {
	named := secret.IsSecret // a Read takes its path as written
	if tool == "Grep" {
		named = secret.NamesSecret
	}
	// Grep's glob is matched below its path, so where its file is cannot be told
	for _, field := range []struct{ key, base string }{{"file_path", start}, {"path", start}, {"glob", ""}} {
		if name, _ := fields[field.key].(string); named(name, field.base, true) {
			return name
		}
	}
	// a link to a secret file reads the secret
	for _, key := range []string{"file_path", "path"} {
		name, _ := fields[key].(string)
		if name == "" || strings.ContainsAny(name, "*?[{") {
			continue
		}
		if strings.ContainsRune(name, 0) {
			crash("ValueError", "embedded null byte")
		}
		real, err := pypath.Real(pypath.Join(start, pypath.ExpandUser(name)))
		if err != nil {
			panic(err)
		}
		if secret.IsSecret(real, "", true) {
			return real
		}
	}
	return ""
}

func secretMessage(name string) string {
	return "`" + name + "` holds secrets; its contents must not enter the conversation. " +
		"Read the `.example` file for the variable names, or, if you are a subagent, report BLOCKED to the " +
		"coordinator; the coordinator notes it under its open items and continues with other work."
}
