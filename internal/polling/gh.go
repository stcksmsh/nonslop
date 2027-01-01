package polling

import (
	"fmt"
	"math"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"sync"

	"github.com/stcksmsh/nonslop/internal/shell"
)

const limit = 5 // seconds a foreground sleep may take

var (
	// ghValued are the options of `gh pr checks|view` and `gh run list|view|watch` whose next word is
	// their value.
	ghValued = []string{"-R", "--repo", "-i", "--interval", "-q", "--jq", "--json", "-t", "--template", "-L", "--limit",
		"-b", "--branch", "-w", "--workflow", "-j", "--job", "-s", "--status", "-c", "--commit", "-e", "--event",
		"-u", "--user", "-a", "--attempt"}
	// ghAPIValued are those of `gh api`; the rest are switches (--paginate, --silent, -i ...).
	ghAPIValued = []string{"-X", "--method", "-f", "--raw-field", "-F", "--field", "-H", "--header", "--input", "-q", "--jq",
		"-t", "--template", "--cache", "--hostname", "-p", "--preview"}
	prSwitches    = []string{"-w", "-c"} // --web and --comments under `pr`; `run list` gives them values
	falseValues   = []string{"0", "f", "F", "false", "FALSE", "False"}
	beforeCommand = []string{"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time"}
	closers       = []string{"}", "done", "fi", "esac"}
	units         = map[string]float64{"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400} // in seconds
)

// Tables returns every table and limit under its name in polling.py, for cmd/polldump.
func Tables() map[string][]string {
	tables := map[string][]string{
		"GH_VALUED": ghValued, "GH_API_VALUED": ghAPIValued, "FALSE": falseValues, "BEFORE_COMMAND": beforeCommand,
		"CLOSERS": closers, "LIMIT": {fmt.Sprint(limit)},
	}
	for unit, seconds := range units {
		tables["UNITS"] = append(tables["UNITS"], fmt.Sprint(unit, "=", seconds))
	}
	return tables
}

var (
	ciPath = lazy(`(?:^|/)(?:commits/[^?]*/(?:status|statuses)|check-runs|check-suites|actions/runs` +
		`|actions/workflows/[^/?]+/runs)(?:[/?]|$)`)
	apiRepo   = lazy(`^(?:https://api\.github\.com)?/?repos/([^/{}:$]+/[^/{}?$]+)/`)
	pullURL   = lazy(`^https://([^/\s]+)/([^/\s]+/[^/\s]+)/pull/\d+\S*$`)
	prNumber  = lazy(`^(?:#?(\d+)|https://\S+/pull/(\d+)\S*)$`)
	apiMethod = lazy(`^(?:-X=?|--method=)(.+)`)
	apiField  = lazy(`^(?:-[fF]|--(?:raw-)?field\b|--input\b)`)
	forVar    = lazy(`^for\s+([A-Za-z_]\w*)\s+in\b`)
	duration  = lazy(`^(\d+(?:\.\d*)?|\.\d+)([smhd]?)$`)
)

// lazy compiles expr at its first use: most commands the guard sees need none of these.
func lazy(expr string) func() *regexp.Regexp {
	return sync.OnceValue(func() *regexp.Regexp { return regexp.MustCompile(expr) })
}

// ciRead is a `gh` call that reads CI state.
type ciRead struct {
	kind   string // pr or run
	number string // the one the command names, "" for none
	repo   string // the one the command names, "" for none
}

// ghWords returns the words of a `gh` call that are not options or their values.
func ghWords(argv []shell.Word) (words []string) {
	skip := false
	for _, arg := range argv[1:] {
		if skip {
			skip = false
			continue
		}
		if !strings.HasPrefix(arg.Text, "-") || arg.Text == "-" {
			words = append(words, arg.Text)
			continue
		}
		switch group, _, _ := firstThree(words); group {
		case "api":
			skip = slices.Contains(ghAPIValued, arg.Text)
		case "pr":
			skip = slices.Contains(ghValued, arg.Text) && !slices.Contains(prSwitches, arg.Text)
		default:
			skip = slices.Contains(ghValued, arg.Text)
		}
	}
	return words
}

// firstThree returns the first words of a `gh` call, "" for each that is missing.
func firstThree(words []string) (group, sub, target string) {
	var three [3]string
	copy(three[:], words)
	return three[0], three[1], three[2]
}

// namedRepo returns the repository a gh call names itself: `-R`, a pull request or API URL, or
// `GH_REPO=`.
func namedRepo(s *shell.Simple, words []string) string {
	for i, arg := range s.Argv[1:] {
		if (arg.Text == "-R" || arg.Text == "--repo") && i+2 < len(s.Argv) {
			return s.Argv[i+2].Text
		}
		if repo, ok := strings.CutPrefix(arg.Text, "--repo="); ok {
			return repo
		}
		if repo, ok := strings.CutPrefix(arg.Text, "-R"); ok && repo != "" {
			return strings.TrimPrefix(repo, "=")
		}
	}
	for _, word := range words {
		if url := pullURL().FindStringSubmatch(word); url != nil {
			if url[1] == "github.com" {
				return url[2]
			}
			return url[1] + "/" + url[2]
		}
		if found := apiRepo().FindStringSubmatch(word); found != nil && words[0] == "api" {
			return found[1]
		}
	}
	for _, a := range s.Env {
		if a.Name == "GH_REPO" {
			return a.Value.Text
		}
	}
	return ""
}

// writes reports whether a `gh api` call sends something instead of reading.
func writes(argv []shell.Word) bool {
	method, fields := "", false
	for i, arg := range argv {
		if (arg.Text == "-X" || arg.Text == "--method") && i+1 < len(argv) {
			method = argv[i+1].Text
		} else if given := apiMethod().FindStringSubmatch(arg.Text); given != nil {
			method = given[1]
		} else if apiField().MatchString(arg.Text) {
			fields = true
		}
	}
	if method != "" {
		return !strings.EqualFold(method, "GET")
	}
	return fields
}

// readOf returns the CI read that a gh call with these words is, nil when it is none.
func readOf(s *shell.Simple, words []string) *ciRead {
	group, sub, target := firstThree(words)
	switch {
	case group == "pr" && (sub == "checks" || sub == "view"):
		number := ""
		if found := prNumber().FindStringSubmatch(target); found != nil {
			number = found[1] + found[2]
		}
		return &ciRead{"pr", number, namedRepo(s, words)}
	case group == "run" && (sub == "list" || sub == "view"):
		if sub == "list" || !isNumber(target) {
			target = ""
		}
		return &ciRead{"run", target, namedRepo(s, words)}
	case group == "api" && slices.ContainsFunc(words[1:], ciPath().MatchString) && !writes(s.Argv):
		return &ciRead{"run", "", namedRepo(s, words)}
	}
	return nil
}

func isNumber(word string) bool { return word != "" && strings.Trim(word, "0123456789") == "" }

// watching reports whether the last `--watch` option of a gh call is on.
func watching(argv []shell.Word) (on bool) {
	for _, arg := range argv {
		if name, value, given := strings.Cut(arg.Text, "="); name == "--watch" {
			on = !given || !slices.Contains(falseValues, value)
		}
	}
	return on
}

// sleeps returns the seconds a `sleep` command waits, -1 for another program. An operand the shell
// fills in (a variable or a substitution) counts as endless.
func sleeps(s *shell.Simple) float64 {
	if s.Prog() != "sleep" {
		return -1
	}
	total := 0.0
	for _, arg := range s.Argv[1:] {
		if found := duration().FindStringSubmatch(arg.Text); found != nil {
			number, _ := strconv.ParseFloat(found[1], 64) // the one error is a number too large, given as +Inf
			total += number * units[found[2]]
		} else if arg.Text == "" || strings.Contains(arg.Text, "$") || arg.Text == "inf" || arg.Text == "infinity" {
			total = math.Inf(1)
		}
	}
	return total
}

// watched returns the shell command that `watch` runs over and over.
func watched(argv []shell.Word) string {
	i := 1
	for i < len(argv) && strings.HasPrefix(argv[i].Text, "-") {
		option := argv[i].Text
		i++
		if option == "--" {
			break
		}
		if slices.Contains([]string{"-n", "--interval", "-q", "--equexit"}, option) {
			i++
		}
	}
	var words []string
	for _, word := range argv[min(i, len(argv)):] {
		words = append(words, word.Text)
	}
	return strings.Join(words, " ")
}
