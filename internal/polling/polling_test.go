package polling

import (
	"errors"
	"math"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/stcksmsh/nonslop/internal/shell"
)

func far() time.Time { return time.Now().Add(time.Minute) }

// callsOf returns the commands of text, and fails the test when there is none.
func callsOf(t *testing.T, text string) []call {
	t.Helper()
	calls, _, err := commands(text, far())
	if err != nil || len(calls) == 0 {
		t.Fatalf("%q: %d commands, %v", text, len(calls), err)
	}
	return calls
}

func TestReadOf(t *testing.T) {
	none := ciRead{}
	for command, want := range map[string]ciRead{
		"gh pr checks 5":        {"pr", "5", ""},
		"gh pr view '#5' -w -c": {"pr", "5", ""},
		"gh pr view -w 5":       {"pr", "5", ""},
		"gh pr checks https://github.com/a/b/pull/5/files": {"pr", "5", "a/b"},
		"gh pr checks branch":                              {"pr", "", ""},
		"gh pr list":                                       none,
		"gh run list -w 5":                                 {"run", "", ""},
		"gh run list 5":                                    {"run", "", ""},
		"gh run view 5":                                    {"run", "5", ""},
		"gh run view x5":                                   {"run", "", ""},
		"gh run watch 5":                                   none,
		"gh -R a/b pr checks 5":                            {"pr", "5", "a/b"},
		"gh pr checks 5 --help":                            none,
		"echo gh pr checks 5":                              none,
		"gh":                                               none,
		"gh api repos/a/b/commits/c/status":                {"run", "", "a/b"},
		"gh api repos/a/b/commits/c/d/statuses?e=f":        {"run", "", "a/b"},
		"gh api check-runs/1":                              {"run", "", ""},
		"gh api /check-suites":                             {"run", "", ""},
		"gh api check-runsx":                               none,
		"gh api xcheck-runs":                               none,
		"gh api repos/a/b/actions/workflows/c/runs":        {"run", "", "a/b"},
		"gh api actions/runs -q check-runs":                {"run", "", ""},
		"gh api x -q check-runs":                           none,
		"gh api actions/runs -X POST":                      none,
		"gh api actions/runs -XPOST":                       none,
		"gh api actions/runs -X=get -f a=b":                {"run", "", ""},
		"gh api actions/runs --method=get":                 {"run", "", ""},
		"gh api actions/runs --method GET -F a=b":          {"run", "", ""},
		"gh api actions/runs -X":                           {"run", "", ""},
		"gh api actions/runs -fa=b":                        none,
		"gh api actions/runs --raw-field a=b":              none,
		"gh api actions/runs --field=a=b":                  none,
		"gh api actions/runs --fields":                     {"run", "", ""},
		"gh api actions/runs --input -":                    none,
	} {
		got := none
		if read := callsOf(t, command)[0].read; read != nil {
			got = *read
		}
		if got != want {
			t.Errorf("%s: %+v, want %+v", command, got, want)
		}
	}
}

func TestNamedRepo(t *testing.T) {
	for command, want := range map[string]string{
		"gh pr checks 5":                                     "",
		"gh pr checks 5 -R a/b":                              "a/b",
		"gh --repo a/b pr checks 5 -R c/d":                   "a/b",
		"gh -Ra/b pr checks":                                 "a/b",
		"gh -R=a/b pr checks":                                "a/b",
		"gh pr checks --repo=a/b":                            "a/b",
		"GH_REPO=a/b gh pr checks -R":                        "a/b",
		"GH_REPO=a/b gh pr checks --repo=":                   "",
		"GH_REPO=a/b gh pr checks -R c/d":                    "c/d",
		"gh pr view https://github.com/a/b/pull/5":           "a/b",
		"gh pr view https://git.example.com/a/b/pull/5#c":    "git.example.com/a/b",
		"gh pr view https://github.com/a/b/issues/5":         "",
		"gh pr view repos/a/b/c":                             "",
		"gh api repos/a/b/actions/runs":                      "a/b",
		"gh api /repos/a/b/actions/runs":                     "a/b",
		"gh api https://api.github.com/repos/a/b/check-runs": "a/b",
		"gh api 'repos/{owner}/{repo}/actions/runs'":         "",
		"gh api orgs/repos/a/b/c":                            "",
	} {
		c := callsOf(t, command)[0]
		if got := namedRepo(c.Simple, c.words); got != want {
			t.Errorf("%s: %q, want %q", command, got, want)
		}
	}
}

func TestSleeps(t *testing.T) {
	for command, want := range map[string]float64{
		"sleep 5": 5, "sleep 5.": 5, "sleep .5m": 30, "sleep 1 2s 3": 6, "sleep 2h": 7200, "sleep 1d": 86400, "sleep": 0,
		"sleep 5x": 0, "sleep -- 7": 7, "sleep infinity 1": math.Inf(1), "sleep inf": math.Inf(1), "sleep 1 $n": math.Inf(1),
		"sleep ''": math.Inf(1), "sleep $(a)": math.Inf(1), "sleep " + strings.Repeat("9", 400): math.Inf(1), "echo 5": -1,
	} {
		if got := sleeps(callsOf(t, command)[0].Simple); got != want {
			t.Errorf("%.40s: %v, want %v", command, got, want)
		}
	}
}

func TestLoops(t *testing.T) {
	for text, want := range map[string][]string{
		"while a; do b; done":                         {"while a; do b; done"},
		"x; until a; do b; done; y":                   {"until a; do b; done"},
		"for a in b; do while c; do d; done; done":    {"while c; do d; done", "for a in b; do while c; do d; done; done"},
		"while a; do b":                               nil,
		"a; done":                                     nil,
		"while a; do echo done; b; done":              {"while a; do echo done; b; done"},
		"while a; do 'done ' # done\ndone":            {"while a; do 'done ' # done\ndone"},
		"while a; do b <<E\ndone\nE\ndone":            {"while a; do b <<E\ndone\nE\ndone"},
		"while a; do b; d\\one":                       nil,
		"while a; do b; done.x":                       nil,
		"echo while; done":                            nil,
		"if ! while a; do b; done; then c; fi":        {"while a; do b; done"},
		"echo $(while a; do b; done)":                 {"while a; do b; done"},
		"bash -c 'for a in b; do c; done'":            {"for a in b; do c; done"},
		"echo 'for a in b; do c; done'":               nil,
		"a | while b; do c; done >d":                  {"while b; do c; done"},
		"a > while; done":                             nil,
		"$(while a; do b; done; while a; do b; done)": {"while a; do b; done", "while a; do b; done"},
	} {
		got, err := loops([]string{text}, far())
		if err != nil || !slices.Equal(got, want) {
			t.Errorf("%q: %q, %v, want %q", text, got, err, want)
		}
	}
	if got, _ := loops([]string{"while a; do b; done", "while a; do b; done"}, far()); len(got) != 1 {
		t.Errorf("a text that comes twice: %q", got)
	}
}

func TestVisitsItems(t *testing.T) {
	for loop, want := range map[string]bool{
		"for p in 1; do gh pr view $p; done":                      true,
		"for p in 1; do gh pr view \"${p}\"; done":                true,
		"for p in 1; do gh pr view ${!p}; done":                   true,
		"for p in 1; do gh pr view ${#p}; done":                   true,
		"for p in 1; do gh pr view $px; done":                     false,
		"for p in 1; do gh pr view 1; done":                       false,
		"for p in 1; do gh pr view $p; gh pr view 1; done":        false,
		"for p in 1; do GH_REPO=$p gh pr view 1; done":            true,
		"for p in 1; do gh pr view $(a $p); done":                 true,
		"for p in 1; do gh pr view $(a); done":                    false,
		"for p in 1; do gh pr view 1; b $(a $p); done":            false,
		"for p; do gh pr view $p; done":                           false,
		"while p in 1; do gh pr view $p; done":                    false,
		"for p in 1; do GH_REPO=$(a $p) gh pr view 1; done":       false,
		"for _p2 in 1; do gh pr view $_p2 -R \"a/${_p2}b\"; done": true,
	} {
		if got, err := visitsItems(loop, readsOf(callsOf(t, loop)), far()); got != want || err != nil {
			t.Errorf("%s: %v, %v, want %v", loop, got, err, want)
		}
	}
	if _, err := visitsItems("for "+strings.Repeat("p", 33<<20)+" in 1", nil, far()); err == nil {
		t.Error("a variable too long for a pattern: no error")
	}
}

const (
	anyPR = "Do not poll CI by hand: run `nonslop ci <pr>` with run_in_background: true and wait for its notification." +
		" For a run that has no pull request (the default branch), run `gh run watch <run-id> --exit-status` the same way."
	pr5 = "Do not poll CI by hand: run `nonslop ci 5` with run_in_background: true and wait for its notification."
	// with a repository
	pr5Of  = "Do not poll CI by hand: run `nonslop ci 5` from a checkout of a/b with run_in_background: true and wait for its notification."
	run9Of = "Do not poll CI by hand: run `nonslop ci <pr>` from a checkout of a/b with run_in_background: true and wait for its" +
		" notification. For a run that has no pull request (the default branch), run `gh run watch 9 --exit-status -R a/b` the same way."
	watch9 = "Run `gh run watch 9 --exit-status` with run_in_background: true, not in the foreground. For a pull request," +
		" run `nonslop ci <pr>` that way."
	watchOf = "Run `gh run watch <run-id> --exit-status -R a/b` with run_in_background: true, not in the foreground. For a pull" +
		" request, run `nonslop ci <pr>` from a checkout of a/b that way."
	onlySleep = "A foreground sleep only holds the turn: run it with run_in_background: true, or to wait for CI run" +
		" `nonslop ci <pr>` that way."
)

func TestReason(t *testing.T) {
	for _, c := range []struct{ command, foreground, background string }{
		{"", "", ""},
		{"gh pr checks 5", "", ""},
		{"gh pr checks 5 --watch", pr5, pr5},
		{"gh pr checks 5 --watch=false", "", ""},
		{"gh pr checks 5 --watch=0 --watch", pr5, pr5},
		{"gh pr checks 5 --watch --watch=0", "", ""},
		{"gh pr checks --watch", anyPR, anyPR},
		{"gh pr checks 5 --watch --help", "", ""},
		{"export A=1 GH_REPO=a/b; gh pr checks 5 --watch", pr5Of, pr5Of},
		{"gh run watch 9", watch9, ""},
		{"export GH_REPO=a/b; gh run watch x", watchOf, ""},
		{"gh run watch -R a/b", watchOf, ""},
		{"watch -n 5 gh pr checks 5", pr5, pr5},
		{"watch -- gh pr checks 5", pr5, pr5},
		{"watch -- -n gh pr checks 5", "", ""},
		{"watch", "", ""},
		{"while :; do gh pr checks 5; sleep 1; done", pr5, pr5},
		{"while :; do gh run list; gh run view 9 -R a/b; sleep 1; done", run9Of, run9Of},
		{"while :; do gh run view 9; gh pr view 5; sleep 1; done", pr5, pr5},
		{"while :; do gh pr checks 5; done", "", ""},
		{"while :; do sleep 1; done; gh pr checks 5", "", ""},
		{"bash <<'E'\nwhile :; do gh pr checks 5; sleep 1; done\nE", pr5, pr5},
		{"for p in 1 2; do gh pr view $p; sleep 9; done", "", ""},
		{"for p in 1 2; do gh pr view $p; sleep 9; done; sleep 9", "", ""}, // `for p in 1 2` is another command
		{"for p in 1 2; do gh pr view $p; sleep 9; done; gh pr view 5; sleep 9", pr5, ""},
		{"for p in 1 2; do gh pr view $p; sleep 1; done; gh pr view 5; sleep 9", pr5, ""},
		{"sleep 5", "", ""},
		{"sleep 5.1", onlySleep, ""},
		{"sleep 2; sleep 9", onlySleep, ""},
		{"{ sleep 9; }", onlySleep, ""},
		{"bash -c 'sleep 9'", onlySleep, ""},
		{"sleep 9 && make", "", ""},
		{"sleep inf", "", ""},
		{"sleep inf; gh pr checks 5", pr5, ""},
		{"sleep 9; gh pr checks 5", pr5, ""},
		{"sleep 5; gh pr checks 5", "", ""},
	} {
		for background, want := range map[bool]string{false: c.foreground, true: c.background} {
			if got, err := Reason(c.command, background, far()); got != want || err != nil {
				t.Errorf("%q, background %v:\n got %q, %v\nwant %q", c.command, background, got, err, want)
			}
		}
	}
}

// TestDeadline calls each function that checks the deadline itself after it has passed.
func TestDeadline(t *testing.T) {
	past := time.Now().Add(-time.Second)
	calls := callsOf(t, "gh pr view 5")
	_, reason := Reason("gh pr view 5", false, past)
	_, _, read := commands("gh pr view 5", past)
	_, ask := asked([]*shell.Simple{calls[0].Simple}, past)
	_, find := loops([]string{"a"}, past)
	_, visit := visitsItems("for p in 1", calls, past)
	_, compare := outside(calls, nil, past)
	for name, err := range map[string]error{
		"Reason": reason, "commands": read, "asked": ask, "loops": find, "visitsItems": visit, "outside": compare,
	} {
		if !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s: %v", name, err)
		}
	}
}

// TestDeadlineInside ends the time at many points of a judgement: the answer is the right one or an error.
func TestDeadlineInside(t *testing.T) {
	more := strings.Repeat(" x", 4000)
	for _, c := range []struct {
		command, want string
		background    bool
	}{
		{"while :; do gh pr checks 5" + more + "; sleep 1; done", pr5, true},
		{"for p in 1; do sleep 9; " + strings.Repeat("gh pr view $p;", 1000) + " done", "", false},
		{"for p in 1; do gh pr view $p" + more + "; sleep 9; done; gh pr view 5; sleep 9", pr5, false},
	} {
		start := time.Now()
		if _, err := Reason(c.command, c.background, far()); err != nil {
			t.Fatal(err)
		}
		whole := time.Since(start)
		for part := range time.Duration(200) {
			if got, err := Reason(c.command, c.background, time.Now().Add(whole*part/200)); err == nil && got != c.want {
				t.Fatalf("%.40q with %v of %v: %q, want %q or an error", c.command, whole*part/200, whole, got, c.want)
			}
		}
	}
}

// TestReasonOneMegabyte shows that no input takes Reason long: it is judged, or given up, within 1.5 s of
// the deadline.
func TestReasonOneMegabyte(t *testing.T) {
	const size = 1 << 20
	repeat := func(text string) string { return strings.Repeat(text, size/len(text)) }
	half := func(text string) string { return strings.Repeat(text, size/2/len(text)) }
	for name, command := range map[string]string{
		"words":                 repeat("abcdefg "),
		"reads":                 repeat("gh pr checks 5;"),
		"sleeps":                repeat("sleep 5;"),
		"one read":              "gh pr checks " + repeat("-R "),
		"one api call":          "gh api " + repeat("actions/workflows/"),
		"commits in a path":     "gh api " + repeat("commits/"),
		"one sleep":             "sleep " + repeat("1 "),
		"watches":               repeat("watch gh;"),
		"watches of watches":    repeat("watch "),
		"loops":                 repeat("for x in 1;do gh pr view $x;sleep 9;done;"),
		"nested loops":          half("for x in 1;do ") + "gh pr view $x;sleep 9;" + half("done;"),
		"open loops":            repeat("for "),
		"done":                  repeat("done;"),
		"loops in scripts":      repeat("sh <<E\nwhile a;do gh pr view;done\nE\n"),
		"substitutions":         repeat("$("),
		"reads in one loop":     "for x in 1;do sleep 9;" + repeat("gh pr view $x;") + "done",
		"a long variable":       "for " + half("x") + " in 1;do sleep 9;gh pr view $" + half("x") + ";done",
		"reads of one runner":   "npm " + repeat("exec gh "),
		"sleeps of one runner":  "npm " + repeat("exec sleep "),
		"quotes in one pattern": "gh pr view " + repeat("https://"),
	} {
		start := time.Now()
		_, err := Reason(command, false, start.Add(time.Second/2))
		took := time.Since(start)
		t.Logf("%-24s %v %v", name, took.Round(time.Millisecond), err)
		if took > 2*time.Second || err != nil && !errors.Is(err, shell.ErrOutOfTime) {
			t.Errorf("%s: %v, %v", name, took, err)
		}
	}
}
