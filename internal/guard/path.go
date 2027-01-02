package guard

import (
	"cmp"
	"io/fs"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/pypath"
	"github.com/stcksmsh/nonslop/internal/shell"
)

const maxPluginFiles = 5_000 // the plugin holds a few hundred

// gateFolders are the folders of the plugin whose files run as hooks or instruct agents.
var gateFolders = []string{".claude-plugin", "agents", "cli", "hooks", "rules", "scripts", "skills", "templates", "tools"}

var (
	expandUser = pypath.ExpandUser // a test replaces it
	// Roots asks git for a worktree and its main checkout. cmd/gitdump asks only once for each folder.
	Roots = config.Roots
)

// Project is what the path rule protects, every folder with its links followed.
type Project struct {
	worktree, checkout string // as git names them; checkout is "" outside a repository
	top, main          string // the two as real folders
	root               string // the folder of the config
	scratch            string // the scratch folder as the config names it
	records            string // the folder of the slice records, "" outside a repository
	settings           string // the machine.toml of the owner
	plugin, cache      string // the running plugin, and the folder of every installed version, "" without a home folder
	develops           bool   // the plugin is developed in this project
	gateFiles          func() map[string]bool
}

// FindProject asks git for the project of cwd. root is the folder of the config, scratch the scratch folder that it names.
func FindProject(cwd, root, scratch string) (*Project, error) {
	worktree, checkout, err := Roots(cwd)
	if err != nil {
		return nil, err
	}
	p := &Project{worktree: cmp.Or(worktree, root), checkout: checkout, root: root, scratch: strings.Trim(scratch, "/")}
	p.top = realPath("", p.worktree)
	if checkout != "" {
		p.main = realPath("", checkout)
		p.records = pypath.Join(pypath.Join(checkout, scratch), "nonslop/slices")
	}
	p.settings = realPath("", machine.ConfigPath())
	p.plugin = pluginRoot()
	if home := expandUser("~"); !strings.HasPrefix(home, "~") {
		p.cache = realPath(home, ".claude/plugins/cache/nonslop")
	}
	p.develops = inside(p.plugin, p.top) || inside(p.plugin, p.main) || inside(p.top, p.plugin)
	p.gateFiles = sync.OnceValue(func() map[string]bool { return gateFiles(p.plugin) })
	return p, nil
}

// PathReason returns why a write to raw, made from place, is refused, or "".
func (p *Project) PathReason(raw string, place shell.Place) string {
	// a write follows links: judge the file that is really written
	expanded := pypath.ExpandHome(raw)
	path := realPath(place.Folder, expanded)
	for _, folder := range []string{p.top, p.main} {
		if strings.HasPrefix(below(path, folder), p.scratch+"/nonslop/") {
			return "`" + raw + "` is nonslop's own state (logs, slice records, retry counters). It is written by the hooks and " +
				"by `nonslop slice ...`, never by hand."
		}
	}
	if path == p.settings || path == realPath(p.settings, "..") { // a write into the folder may replace the file
		return "`" + raw + "` holds the machine owner's nonslop settings (machine.toml): the memory budget for builds on " +
			"this machine. Only the owner edits it; report what you needed instead."
	}
	if p.cache == "" { // what lies below the home folder cannot be protected
		crash("RuntimeError", "Could not determine home directory.")
	}
	// every installed version is in the cache, not only the one that runs
	if inside(path, p.plugin) && !p.develops || inside(path, p.cache) && !inside(p.top, p.cache) {
		return "`" + raw + "` is inside the installed nonslop plugin; the gates are not yours to edit."
	}
	if place.Unknown && !strings.HasPrefix(expanded, "/") && !p.develops && p.mayEndGateFile(pypath.Join(place.Tail, expanded)) {
		return "`" + raw + "` is written after a `cd` to a variable this hook cannot resolve, and a file in the installed " +
			"nonslop plugin ends with that path; the gates are not yours to edit. cd to a literal path."
	}
	if !inside(path, p.main) || inside(path, p.top) {
		return ""
	}
	// another worktree is not the main checkout, and scratch is shared on purpose
	if within := below(path, p.main); strings.HasPrefix(within, ".claude/worktrees/") || strings.HasPrefix(within, p.scratch+"/") {
		return ""
	}
	return p.inMain(raw)
}

func (p *Project) inMain(raw string) string {
	return "`" + raw + "` is in the main checkout, but you work in the worktree `" + p.worktree + "`. Use paths inside your " +
		"worktree (relative paths are safest)."
}

// mayEndGateFile reports whether path, read from a folder that is not known, may be a gate file of the plugin. It may
// when the plugin holds too many files to tell.
func (p *Project) mayEndGateFile(path string) bool {
	path = filepath.Clean(path)
	for strings.HasPrefix(path, "../") {
		path = path[3:]
	}
	files := p.gateFiles()
	return files == nil || files[path]
}

// gateFiles returns the ends, of at least a folder and a file, of the path of every file in the gate folders of plugin:
// `scripts/guard.py`, `slopstop/slop.py`. A bare name like `README.md` is too common to count. It returns nil for a
// plugin of more than maxPluginFiles.
func gateFiles(plugin string) map[string]bool {
	out, count := map[string]bool{}, 0
	// a folder that cannot be read is left out, so the walk has no error but the one that ends it
	if filepath.WalkDir(plugin, func(path string, entry fs.DirEntry, err error) error {
		if err != nil {
			return nil
		}
		if entry.IsDir() {
			if entry.Name() == ".git" || entry.Name() == "__pycache__" {
				return fs.SkipDir
			}
			return nil
		}
		if count++; count > maxPluginFiles {
			return fs.ErrInvalid
		}
		name := strings.TrimSuffix(below(path, plugin), "/")
		if folder, _, _ := strings.Cut(name, "/"); slices.Contains(gateFolders, folder) {
			for ; strings.Contains(name, "/"); _, name, _ = strings.Cut(name, "/") {
				out[name] = true
			}
		}
		return nil
	}) != nil {
		return nil
	}
	return out
}

// pluginRoot returns the folder of the plugin that this guard belongs to. Its binary is in a folder of the plugin.
func pluginRoot() string {
	if root := os.Getenv("CLAUDE_PLUGIN_ROOT"); root != "" {
		return realPath("", root)
	}
	binary, err := os.Executable()
	if err != nil {
		panic(err)
	}
	return realPath(binary, "../..")
}

// realPath returns path, read from base, with every link followed.
func realPath(base, path string) string {
	path = pypath.Join(base, path)
	if strings.ContainsRune(path, 0) {
		crash("ValueError", "embedded null byte")
	}
	real, err := pypath.Real(path)
	if err != nil {
		panic(err)
	}
	return real
}

// below returns where path is in folder, with a slash behind it: "./" for folder itself, "" for a path outside.
func below(path, folder string) string {
	if folder == "" {
		return ""
	}
	if path == folder {
		return "./"
	}
	if rest, ok := strings.CutPrefix(path, strings.TrimSuffix(folder, "/")+"/"); ok {
		return rest + "/"
	}
	return ""
}

func inside(path, folder string) bool { return below(path, folder) != "" }
