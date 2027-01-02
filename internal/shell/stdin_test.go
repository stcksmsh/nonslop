package shell

import "testing"

func TestCatWaits(t *testing.T) {
	for want, commands := range map[bool][]string{
		true: {"cat", "cat -", "cat -nA", "cat --number > f", "/bin/cat", "A=1 cat", "cat | a", "a && cat", "a\ncat", "cat; a", "a & cat", "(a); cat",
			"{ a; }; cat", "if a; then b; fi; cat", "for x in a; do b; done; cat", "[[ a && b ]]; cat", "a <<E\nb\nE\ncat", "a <<'E'; cat\nb\nE",
			"function f { a; }; cat", "exec > f; cat"},
		false: {"", "a", "cat f", "cat -n f", "cat -1", "cat --help", "cat < f", "cat <<< a", "a | cat", "a |\ncat", "a |& cat", "cat <<E\na\nE", "cat <<E",
			"cat &", "a && cat &", "(cat)", "{ cat; }", "if cat; then a; fi", "echo $(cat)", "sh -c cat", "exec < f; cat", "cat() { a; }; cat",
			"function cat { a; }; cat", "coproc cat", "case a in b) cat;; esac", "echo $'a'; cat", "a <<'E F'\nb\nE F\ncat",
			"echo $(a <<E\nb\nE\n); cat", "[[ a || cat ]]"},
	} {
		for _, command := range commands {
			if got := CatWaits(command); got != want {
				t.Errorf("CatWaits(%q) = %v", command, got)
			}
		}
	}
}
