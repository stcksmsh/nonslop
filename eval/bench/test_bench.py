"""Unit checks for run.py: python3 eval/bench/test_bench.py. No Docker, no network."""

import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import probe
import run
import snapshot_check

HERE = Path(__file__).resolve().parent


class FakeRunner:
    """Stands in for `slop-code run`: it writes what the real one writes and stops as it does."""

    def __init__(self, costs=(), error=False, tokens=1, reported=True, say=""):
        self.costs, self.error, self.tokens = costs, error, tokens
        self.reported, self.say, self.limits = reported, say, []

    def __call__(self, command, **kwargs):
        config = json.loads(Path(command[-1]).read_text())
        limit = config["agent"]["cost_limits"]["net_cost_limit"]
        self.limits.append(limit)
        problem = Path(config["save_dir"]) / config["save_template"] / config["problems"][0]
        total, state, statuses = 0, "completed", ["skipped"] * len(self.costs)
        for index, cost in enumerate(self.costs):
            checkpoint = problem / f"checkpoint_{index + 1}"
            (checkpoint / "agent").mkdir(parents=True)
            (checkpoint / "inference_result.json").write_text(json.dumps(
                {"usage": {"cost": cost, "net_tokens": {"input": self.tokens}}}))
            (checkpoint / "agent" / "stdout.jsonl").write_text(
                self.say + ('{"total_cost_usd": 0}' if self.reported else ""))
            total += cost
            statuses[index] = "error" if self.error else "ran"
            if self.error:
                state = "error"
                break
            # The real runner reports the limit after the last checkpoint too.
            if limit and total >= limit:
                state = "hit_rate_limited"
                break
        lines = [f"    checkpoint_{number}: {status}" for number, status in enumerate(statuses, 1)]
        (problem / "run_info.yaml").write_text(
            "\n".join(["summary:", "  checkpoints:", *lines, f"  state: {state}", ""]))
        return mock.Mock(returncode=0)


class Runs(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)

    def go(self, runner, arms=("plain",), problems=("p",), cap=None, key=None):
        def run_pair(arm, problem, directory, remaining):
            return run.runner_call(self.out / "work", arm, problem, directory, remaining)

        with mock.patch.object(run.subprocess, "run", runner):
            return run.run_all(list(arms), list(problems), self.out, cap, run_pair, key)

    def done(self, arm="plain"):
        return (self.out / arm / "p" / "done").exists()

    def test_the_runner_is_given_what_is_left_of_the_cap(self):
        runner = FakeRunner([2, 2])
        self.go(runner, ["plain", "nonslop", "caveman"], ["p", "q"], cap=5)
        self.assertEqual(runner.limits, [5, 1])
        self.assertEqual(run.spent(self.out), 6)

    def test_a_problem_the_cap_cut_short_is_not_finished(self):
        self.go(FakeRunner([2, 2]), cap=2)
        self.assertFalse(self.done())

    def test_a_cap_crossed_by_the_last_checkpoint_leaves_the_problem_finished(self):
        self.go(FakeRunner([2, 2]), cap=3)
        self.assertTrue(self.done())

    def test_finished_pairs_are_not_run_again_and_their_cost_counts(self):
        self.go(FakeRunner([3]))
        runner = FakeRunner([3])
        self.go(runner, ["plain", "nonslop"], cap=3)
        self.assertEqual(runner.limits, [])

    def test_a_limit_hit_is_not_done_and_the_rest_still_run(self):
        failed = self.go(FakeRunner([1], error=True), ["plain", "nonslop"])
        self.assertEqual(failed, [("plain", "p"), ("nonslop", "p")])
        self.assertFalse(self.done())

    def test_an_error_with_no_answer_from_the_model_stops_the_grid(self):
        runner = FakeRunner([0], error=True, tokens=0)
        with self.assertRaisesRegex(SystemExit, "bad key or outage"):
            self.go(runner, ["plain", "nonslop"])
        self.assertEqual(len(runner.limits), 1)
        self.assertFalse(self.done())

    def test_unknown_spend_stops_the_grid_and_stays_stopped(self):
        runner = FakeRunner([0], error=True, reported=False)
        for _ in range(2):
            with self.assertRaisesRegex(SystemExit, "spend unknown"):
                self.go(runner, ["plain", "nonslop"])
        self.assertEqual(len(runner.limits), 1)

    def test_token_cost_without_a_total_from_claude_code_counts(self):
        self.go(FakeRunner([2], error=True, reported=False))
        self.assertEqual(run.spent(self.out), 2)

    def test_the_key_in_a_result_fails_without_being_printed(self):
        with self.assertRaises(SystemExit) as caught:
            self.go(FakeRunner([1], say="sk-secret-value "), key="sk-secret-value")
        self.assertIn("stdout.jsonl", str(caught.exception))
        self.assertNotIn("sk-secret-value", str(caught.exception))

    def test_results_of_another_commit_are_refused(self):
        self.go(FakeRunner([1]))
        (self.out / "plain" / "p" / "nonslop_commit").write_text("a" * 40 + "\n")
        run.check_commit(self.out, "a" * 40)
        with self.assertRaisesRegex(SystemExit, "another --out"):
            run.check_commit(self.out, "b" * 40)

    def test_a_paid_run_needs_an_explicit_results_directory(self):
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit):
            run.main(["--problems", "p"])
        self.assertIn("pass --out", stderr.getvalue())


class Snapshots(unittest.TestCase):
    def test_a_setup_file_in_a_snapshot_fails(self):
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            snapshot = Path(directory) / "plain/p/attempt-1/p/checkpoint_1/snapshot"
            snapshot.mkdir(parents=True)
            with mock.patch.object(sys, "stdout", io.StringIO()):
                snapshot_check.main(Path(directory))
            (snapshot / "HANDOVER.md").write_text("notes")
            with self.assertRaisesRegex(SystemExit, "holds HANDOVER.md"):
                snapshot_check.main(Path(directory))


def unignored(environment):
    """Setup files the runner would copy into a snapshot, and so into the quality score."""
    globs = environment["snapshot"]["ignore_globs"]
    return [name for name in snapshot_check.SETUP_FILES if not {name, f"{name}/*"} & set(globs)]


class Environment(unittest.TestCase):
    def test_every_setup_file_is_left_out_of_snapshots(self):
        environment = json.loads((HERE / "environment.json").read_text())
        self.assertEqual(unignored(environment), [])
        environment["snapshot"]["ignore_globs"].remove("HANDOVER.md")
        self.assertEqual(unignored(environment), ["HANDOVER.md"])


class RulesOnly(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(directory.cleanup)
        self.plugins = Path(directory.name)
        shutil.copytree(run.REPO / "plugin" / "hooks", self.plugins / "nonslop" / "hooks")

    def commands(self, plugin):
        hooks = json.loads((self.plugins / plugin / "hooks" / "hooks.json").read_text())["hooks"]
        return [(event, hook["command"].split("/scripts/")[-1])
                for event, entries in hooks.items() for entry in entries for hook in entry["hooks"]]

    def test_only_the_hooks_that_inject_the_rules_stay(self):
        before = self.commands("nonslop")
        run.add_rules_only(self.plugins)
        self.assertEqual(self.commands("rules-only"), [
            ("SessionStart", "session_start.py"), ("SubagentStart", "session_start.py --subagent")])
        self.assertEqual(self.commands("nonslop"), before)

    def test_another_hook_beside_session_start_is_dropped(self):
        hook = {"command": "python3 x/scripts/session_start.py"}
        other = {"command": "python3 x/scripts/guard.py"}
        derived = run.rules_only({"hooks": {"SessionStart": [{"hooks": [hook, other]}],
                                            "NewEvent": [{"hooks": [hook]}]}})
        self.assertEqual(derived, {"hooks": {"SessionStart": [{"hooks": [hook]}]}})

    def test_setup_fails_when_no_session_start_entry_is_left(self):
        hooks = {"SessionStart": [{"hooks": [{"command": "python3 x/scripts/renamed.py"}]}]}
        with self.assertRaisesRegex(SystemExit, "would be plain"):
            run.rules_only({"hooks": hooks})


class Probe(unittest.TestCase):
    def test_a_tool_or_finish_hook_in_rules_only_fails(self):
        for event in ("PreToolUse", "PostToolUse", "Stop"):
            events = [{"subtype": "init", "plugins": [{"name": "nonslop"}]}, {"type": "result"}]
            events += [{"subtype": "hook_response", "hook_event": name, "output": "# nonslop"}
                       for name in ("SessionStart", event)]
            with self.subTest(event=event), tempfile.TemporaryDirectory(dir=HERE) as work, \
                    mock.patch.object(probe, "session", return_value=(0, events, "")), \
                    mock.patch.object(probe, "Stub"), mock.patch.object(sys, "stdout", io.StringIO()):
                found = probe.probe("image", "rules-only", Path(work), True, False)
                self.assertEqual(found, [f"rules-only session {n}: a {event} hook ran" for n in (1, 2)])


class Arms(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(directory.cleanup)
        self.arms = Path(directory.name) / "arms"
        shutil.copytree(HERE / "arms", self.arms)

    def change(self, arm, key, value, inside="agent"):
        config = run.load_arm(arm, self.arms)
        (config[inside] if inside else config)[key] = value
        (self.arms / f"{arm}.json").write_text(json.dumps(config))
        return run.check(self.arms)

    def test_shipped_arms_pass(self):
        self.assertEqual(run.check(self.arms), [])

    def test_retries_are_refused_even_when_every_arm_has_them(self):
        for arm in run.ARMS:
            found = self.change(arm, "cost_limits", {"net_cost_limit": 0})
        self.assertIn("max_retries must be 0", found[0])

    def test_missing_arm(self):
        (self.arms / "caveman.json").unlink()
        self.assertIn("caveman: missing", run.check(self.arms)[0])

    def test_missing_or_unfair_rules_only_arm(self):
        self.assertIn("rules-only differs from plain in: timeout",
                      self.change("rules-only", "timeout", 1))
        (self.arms / "rules-only.json").unlink()
        self.assertIn("rules-only: missing", run.check(self.arms)[0])

    def test_unfair_arms(self):
        for key, value, inside in [
            ("name", "other", "model"), ("thinking", "low", None), ("prompt", "x", None),
            ("disallowed_tools", [], "agent"), ("timeout", 1, "agent"),
            ("cost_limits", {}, "agent"), ("version", "0", "agent"),
        ]:
            with self.subTest(key=key):
                self.assertTrue(self.change("ponytail", key, value, inside))
                shutil.copy(HERE / "arms" / "ponytail.json", self.arms)

    def test_a_file_naming_the_benchmark_is_refused(self):
        (self.arms / "note.md").write_text("You are on SlopCodeBench.")
        self.assertTrue(run.mentions(self.arms))


if __name__ == "__main__":
    unittest.main()
