// Package secret tells from a name whether a file holds secrets, and which such file a reading program or a recursive
// search would print: the Go port of is_secret, reader_secret, recursive_search and what they use in
// plugin/scripts/guard.py.
package secret

import (
	"bytes"
	"os"
	"path"
	"slices"
	"strings"
	"unicode"

	"github.com/stcksmsh/nonslop/internal/pypath"
)

// Forms are the names of secret files, in lower case, as globs of `*` and `?`, so that a glob in a command can be
// matched against them.
var Forms = []string{".env", ".env.?*", ".envrc", ".secrets", ".netrc", ".npmrc", ".pypirc", ".pgpass", "id_rsa",
	"id_dsa", "id_ecdsa", "id_ed25519", "?*.pem", "?*.key", "credentials*.json", "client_secret*.json",
	"secrets.yml", "secrets.yaml", "?*.tfvars"}

// ExemptEnds are the endings of a file that only shows which names a secret file has, or of a public key.
var ExemptEnds = []string{".example", ".sample", ".template", ".dist", ".defaults", ".pub"}

// publicLabels are what follows `-----BEGIN` in a file that is public.
var publicLabels = []string{" CERTIFICATE-----", " X509 CERTIFICATE-----", " TRUSTED CERTIFICATE-----",
	" CERTIFICATE REQUEST-----", " NEW CERTIFICATE REQUEST-----", " PUBLIC KEY-----", " RSA PUBLIC KEY-----",
	" PGP PUBLIC KEY BLOCK-----"}

const maxPEM = 1 << 20

// IsSecret reports whether name, taken as written, is a secret file. A relative one is looked at on disk only when
// base, the folder it is read from, is not "". With publicOK a file that holds only public keys or certificates
// is not secret.
func IsSecret(name, base string, publicOK bool) bool {
	last := fold(lastPart(name))
	named := slices.ContainsFunc(Forms, func(form string) bool {
		ok, _ := path.Match(form, last)
		return ok
	})
	if !named && !inSecretPlace(name) || endsExempt(last) {
		return false
	}
	full := pypath.Join(base, pypath.ExpandHome(name))
	if !strings.HasPrefix(full, "/") {
		return true
	}
	if publicOK && isPublic(full) {
		return false
	}
	// a folder below ~/.ssh is not a file directly in it
	return named || !isDir(full)
}

func lastPart(name string) string {
	name = strings.TrimRight(name, "/")
	return name[strings.LastIndex(name, "/")+1:]
}

func endsExempt(name string) bool {
	return slices.ContainsFunc(ExemptEnds, func(end string) bool { return strings.HasSuffix(name, end) })
}

// fold returns name in lower case. The two letters that only an upper case shares with ASCII count as that one.
func fold(name string) string {
	return strings.Map(func(r rune) rune {
		switch r {
		case 'ſ':
			return 's'
		case 'ı':
			return 'i'
		}
		return unicode.ToLower(r)
	}, name)
}

// inSecretPlace knows secret files by their folder, whose name alone is too common to refuse.
func inSecretPlace(name string) bool {
	if strings.HasSuffix("/"+strings.TrimSuffix(name, "\n"), "/.aws/credentials") {
		return true
	}
	cut := strings.LastIndex(name, "/") + 1
	folder, file := name[:cut], name[cut:]
	return strings.HasSuffix("/"+folder, "/.ssh/") && file != "" && !strings.ContainsAny(file, "*?[{$") &&
		!strings.HasPrefix(file, "known_hosts") && file != "authorized_keys" && file != "config"
}

// isPublic reports whether a .pem or .key file is there and holds certificates, requests or public keys only.
func isPublic(name string) bool {
	if !isPEM(name) {
		return false
	}
	info, err := os.Stat(name)
	if err != nil || !info.Mode().IsRegular() || info.Size() >= maxPEM {
		return false
	}
	data, err := os.ReadFile(name)
	if err != nil {
		return false
	}
	public := false
	for line := range bytes.FieldsFuncSeq(data, func(r rune) bool { return r == '\r' || r == '\n' }) {
		if _, label, begins := bytes.Cut(line, []byte("-----BEGIN")); begins {
			if !slices.Contains(publicLabels, string(bytes.TrimRight(label, " \t"))) {
				return false
			}
			public = true
		}
	}
	return public
}

func isPEM(name string) bool {
	lower := strings.ToLower(name)
	return strings.HasSuffix(lower, ".pem") || strings.HasSuffix(lower, ".key")
}

func isDir(name string) bool {
	info, err := os.Stat(name)
	return err == nil && info.IsDir()
}
