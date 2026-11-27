"""
Tests for run_guard.py: "already ran today", the lock file, and no-internet.
No network, no real processes: process-alive checks and connectivity are faked.

Run from the project folder:
    python -m unittest discover -s tests -t .
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta

import run_guard as guard

NOW = datetime(2026, 10, 8, 10, 30)
OK_LINE = "######## Daily run finished Thu 10/08/2026  9:35:01.12 - all steps OK ########\n"
FAILED_LINE = ("######## Daily run finished Thu 10/08/2026  9:35:01.12 - FAILED: 1 step(s) failed, "
               "search this file for FAILED ########\n")


def alive(*pids):
    return lambda pid: pid in pids


ONLINE = lambda: True
OFFLINE = lambda: False


class GuardTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "logs", "run_2026-10-08.txt")
        self.lock = os.path.join(self.tmp.name, "run_daily.lock")
        os.makedirs(os.path.dirname(self.log))

    def tearDown(self):
        self.tmp.cleanup()

    def write_log(self, *lines):
        with open(self.log, "w", encoding="utf-8") as f:
            f.writelines(lines)

    def write_lock(self, pid, started):
        with open(self.lock, "w", encoding="utf-8") as f:
            json.dump({"pid": pid, "started": started.isoformat(timespec="seconds")}, f)

    def start(self, pid=100, online=ONLINE, is_alive=None):
        return guard.start(pid, self.log, self.lock, NOW, online, is_alive or alive(pid))


class AlreadyRanToday(GuardTestCase):
    def test_no_log_yet_means_run(self):
        self.assertFalse(guard.already_finished_ok(self.log))

    def test_finished_all_steps_ok_means_skip(self):
        self.write_log("######## Daily run started ...\n", OK_LINE)
        code, message = self.start()
        self.assertEqual(code, guard.ALREADY_DONE)
        self.assertIn("already finished all steps OK", message)
        self.assertFalse(os.path.exists(self.lock))           # skipping never takes the lock

    def test_failed_run_is_retried(self):
        self.write_log("######## Daily run started ...\n", FAILED_LINE)
        self.assertEqual(self.start()[0], 0)

    def test_run_cut_off_by_a_crash_is_retried(self):
        self.write_log("######## Daily run started ...\n", "==== main.py - research reports started\n")
        self.assertEqual(self.start()[0], 0)

    def test_ok_after_an_earlier_failure_counts(self):
        self.write_log(FAILED_LINE, OK_LINE)
        self.assertEqual(self.start()[0], guard.ALREADY_DONE)

    def test_log_path_is_per_day(self):
        path = guard.today_log_path("logs", datetime(2026, 10, 8).date())
        self.assertEqual(os.path.basename(path), "run_2026-10-08.txt")


class LockFile(GuardTestCase):
    def test_first_run_takes_the_lock(self):
        code, _ = self.start(pid=100)
        self.assertEqual(code, 0)
        self.assertEqual(guard.read_lock(self.lock)["pid"], 100)

    def test_second_run_while_first_is_alive_is_blocked(self):
        self.start(pid=100)
        code, message = self.start(pid=200, is_alive=alive(100, 200))
        self.assertEqual(code, guard.IN_PROGRESS)
        self.assertIn("pid 100", message)
        self.assertEqual(guard.read_lock(self.lock)["pid"], 100)   # untouched

    def test_lock_from_a_crashed_run_is_cleared(self):
        self.write_lock(pid=100, started=NOW - timedelta(minutes=20))
        code, message = self.start(pid=200, is_alive=alive(200))    # 100 is gone
        self.assertEqual(code, 0)
        self.assertIn("cleared a stale lock", message)
        self.assertEqual(guard.read_lock(self.lock)["pid"], 200)

    def test_very_old_lock_is_cleared_even_if_the_pid_was_reused(self):
        self.write_lock(pid=100, started=NOW - timedelta(hours=5))
        code, _ = self.start(pid=200, is_alive=alive(100, 200))
        self.assertEqual(code, 0)

    def test_unreadable_lock_is_cleared(self):
        with open(self.lock, "w") as f:
            f.write("{half-written")
        self.assertEqual(self.start(pid=200)[0], 0)

    def test_finish_releases_only_our_own_lock(self):
        self.start(pid=100)
        self.assertFalse(guard.release_lock(200, self.lock))
        self.assertTrue(os.path.exists(self.lock))
        self.assertTrue(guard.release_lock(100, self.lock))
        self.assertFalse(os.path.exists(self.lock))

    def test_lock_creation_is_atomic(self):
        # Simulate another run creating the lock between our stale check and our create.
        real_open = os.open

        def racing_open(path, flags, *args):
            if path == self.lock and not os.path.exists(self.lock):
                self.write_lock(pid=300, started=NOW)
            return real_open(path, flags, *args)

        guard.os.open = racing_open
        try:
            got_it, _ = guard.acquire_lock(200, self.lock, NOW, alive(200, 300))
        finally:
            guard.os.open = real_open
        self.assertFalse(got_it)
        self.assertEqual(guard.read_lock(self.lock)["pid"], 300)

    def test_real_process_check(self):
        self.assertTrue(guard.pid_alive(os.getpid()))
        self.assertFalse(guard.pid_alive(0))


class NoInternet(GuardTestCase):
    def test_offline_skips_and_frees_the_lock_for_the_next_trigger(self):
        code, message = self.start(online=OFFLINE)
        self.assertEqual(code, guard.NO_INTERNET)
        self.assertIn("NO INTERNET", message)
        self.assertFalse(os.path.exists(self.lock))
        self.assertEqual(self.start(online=ONLINE)[0], 0)     # next trigger, back online

    def test_saturday_and_sunday_are_skipped_without_taking_the_lock(self):
        for day in (datetime(2026, 11, 14, 9, 30), datetime(2026, 11, 15, 6, 19)):   # Sat, Sun
            code, message = guard.start(100, self.log, self.lock, day, ONLINE, alive(100))
            self.assertEqual(code, guard.WEEKEND, day)
            self.assertIn("no run on weekends", message)
            self.assertFalse(os.path.exists(self.lock))

    def test_weekdays_still_run(self):
        for day in range(9, 14):                                    # Mon 2026-11-09 .. Fri 2026-11-13
            self.assertNotEqual(guard.start(100, self.log, self.lock, datetime(2026, 11, day, 9, 30),
                                            ONLINE, alive(100))[0], guard.WEEKEND)
            guard.release_lock(100, self.lock)

    def test_batch_file_treats_weekend_as_nothing_to_do(self):
        bat = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run_daily.bat")
        with open(bat, encoding="utf-8") as f:
            self.assertIn(f"if %GUARD%=={guard.WEEKEND} exit /b 0", f.read())

    def test_already_done_wins_over_offline(self):
        self.write_log(OK_LINE)
        self.assertEqual(self.start(online=OFFLINE)[0], guard.ALREADY_DONE)

    def test_connectivity_check_tries_each_address(self):
        self.assertFalse(guard.is_online(urls=["https://127.0.0.1:9"], timeout=1))


if __name__ == "__main__":
    unittest.main()
