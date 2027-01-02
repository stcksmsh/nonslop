package shell

import (
	"errors"
	"maps"
	"os"
	"slices"
	"strings"
	"testing"
	"time"
)

// showPlaces writes places on one line: the folder, with `?` and the tail behind it when it is Unknown.
func showPlaces(places []Place) string {
	var out []string
	for _, place := range places {
		text := place.Folder
		if place.Unknown {
			text += "?" + place.Tail
		}
		out = append(out, text)
	}
	return strings.Join(out, " ")
}

// tree makes the folders and links that the walks below go through, and is their home too.
func tree(t *testing.T) string {
	t.Helper()
	t.Setenv("HOME", "/home")
	t.Setenv("CDPATH", "")
	start := t.TempDir()
	for _, folder := range []string{"a/b", "b", "it's"} {
		if err := os.MkdirAll(start+"/"+folder, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := errors.Join(os.Mkdir(start+"/locked", 0), os.WriteFile(start+"/file", nil, 0o600), os.Symlink("a", start+"/link")); err != nil {
		t.Fatal(err)
	}
	return start
}

// walked returns the places of each part that command has in start, `.` for start itself.
func walked(t *testing.T, command, start string) string {
	t.Helper()
	long := strings.Repeat("n", 300) // no file system has a name of this length
	command = strings.NewReplacer("START", start, "LONG", long).Replace(command)
	found, err := Commands(command, later())
	if err != nil {
		t.Fatal(command, err)
	}
	walk, err := Follow(command, start, found.Simples, later())
	if err != nil {
		t.Fatal(command, err)
	}
	var out []string
	for i := range found.Simples {
		out = append(out, showPlaces(walk.Of(i)))
	}
	return strings.NewReplacer(start+"/", "", start, ".", long, "LONG").Replace(strings.Join(out, " | "))
}

func TestWalk(t *testing.T) {
	start := tree(t)
	for command, want := range map[string]string{
		"":  "",
		"x": ".",
		// the chain
		"cd a && x":                 ". | a",
		"cd a && cd b && x":         ". | a | a/b",
		"cd a && cd ../b && x":      ". | a | b",
		"cd a && x && y; z":         ". | a | a | . a",
		"cd a && x > f && y":        ". | a | a",
		"cd a && >f x":              ". | . a",
		"cd a && git -C b c && x":   ". | a | a",
		"cd a && git switch b && x": ". | a | a",
		"cd START/a && x":           ". | a",
		"cd START/a/ && x":          ". | a",
		"cd a/../b && x":            ". | b",
		"cd \"it's\" && x":          ". | it's",
		"pushd a && x":              ". | a",
		"cd a && x && x":            ". | . a | . a",
		"cd a && x && x && x":       ". | . a | . a | . a",
		"cd a && x; x":              ". | . a | . a",
		"cd a && command && x":      ". | . a | . a",
		"cd a && builtin && x":      ". | . a | . a",
		"cd a && exec b && x":       ". | . a | . a",
		"cd a -P && x":              ". | . a",
		"/bin/cd a && cd b && x":    ". | . | b",
		"cd gone && x":              ". | . gone",
		// a folder that cannot be looked at, with an error other than that it is not there, ends the chain too
		"cd LONG && x":                   ". | . LONG",
		"cd LONG && cd a; x":             ". | . LONG LONG/a | . LONG LONG/a",
		"cd LONG; cd START/b && x":       ". | . LONG b | . LONG b",
		"cd locked && cd none; x":        ". | locked | . locked locked/none", // for root it is only not there
		"cd file && x":                   ". | . file",
		"cd link && x":                   ". | . link",
		"cd link/b && x":                 ". | . link/b",
		"cd -P a && x":                   ". | . a",
		"cd a && git --git-dir=c d && x": ". | . a | . a",
		"cd a && git -c b=c d && x":      ". | . a | . a",
		"cd a && git c -d && x":          ". | a | a",
		"cd a && env -C b x && y":        ". | . a | . a",
		"cd a && sudo x && y":            ". | . a | . a",
		"cd a && A=b x && y":             ". | . a | . a",
		"cd a && $x y && z":              ". | . a | . a",
		"cd a && `x` y && z":             ". | . a | . a | . a",
		"cd a && '`x`' && z":             ". | . a | . a", // one part, whose first word holds the backtick
		"cd a && '$x' && z":              ". | . a | . a",
		"cd a && if x; then y; fi":       ". | . a | . a | . a",
		"cd a && ! x && y":               ". | . a | . a",
		"cd a && ( x ) && y":             ". | . a | . a",
		"cd a && export A=b && x":        ". | a | . a",
		"cd a && . b && x":               ". | a | . a",
		"cd a && eval b && x":            ". | a | . a | . a",
		"cd a && /bin/x && y":            ". | a | a",
		"cd a && /bin/cd b && x":         ". | a | a", // not the builtin
		"cd a && x $(y) && z":            ". | a | a | . a",
		"cd a && bash -c 'cd b; x' && y": ". | a | a | . a a/b | . a a/b",
		// no chain: whether the cd ran is not known
		"cd a; x":                      ". | . a",
		"cd a || x":                    ". | . a",
		"cd a | x":                     ". | . a",
		"cd a & x":                     ". | . a",
		"cd a\nx":                      ". | . a",
		"(cd a); x":                    ". a | . a",
		"x; cd a":                      ". | . a",
		"if x; then cd a; fi; y":       ". a | . a | . a | . a",
		"for x in a; do cd b; done; y": ". b | . b | . b | . b",
		"cd a; cd b; x":                ". | . a a/b | . a a/b",
		"cd a; cd ..; x":               ". | . a | . a",
		"pushd a; popd; x":             ". | . a | . a",
		"bash -c 'cd a; x'":            ". | . a | . a",
		"env -C a x; cd b; y":          ". b | . b | . b",
		"builtin cd a; x":              ". a | . a",
		"cd a; cd ~/c; x":              ". | . a /home/c | . a /home/c",
		"cd a; cd $HOME/c; x":          ". | . a /home/c | . a /home/c",
		"cd a; cd /c; x":               ". | . a /c | . a /c",
		"cd ../..; x":                  ". | . START/../..",
		// a move that leads nowhere that can be told
		"cd; x": ".| .", "cd -; x": ".| .", "cd - a; x": ".| .", "cd a b; x": ".| .", "cd +1; x": ".| .", "cd *; x": ".| .", "cd 'a?'; x": ".| .", "cd '[a]'; x": ".| .",
		"cd ~u; x": ".| .", "cd ~-; x": ".| .", "cd -- a; x": ". | . a", "cd -P a; x": ". | . a", "echo a; x": ".| .",
		// an unknown folder
		"cd \"$D\"; x":     ". | . .?.",
		"cd \"$D\" && x":   ". | . .?.",
		"cd \"$(pwd)\"; x": ". | . .? | . .?", "cd \"$D/b/c\"; x": ". | . .?b/c",
		"cd \"${D:-/x}/scripts\"; x":   ". | . .?scripts",
		"cd \"${D}x/scripts\"; x":      ". | . .?scripts",
		"y; cd \"$D\"; cd b/../c; x":   ". | . .?. | . .?. c?c | . .?. c?c", // y runs before the variable
		"cd \"$D/b\"; cd \"$D/b\"; x":  ". .?b | . .?b | . .?b",
		"cd \"$D\"; cd \"START/a\"; x": ". | . .?. a | . .?. a",
		"cd a; cd \"$D\"; cd \"$E/c\"": ". | . a a?. | . a a?. a?c",
	} {
		want = strings.ReplaceAll(strings.ReplaceAll(want, ".| .", ". | ."), "START/../..", parent(parent(start)))
		if got := walked(t, command, start); got != want {
			t.Errorf("%q:\n got %s\nwant %s", command, got, want)
		}
	}
}

func parent(path string) string { return path[:strings.LastIndex(path, "/")] }

// An inherited CDPATH sends a relative cd elsewhere, but none that starts with a dot or the root.
func TestWalkWithCdpath(t *testing.T) {
	start := tree(t)
	t.Setenv("CDPATH", "/c")
	for command, want := range map[string]string{
		"cd a && x": ". | . a", "cd a/b && x": ". | . a/b", "cd ./a && x": ". | a", "cd START/a && x": ". | a", "cd a/b; cd ../../b && x": ". | . a/b b | . a/b b",
		"cd ./a && cd ../b && x": ". | a | b", "cd .. && x": ". | " + parent(start),
	} {
		if got := walked(t, command, start); got != want {
			t.Errorf("%q: got %s, want %s", command, got, want)
		}
	}
}

func TestFolders(t *testing.T) {
	walk := Walk{Places: []Place{{Folder: "/a"}, {Folder: "/a", Unknown: true}, {Folder: "/b"}, {Folder: "/a", Unknown: true, Tail: "c"}}}
	if got := walk.Folders(); !slices.Equal(got, []string{"/a", "/b"}) {
		t.Errorf("got %q", got)
	}
	walk.known = []*Place{nil, {Folder: "/b"}, {Folder: "/c"}, {Folder: "/c"}}
	if got := walk.Folders(); !slices.Equal(got, []string{"/a", "/b", "/c"}) {
		t.Errorf("with the places of a chain: got %q", got)
	}
}

// Two moves that only differ in where a word ends, or in what stands behind `>`, are two moves.
func TestKey(t *testing.T) {
	keys := map[string]string{}
	for _, command := range []string{"a b", "'a b'", "ab", "a >b", "a <b", "A=b a", "a A b", "a", "a b c", "a 'b c'", "a >b >c", "a >b c", "A=c a", "B=b a"} {
		parts, _ := Parse(Word{Text: command}, true)
		key := parts[0].key()
		if other, met := keys[key]; met {
			t.Errorf("%q and %q have the key %q", command, other, key)
		}
		keys[key] = command
	}
}

func TestLost(t *testing.T) {
	for command, want := range map[string]bool{
		"": false, "ls; cat a": false, "cd a": false, "pushd a": false, "cd \"$D\"": false, "echo cd -": false,
		"cd -": true, "cd": true, "cd ~-": true, "ls; popd": true, "pushd": true, "cd ~no.such.user/x": true, "cd a; cd b; cd -; ls": true,
	} {
		found, err := Commands(command, time.Now().Add(time.Minute))
		if got := Lost(found.Simples); got != want || err != nil {
			t.Errorf("%q: %v, %v", command, got, err)
		}
	}
}

func TestExpansionEnd(t *testing.T) {
	for word, want := range map[string]string{
		"": "", "a/b": "a/b", "$D/a": "/a", "${D}/a": "/a", "${D:-/x/y}/a": "/a", "${D:-${E:-/x}/y}/a": "/a", "$(pwd)/a": "/a", "$(a (b) c)/d": "/d",
		"$D/$E/a": "/a", "$D_é1-/a": "-/a", "$D²/a": "/a", "$?/a": "/a", "$": "", "a$": "", "${D/a": "", "$(a/b": "", "${": "", "$é/a": "/a", "$€/a": "/a", "${}/a": "/a",
	} {
		if got := word[expansionEnd(word):]; got != want {
			t.Errorf("%q: %q is behind the expansion, want %q", word, got, want)
		}
	}
}

func TestTooLong(t *testing.T) {
	for command, want := range map[string]bool{
		"": false, strings.Repeat("a", maxTracked): false, strings.Repeat("a", maxTracked+1): true,
		strings.Repeat("é", maxTracked): false, strings.Repeat("é", maxTracked+1): true, strings.Repeat("\xff", maxTracked+1): true,
	} {
		if got := TooLong(command); got != want {
			t.Errorf("%d bytes: %v", len(command), got)
		}
	}
}

// A command that is too long is judged where it starts, and only there.
func TestLongCommandIsNotFollowed(t *testing.T) {
	start := tree(t)
	longest := "cd a; x " + strings.Repeat("b", maxTracked-8)
	if got := walked(t, longest, start); got != ". | . a" {
		t.Errorf("%d characters: %s", len(longest), got)
	}
	if got := walked(t, longest+"b", start); got != ". | ." {
		t.Errorf("%d characters: %s", len(longest)+1, got)
	}
}

// Each step of the walk gives up past the deadline, and does not return a walk that it did not finish.
func TestWalkPastTheDeadline(t *testing.T) {
	start := tree(t)
	passed := time.Now().Add(-time.Second)
	parts, _ := Parse(Word{Text: "cd a && x"}, true)
	_, follow := Follow("cd a && x", start, parts, passed)
	_, _, places := places(start, parts, passed)
	_, chained := chained("cd a && x", start, passed)
	for step, err := range maps.All(map[string]error{"Follow": follow, "places": places, "chained": chained}) {
		if !errors.Is(err, ErrOutOfTime) {
			t.Errorf("%s past the deadline: %v", step, err)
		}
	}
}

func TestChainPastTheDeadline(t *testing.T) {
	start := tree(t)
	parts, _ := Parse(Word{Text: "cd a && x"}, true)
	// a deadline that passes after the places are found, while the long chain is read
	long := "cd a" + strings.Repeat(" && x", 3000)
	if _, err := Follow(long, start, parts, time.Now().Add(100*time.Microsecond)); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("a long chain: %v", err)
	}
	if _, err := chained("if x", start, time.Now().Add(-time.Second)); !errors.Is(err, ErrOutOfTime) {
		t.Errorf("past the deadline: %v", err)
	}
	if got, err := chained("x && y && x && x", start, later()); err != nil || len(got) != 2 || got[parts[1].key()] != nil {
		t.Errorf("a part that is in the chain three times has the place %v, %v", got, err)
	}
}

// 2,000 parts with a cd between each are as many places for each part: to follow them must stay quick.
func TestWalkOfManyMoves(t *testing.T) {
	start := tree(t)
	command := strings.Repeat("cd a;x;", 2000)
	found, err := Commands(command, later())
	if err != nil {
		t.Fatal(err)
	}
	begun := time.Now()
	walk, err := Follow(command, start, found.Simples, later())
	if err != nil || len(walk.Places) != 2001 {
		t.Fatalf("%d places, %v", len(walk.Places), err)
	}
	for i := range found.Simples {
		if got := len(walk.Of(i)); got != 2001 {
			t.Fatalf("part %d has %d places", i, got)
		}
	}
	if took := time.Since(begun); took > 5*time.Second {
		t.Errorf("took %v", took)
	}
}
