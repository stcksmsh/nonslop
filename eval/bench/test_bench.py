"""Unit checks for run.py: python3 eval/bench/test_bench.py. No Docker, no network."""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import probe
import run
import snapshot_check

HERE = Path(__file__).resolve().parent


PRICE = [2.0, 10.0, 0.10, 2.5]


def transcript_line(number, usage, kind="assistant"):
    return json.dumps({"type": kind, "message": {"id": f"msg_{number}", "usage": usage}})


class FakeRunner:
    """Stands in for `slop-code run`: it writes what the real one writes and stops as it does."""

    def __init__(self, costs=(), error=False, tokens=1, reported=True, say="", transcript=(),
                 failure=""):
        self.costs, self.error, self.tokens = costs, error, tokens
        self.reported, self.say, self.limits = reported, say, []
        self.transcript, self.failure = transcript, failure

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
                {"usage": {"cost": cost, "net_tokens": {"input": self.tokens}},
                 "error_message": self.failure}))
            (checkpoint / "agent" / "stdout.jsonl").write_text(
                self.say + ('{"total_cost_usd": 0}' if self.reported else ""))
            for name, lines in self.transcript:
                path = checkpoint / "agent" / "workspace" / "projects" / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(lines) + "\n")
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

    def go(self, runner, arms=("plain",), problems=("p",), cap=None, key=None, session=None):
        def run_pair(arm, problem, directory, limit):
            return run.runner_call(self.out / "work", arm, problem, directory, limit, session)

        with mock.patch.object(run.subprocess, "run", runner), \
                mock.patch.object(sys, "stdout", io.StringIO()) as self.printed:
            return run.run_all(list(arms), list(problems), self.out, cap, session, PRICE,
                               run_pair, key)

    def spent(self, arm="*"):
        return run.spent(self.out, PRICE, arm)

    def refused(self, *arguments):
        with mock.patch.object(sys, "stderr", io.StringIO()) as stderr, self.assertRaises(SystemExit):
            run.main(["--problems", "p", "--out", str(self.out), *arguments])
        return stderr.getvalue()

    def done(self, arm="plain"):
        return (self.out / arm / "p" / "done").exists()

    def test_the_runner_is_given_what_is_left_of_the_arms_share(self):
        runner = FakeRunner([2, 2])
        self.go(runner, ["plain", "nonslop"], ["p", "q"], cap=12)
        self.assertEqual(runner.limits, [6, 6, 2, 2])
        self.assertEqual(self.spent(), 12)

    def test_sessions_that_spend_their_whole_budget_stay_within_the_cap(self):
        runner = FakeRunner([1] * 5)
        self.go(runner, ["plain", "nonslop"], ["p", "q"], cap=7, session=1)
        self.assertEqual(runner.limits, [2.5, 2.5])
        self.assertEqual((self.spent("plain"), self.spent("nonslop")), (3, 3))
        self.assertIn("plain q: not started", self.printed.getvalue())

    def test_a_pair_with_exactly_one_session_budget_left_still_has_a_cap(self):
        runner = FakeRunner([1, 1])
        self.go(runner, cap=1, session=1)
        self.assertGreater(runner.limits[0], 0)
        self.assertEqual(self.spent(), 1)

    def test_an_arm_keeps_its_share_after_another_used_up_its_own(self):
        self.go(FakeRunner([5]), ["plain"], cap=5)
        runner = FakeRunner([1])
        self.go(runner, ["plain", "nonslop"], ["p", "q"], cap=10, session=1)
        self.assertEqual(runner.limits, [4, 3])
        self.assertIn("plain q: not started", self.printed.getvalue())
        self.assertEqual(self.spent("nonslop"), 2)

    def test_earlier_results_of_an_arm_not_named_count_against_the_total(self):
        self.go(FakeRunner([8.5]), ["caveman"])
        runner = FakeRunner([1])
        self.go(runner, ["plain", "nonslop"], cap=10, session=1)
        self.assertEqual(runner.limits, [0.5])
        self.assertIn("nonslop p: not started", self.printed.getvalue())

    def test_a_paid_run_needs_both_caps(self):
        paid = ["--price", "2,10,0.10,2.5"]
        for given in ([], ["--max-cost-usd", "5"], ["--max-session-usd", "1"]):
            with self.subTest(given=given):
                self.assertIn("needs --max-cost-usd and --max-session-usd",
                              self.refused(*paid, *given))

    def test_a_session_budget_above_an_arms_share_is_refused(self):
        self.assertIn("above an arm's share", self.refused(
            "--stub", "--arms", "plain,nonslop", "--max-cost-usd", "5", "--max-session-usd", "3"))

    def test_both_arms_are_given_the_same_session_budget(self):
        configs = []

        def runner(command, **kwargs):
            configs.append(json.loads(Path(command[-1]).read_text()))
            return FakeRunner([1])(command)

        with mock.patch.object(run.subprocess, "run", runner), \
                mock.patch.object(run, "write_model"), mock.patch("stub.Stub") as stub, \
                mock.patch.object(run, "image_commit", return_value="a" * 40), \
                mock.patch.object(run, "entry_of"), mock.patch.object(sys, "stdout", io.StringIO()):
            stub.return_value.__enter__.return_value.url = "http://127.0.0.1:1"
            run.main(["--stub", "--arms", "plain,nonslop", "--problems", "p", "--work",
                      str(self.out / "work"), "--out", str(self.out), "--max-session-usd", "0.5"])
        self.assertEqual([config["agent"]["extra_args"] for config in configs],
                         [["--max-budget-usd", "0.5"]] * 2)

    def test_the_style_only_arm_is_run(self):
        with mock.patch.object(run.subprocess, "run", FakeRunner([1])), \
                mock.patch.object(run, "write_model"), mock.patch("stub.Stub") as stub, \
                mock.patch.object(run, "image_commit", return_value="a" * 40), \
                mock.patch.object(run, "entry_of"), mock.patch.object(sys, "stdout", io.StringIO()):
            stub.return_value.__enter__.return_value.url = "http://127.0.0.1:1"
            run.main(["--stub", "--arms", "style-only", "--problems", "p", "--work",
                      str(self.out / "work"), "--out", str(self.out)])
        self.assertTrue(self.done("style-only"))

    def test_a_session_the_budget_ended_is_failed_and_the_grid_goes_on(self):
        # "completed" is what the runner says when a success came before the budget ran out.
        runner = FakeRunner([1], say='{"type":"result","subtype":"error_max_budget_usd"}')
        failed = self.go(runner, ["plain", "nonslop"], session=1)
        self.assertEqual(failed, [("plain", "p"), ("nonslop", "p")])
        self.assertFalse(self.done())
        self.assertIn("plain p: a session was ended by the session budget", self.printed.getvalue())
        self.assertEqual(self.spent(), 2)

    def test_a_session_the_time_limit_ended_says_so(self):
        runner = FakeRunner([1], error=True,
                            failure="AgentError: Claude Code process timed out after 3600s.")
        self.assertEqual(self.go(runner), [("plain", "p")])
        self.assertIn("ended by the time limit", self.printed.getvalue())
        self.assertNotIn("session budget", self.printed.getvalue())

    def test_a_total_from_before_the_time_limit_does_not_hide_later_work(self):
        runner = FakeRunner(
            [0.5], error=True, say='{"type":"result","total_cost_usd":0.4}',
            failure="AgentError: Claude Code process timed out after 3600s.",
            transcript=[("-workspace/a.jsonl",
                         [transcript_line(1, {"output_tokens": 1_000_000})])])
        self.go(runner)
        self.assertEqual(self.spent(), 10)

    def test_a_cost_without_a_reported_total_comes_from_the_transcripts(self):
        usage = {"input_tokens": 1_000_000, "output_tokens": 1, "cache_read_input_tokens": 1_000_000,
                 "cache_creation_input_tokens": 3_000_000,
                 "cache_creation": {"ephemeral_5m_input_tokens": 2_000_000,
                                    "ephemeral_1h_input_tokens": 1_000_000}}
        final = {**usage, "output_tokens": 1_000_000}
        session = [transcript_line(1, usage), transcript_line(1, final),
                   transcript_line(2, final, kind="user"), '{"type": "assist']
        subagent = [transcript_line(3, {"output_tokens": 100_000})]
        runner = FakeRunner([0.5], error=True, reported=False, transcript=[
            ("-workspace/a.jsonl", session), ("-workspace/a/subagents/b.jsonl", subagent)])
        self.go(runner)
        # input 2, output 10 + 1, cache read 0.1, two 5 minute writes 5, one 1 hour write 4
        self.assertAlmostEqual(self.spent(), 22.1)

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
        runner = FakeRunner([0.5], error=True, reported=False,
                            transcript=[("-workspace/a.jsonl", ['{"type": "user"}'])])
        for _ in range(2):
            with self.assertRaisesRegex(SystemExit, "spend unknown"):
                self.go(runner, ["plain", "nonslop"])
        self.assertEqual(len(runner.limits), 1)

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


STYLE = "**Style**\n- Be terse.\n- Least code.\n"


class StyleOnly(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name)
        self.plugins = self.work / "plugins"
        self.core = self.plugins / "nonslop" / "rules" / "core.md"
        self.core.parent.mkdir(parents=True)

    def printed(self, rules):
        """What the derived plugin's only hook prints, run as Claude Code runs it."""
        self.core.write_text(rules, encoding="utf-8")
        run.add_style_only(self.plugins)
        root = self.plugins / "style-only"
        hooks = json.loads((root / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertEqual(list(hooks), ["SessionStart"])
        [entry] = hooks["SessionStart"]
        [hook] = entry["hooks"]
        return subprocess.run(["bash", "-c", hook["command"]], cwd=self.work, check=True,
                              capture_output=True, text=True, encoding="utf-8",
                              env={"PATH": os.environ["PATH"], "CLAUDE_PLUGIN_ROOT": str(root)}).stdout

    def test_the_plugin_prints_the_style_block_and_holds_nothing_else(self):
        rules = (run.REPO / "plugin" / "rules" / "core.md").read_text(encoding="utf-8")
        start = rules.index("**Style**\n")
        self.assertEqual(self.printed(rules),
                         rules[start:rules.index("**When unsure**\n")].rstrip() + "\n")
        root = self.plugins / "style-only"
        self.assertEqual(
            sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file()),
            [".claude-plugin/plugin.json", "hooks/hooks.json", "style.md"])

    def test_a_style_block_at_the_end_of_the_file_is_whole(self):
        self.assertEqual(self.printed("**Git**\n- x\n\n" + STYLE), STYLE)

    def test_setup_fails_without_a_style_block(self):
        def export(source, ref, target, subdir=""):
            rules = target / "plugin" / "rules"
            rules.mkdir(parents=True)
            (rules / "core.md").write_text("**Git**\n- a **Style** of its own\n")
            shutil.copytree(run.REPO / "plugin" / "hooks", target / "plugin" / "hooks")

        commit = mock.Mock(stdout="a" * 40)
        with mock.patch.object(run, "clone"), mock.patch.object(run, "export", export), \
                mock.patch.object(run.subprocess, "run", return_value=commit), \
                self.assertRaisesRegex(SystemExit, "no \\*\\*Style\\*\\* block"):
            run.setup(self.work / "bench", None)

    def test_the_workspace_is_left_as_for_plain_and_the_plugin_is_passed(self):
        manifest = self.plugins / "style-only" / ".claude-plugin" / "plugin.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("{}")
        script = self.work / "claude-arm"
        script.write_text((HERE / "image" / "claude-arm").read_text()
                          .replace("/opt/plugins", str(self.plugins)))
        claude = self.work / "bin" / "claude"
        claude.parent.mkdir()
        claude.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        claude.chmod(0o755)
        passed = {}
        for arm in ("plain", "style-only"):
            workspace = self.work / arm
            workspace.mkdir()
            passed[arm] = subprocess.run(
                ["bash", script, arm, "--print"], cwd=workspace, check=True, capture_output=True,
                text=True, env={"PATH": f"{claude.parent}:{os.environ['PATH']}"}).stdout.split()
            self.assertEqual(list(workspace.iterdir()), [])
        self.assertEqual(passed["plain"], ["--print"])
        self.assertEqual(passed["style-only"],
                         ["--plugin-dir", str(self.plugins / "style-only"), "--print"])


class Probe(unittest.TestCase):
    def style_only(self, hooks, plugin="style-only"):
        events = [{"subtype": "init", "plugins": [{"name": plugin}]}, {"type": "result"}]
        events += [{"subtype": "hook_response", "hook_event": event, "output": output}
                   for event, output in hooks]
        with tempfile.TemporaryDirectory(dir=HERE) as work, \
                mock.patch.object(probe, "session", return_value=(0, events, "")), \
                mock.patch.object(probe, "Stub"), mock.patch.object(sys, "stdout", io.StringIO()):
            found = probe.probe("image", "style-only", Path(work), True, False)
        return [line.split(": ", 1)[1] for line in found if "session 1" in line]

    def test_style_only_fails_without_the_style_text_or_with_another_hook(self):
        style = ("SessionStart", STYLE)
        self.assertEqual(self.style_only([style]), [])
        self.assertEqual(self.style_only([("SessionStart", "")]),
                         ["its rules were not loaded", "another SessionStart hook ran"])
        self.assertEqual(self.style_only([]), ["its rules were not loaded", "no SessionStart hook ran"])
        for other in ("", "# rules\n" + STYLE):
            self.assertEqual(self.style_only([style, ("SessionStart", other)]),
                             ["another SessionStart hook ran"])
        for event in ("UserPromptSubmit", "PreToolUse", "Stop"):
            self.assertEqual(self.style_only([style, (event, "")]), [f"a {event} hook ran"])
        self.assertEqual(self.style_only([style], plugin="other"), ["plugin not loaded"])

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
