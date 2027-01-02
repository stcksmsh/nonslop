package guard

import (
	"cmp"
	"os"
	"strings"

	"github.com/stcksmsh/nonslop/internal/config"
	"github.com/stcksmsh/nonslop/internal/machine"
	"github.com/stcksmsh/nonslop/internal/pypath"
)

// PathReason returns why an edit of the file raw, made from cwd, is refused, or "". root is the folder of the config,
// scratch the scratch folder as the config names it. It is exported for cmd/pathdump.
func PathReason(raw, cwd, root, scratch string) string {
	scratch = strings.Trim(scratch, "/")
	worktree, checkout, err := config.Roots(cwd)
	if err != nil {
		fail(err)
	}
	worktree = cmp.Or(worktree, root)
	// a write follows links: judge the file that is really written
	path, top, main := realPath(cwd, pypath.ExpandHome(raw)), realPath("", worktree), ""
	if checkout != "" {
		main = realPath("", checkout)
	}
	for _, folder := range []string{top, main} {
		if strings.HasPrefix(below(path, folder), scratch+"/nonslop/") {
			return "`" + raw + "` is nonslop's own state (logs, slice records, retry counters). It is written by the hooks and " +
				"by `nonslop slice ...`, never by hand."
		}
	}
	settings := realPath("", machine.ConfigPath())
	if path == settings || path == realPath(settings, "..") { // a write into the folder may replace the file
		return "`" + raw + "` holds the machine owner's nonslop settings (machine.toml): the memory budget for builds on " +
			"this machine. Only the owner edits it; report what you needed instead."
	}
	// every installed version is in the cache, not only the one that runs
	plugin, cache := pluginRoot(), realPath("", pypath.ExpandUser("~/.claude/plugins/cache/nonslop"))
	develops := inside(plugin, top) || inside(plugin, main) || inside(top, plugin)
	if inside(path, plugin) && !develops || inside(path, cache) && !inside(top, cache) {
		return "`" + raw + "` is inside the installed nonslop plugin; the gates are not yours to edit."
	}
	if !inside(path, main) || inside(path, top) {
		return ""
	}
	// another worktree is not the main checkout, and scratch is shared on purpose
	if within := below(path, main); strings.HasPrefix(within, ".claude/worktrees/") || strings.HasPrefix(within, scratch+"/") {
		return ""
	}
	return "`" + raw + "` is in the main checkout, but you work in the worktree `" + worktree + "`. Use paths inside your " +
		"worktree (relative paths are safest)."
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
	if strings.ContainsRune(path, 0) {
		crash("ValueError", "embedded null byte")
	}
	real, err := pypath.Real(pypath.Join(base, path))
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
