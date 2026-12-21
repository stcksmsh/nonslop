"""Unit checks for run.py: python3 eval/bench/test_bench.py. No Docker, no network."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

import run

HERE = Path(__file__).resolve().parent


class CostCap(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name)
        self.calls = []

    def runner(self, costs):
        """A runner that records fake checkpoint costs and, like the real one, stops at its cap."""
        def run_pair(arm, problem, directory, remaining):
            self.calls.append((arm, problem, remaining))
            total = 0
            for number, cost in enumerate(costs, 1):
                checkpoint = directory / "attempt-1" / f"checkpoint_{number}"
                checkpoint.mkdir(parents=True)
                (checkpoint / "inference_result.json").write_text(
                    json.dumps({"usage": {"cost": cost}}))
                total += cost
                if remaining and total >= remaining and number < len(costs):
                    return None
            return True
        return run_pair

    def test_no_new_checkpoint_once_the_cap_is_reached(self):
        run.run_all(["plain", "nonslop", "caveman"], ["p", "q"], self.out, 5, self.runner([2, 2]))
        self.assertEqual(self.calls, [("plain", "p", 5), ("nonslop", "p", 1)])
        self.assertEqual(run.spent(self.out), 6)

    def test_a_problem_the_cap_cut_short_runs_again_under_a_higher_cap(self):
        run.run_all(["plain"], ["p"], self.out, 2, self.runner([2, 2]))
        self.assertFalse((self.out / "plain" / "p" / "done").exists())

    def test_finished_pairs_are_not_run_again_and_their_cost_counts(self):
        run.run_all(["plain"], ["p"], self.out, None, self.runner([3]))
        run.run_all(["plain", "nonslop"], ["p"], self.out, 3, self.runner([3]))
        self.assertEqual(self.calls, [("plain", "p", 0)])

    def test_a_pair_without_a_result_is_reported_and_the_rest_still_run(self):
        failed = run.run_all(["plain", "nonslop"], ["p"], self.out, None,
                             lambda arm, *_: arm != "plain")
        self.assertEqual(failed, [("plain", "p")])
        self.assertTrue((self.out / "nonslop" / "p" / "done").exists())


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

    def test_missing_arm(self):
        (self.arms / "caveman.json").unlink()
        self.assertIn("caveman: missing", run.check(self.arms)[0])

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
