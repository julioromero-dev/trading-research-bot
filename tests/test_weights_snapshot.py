"""
Tests for fix plan F3 (2026-11-15): bias_weights.json is untracked in git and
train.py saves a dated copy in reports/weights_history/ instead.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import os
import subprocess
import tempfile
import unittest
from datetime import date

from pipeline import self_trainer as st

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(path):
    with open(path, "rb") as f:
        return f.read()


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.weights = os.path.join(self.tmp.name, "bias_weights.json")
        self.history = os.path.join(self.tmp.name, "reports", "weights_history")
        with open(self.weights, "w") as f:
            f.write('{"signal_weights": {}, "last_trained": "x"}')

    def tearDown(self):
        self.tmp.cleanup()

    def snap(self, day):
        return st.snapshot_weights(day, self.weights, self.history)

    def test_copy_is_dated_and_identical(self):
        path = self.snap(date(2026, 11, 16))
        self.assertEqual(os.path.basename(path), "bias_weights_2026-11-16.json")
        self.assertEqual(read(path), read(self.weights))

    def test_one_file_per_day_and_old_days_are_kept(self):
        self.snap(date(2026, 11, 16))
        self.snap(date(2026, 11, 16))                 # a retry run the same day
        self.snap(date(2026, 11, 17))
        self.assertEqual(sorted(os.listdir(self.history)),
                         ["bias_weights_2026-11-16.json", "bias_weights_2026-11-17.json"])

    def test_original_is_not_changed(self):
        before = read(self.weights)
        self.snap(date(2026, 11, 16))
        self.assertEqual(read(self.weights), before)

    def test_no_weights_file_means_no_copy(self):
        os.remove(self.weights)
        self.assertIsNone(self.snap(date(2026, 11, 16)))

    def test_history_lives_under_reports(self):
        self.assertEqual(os.path.relpath(st.WEIGHTS_HISTORY_DIR, ROOT),
                         os.path.join("reports", "weights_history"))


class NotTrackedInGit(unittest.TestCase):
    def test_bias_weights_is_ignored_and_untracked(self):
        def git(*args):
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
        if git("rev-parse", "--is-inside-work-tree").returncode != 0:
            self.skipTest("not a git checkout")
        self.assertEqual(git("ls-files", "bias_weights.json").stdout.strip(), "")
        self.assertEqual(git("check-ignore", "bias_weights.json").returncode, 0)


if __name__ == "__main__":
    unittest.main()
