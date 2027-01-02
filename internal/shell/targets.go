package shell

import (
	"regexp"
	"slices"
	"strings"
	"sync"

	"github.com/stcksmsh/nonslop/internal/pypath"
)

var (
	// textOnly are the programs that only pass the text of a heredoc on, or store it.
	textOnly = []string{"cat", "tee", "echo", "printf", "gh", "git", "cd", "pushd", "popd", "mkdir", "true", ":"}

	changesAll  = []string{"tee", "mv", "rm", "truncate", "touch", "chmod", "chown", "unlink", "shred", "patch", "rmdir"}
	changesLast = []string{"cp", "ln", "install", "rsync", "scp"}
	takesFolder = []string{"cp", "mv", "ln", "install"} // with -t
	gitChanges  = []string{"checkout", "restore", "rm", "mv"}
	runsCode    = []string{"python", "python3", "node", "perl", "ruby", "php", "deno", "bun"}
	codeOptions = []string{"-c", "-e", "--eval", "-p"}
	osReads     = []string{"path", "environ", "getcwd", "getenv", "listdir", "scandir", "stat", "walk"}
)

// Compiling a pattern takes time, so only a command that needs it does.
var (
	folderNext  = lazy(`^-[A-Za-z]*t$`)
	folderHere  = lazy(`^-[A-Za-z]*t(.+)$`)
	inPlace     = lazy(`^-[A-Za-z]*i`)
	tarExtracts = lazy(`^(?:-?[A-Za-z]*x[A-Za-z]*|--extract|--get)$`)
	codeName    = lazy(`[\pL\pN_./@-]+`)
	heredocName = lazy(`[\pL\pN_./@~${}-]+`)
	osCall      = lazy(`\bos\.([\pL\pN_]*)`)
	// the last alternative is the write mode of perl and ruby: open(F, ">file"), open($f, '>', ...)
	codeWrites = lazy(`open\([^)]*,[\s\v\x1c-\x1f\x{85}\pZ]*['"][wax+]|\bwrite|unlink|\bremove|\brename|\breplace\(` +
		`|shutil|truncate|rmSync|['"]\+?>`)
)

func lazy(pattern string) func() *regexp.Regexp {
	return sync.OnceValue(func() *regexp.Regexp { return regexp.MustCompile(pattern) })
}

// writesInCode reports whether code may write, move or delete a file.
func writesInCode(code string) bool {
	return codeWrites().MatchString(code) || slices.ContainsFunc(osCall().FindAllStringSubmatch(code, -1),
		func(call []string) bool { return !slices.Contains(osReads, call[1]) })
}

// CodeTargets returns the paths in the body of a heredoc that a program may run as code, if the code writes.
func (f Found) CodeTargets(doc Heredoc) []string {
	if f.OnlyPassesText() || !writesInCode(doc.Body) {
		return nil
	}
	return slices.DeleteFunc(heredocName().FindAllString(doc.Body, -1), func(name string) bool { return !strings.Contains(name, "/") })
}

// OnlyPassesText reports whether no program of the command may run what a heredoc gives it.
func (f Found) OnlyPassesText() bool {
	return !slices.ContainsFunc(f.Simples, func(part *Simple) bool {
		// a part without any word is the reader's own, from the text around a substitution
		hasWord := slices.ContainsFunc(part.Argv, func(word Word) bool { return word.Text != "" })
		return hasWord && (!slices.Contains(textOnly, part.Prog()) || part.behindXargs())
	})
}

// Targets returns the paths that s writes, moves or deletes, as far as its words show.
func (s *Simple) Targets() []string {
	var out, all, args []string // all holds the words behind the program, args those that are no options
	for _, target := range s.Writes {
		out = append(out, target.Text)
	}
	if len(s.Argv) == 0 {
		return out
	}
	for _, arg := range s.Argv[1:] {
		all = append(all, arg.Text)
		if !strings.HasPrefix(arg.Text, "-") {
			args = append(args, arg.Text)
		}
	}
	prog := s.Prog()
	folder, given := "", false
	if slices.Contains(takesFolder, prog) {
		folder, given = targetFolder(all)
	}
	if given {
		out = append(out, folder)
		for _, arg := range args {
			if arg != folder {
				out = append(out, pypath.Join(folder, baseName(strings.TrimRight(arg, "/"))))
			}
		}
	}
	switch {
	case slices.Contains(changesAll, prog),
		prog == "sed" && slices.ContainsFunc(all, func(arg string) bool {
			return strings.HasPrefix(arg, "--in-place") || inPlace().MatchString(arg)
		}),
		prog == "perl" && slices.ContainsFunc(all, inPlace().MatchString):
		out = append(out, args...)
	case slices.Contains(changesLast, prog) && !given:
		out = append(out, args[max(len(args)-1, 0):]...)
	case prog == "dd":
		for _, arg := range all {
			if file, ok := strings.CutPrefix(arg, "of="); ok {
				out = append(out, file)
			}
		}
	case slices.Contains(runsCode, prog):
		for i, arg := range all[min(1, len(all)):] {
			if slices.Contains(codeOptions, all[i]) && writesInCode(arg) {
				out = append(out, codeName().FindAllString(arg, -1)...)
			}
		}
	}
	if git := s.GitCall(); git != nil && slices.Contains(gitChanges, git.Sub.Text) {
		for _, arg := range git.Args {
			if !strings.HasPrefix(arg.Text, "-") {
				out = append(out, pypath.Join(git.Directory.Text, arg.Text))
			}
		}
	}
	return append(out, optionFolders(prog, all)...)
}

// targetFolder returns the folder of the first -t or --target-directory in args, into which every source goes.
func targetFolder(args []string) (folder string, given bool) {
	for i, arg := range args {
		if folder, given = strings.CutPrefix(arg, "--target-directory="); given {
			return folder, true
		}
		if arg == "--target-directory" || folderNext().MatchString(arg) {
			if i+1 < len(args) {
				return args[i+1], true
			}
			return "", false
		}
		if match := folderHere().FindStringSubmatch(arg); match != nil {
			return match[1], true
		}
	}
	return "", false
}

// OptionFolders returns every folder that an option of s names as the one to write into.
func (s *Simple) OptionFolders() []string { return optionFolders(s.Prog(), Texts(s.Argv[1:])) }

// optionFolders returns every folder that an option names as the one to write into: `cp -t <folder>`,
// `tar -x -C <folder>`.
func optionFolders(prog string, args []string) (out []string) {
	long := ""
	if slices.Contains(takesFolder, prog) {
		long, out = "--target-directory", shortValues(args, 't', "gmoSt", false)
	} else if prog == "tar" && slices.ContainsFunc(args, tarExtracts().MatchString) {
		long, out = "--directory", shortValues(args, 'C', "bCfFgHIKLNTVX", true)
	} else {
		return nil
	}
	for i, arg := range args {
		if value, ok := strings.CutPrefix(arg, long+"="); ok {
			out = append(out, value)
		} else if arg == long && i+1 < len(args) {
			out = append(out, args[i+1])
		}
	}
	return out
}

// shortValues returns the values of the short option letter, also at the end of a group: in `cp -rt <folder>` the rest
// of the word or the next word is its value. takes holds the letters that take a value. In the old style of tar
// (`tar xC <folder>`) each such letter takes the next word in turn.
func shortValues(args []string, letter byte, takes string, oldStyle bool) (out []string) {
	if oldStyle && !strings.HasPrefix(args[0], "-") {
		values := args[1:]
		for i := 0; i < len(args[0]) && len(values) > 0; i++ {
			if strings.IndexByte(takes, args[0][i]) >= 0 {
				if args[0][i] == letter {
					out = append(out, values[0])
				}
				values = values[1:]
			}
		}
	}
	for i, arg := range args {
		if !strings.HasPrefix(arg, "-") || strings.HasPrefix(arg, "--") {
			continue
		}
		at := strings.IndexAny(arg, takes)
		if at < 0 || arg[at] != letter {
			continue
		}
		if value := arg[at+1:]; value != "" {
			out = append(out, value)
		} else if i+1 < len(args) {
			out = append(out, args[i+1])
		}
	}
	return slices.DeleteFunc(out, func(value string) bool { return value == "" }) // `-C "$(mktemp -d)"` is read as empty
}
