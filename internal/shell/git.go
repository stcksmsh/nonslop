package shell

import (
	"slices"
	"strings"
)

// Git is a git call behind git's own global options.
type Git struct {
	Sub       Word
	Args      []Word   // everything after the subcommand
	Config    []string // `-c key=value` overrides, lowercased keys
	Directory Word     // where the -C options lead, empty without one
}

// GitCall returns the git subcommand of a simple command, nil when it is none.
func (s *Simple) GitCall() *Git {
	if s.Prog() != "git" {
		return nil
	}
	call := &Git{}
	for i := 1; i < len(s.Argv); i++ {
		arg := s.Argv[i]
		switch {
		case slices.Contains(gitGlobalValue, arg.Text) && i+1 < len(s.Argv):
			i++
			if arg.Text == "-c" {
				call.Config = append(call.Config, configOverride(s.Argv[i].Text))
			} else if arg.Text == "-C" && s.Argv[i].Text != "" {
				call.Directory = inDirectory(call.Directory, s.Argv[i])
			}
		case strings.HasPrefix(arg.Text, "-c") && strings.Contains(arg.Text, "="):
			call.Config = append(call.Config, configOverride(arg.Text[2:]))
		case strings.HasPrefix(arg.Text, "-"):
		default:
			call.Sub, call.Args = arg, s.Argv[i+1:]
			return call
		}
	}
	return nil
}

func configOverride(text string) string {
	key, value, _ := strings.Cut(text, "=")
	return strings.ToLower(key) + "=" + value
}

// inDirectory returns where git stands after `-C to` in from: it changes into each -C in turn.
func inDirectory(from, to Word) Word {
	if from.Text == "" || strings.HasPrefix(to.Text, "/") {
		return to
	}
	// Unmarked also when from or to is Expanded, as in the Python reader.
	return Word{Text: strings.TrimSuffix(from.Text, "/") + "/" + to.Text}
}

// Options splits arguments into short flag letters, long options without their values, and
// positionals. shortValue lists the short options that take a value (`-m msg`, `-mmsg`), longValue the
// long ones (`--message msg`). Their values are skipped, so a value that looks like a flag is not one.
// Everything after `--` is positional.
func Options(args []Word, shortValue string, longValue ...string) (shorts map[string]bool, longs []string, positional []Word) {
	shorts = map[string]bool{}
	for i := 0; i < len(args); i++ {
		arg := args[i].Text
		switch {
		case arg == "--":
			return shorts, longs, append(positional, args[i+1:]...)
		case strings.HasPrefix(arg, "--"):
			name, _, hasValue := strings.Cut(arg, "=")
			longs = append(longs, name)
			if !hasValue && slices.ContainsFunc(longValue, func(full string) bool { return strings.HasPrefix(full, name) }) {
				i++
			}
		case len(arg) > 1 && arg[0] == '-':
			for letters := arg[1:]; letters != ""; {
				_, size := runeAt(letters)
				letter := letters[:size]
				letters = letters[size:]
				if strings.Contains(shortValue, letter) {
					if letters == "" {
						i++ // the value is the next argument
					}
					break
				}
				shorts[letter] = true
			}
		default:
			positional = append(positional, args[i])
		}
	}
	return shorts, longs, positional
}

// HasLong reports whether one of longs is full or an abbreviation of it that git would accept.
func HasLong(longs []string, full string, minimum int) bool {
	return slices.ContainsFunc(longs, func(name string) bool { return len(name) >= minimum && strings.HasPrefix(full, name) })
}
