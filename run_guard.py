"""
Run guard for run_daily.bat — decides whether a daily run should start, and
makes sure two runs never overlap.

Task Scheduler starts run_daily.bat many times a day (9:30, every hour until
4pm, at log on, at unlock) so a missed or failed run gets retried. This script
is what stops those extra starts from doing anything once the day's work is done.

    python run_guard.py start    exit 0  -> go ahead (lock taken)
                                 exit 10 -> today's run already finished "all steps OK"
                                 exit 11 -> another run is in progress right now
                                 exit 12 -> no internet; the next trigger will retry
                                 exit 13 -> Saturday or Sunday: no run (fix plan F2)
    python run_guard.py finish   releases the lock (only if this run holds it)

The lock is a small file, reports/run_daily.lock, holding the process id of the
cmd.exe running run_daily.bat and when it started. A lock is "stale" — left
behind by a crash or power loss — when that process no longer exists, or the
lock is older than LOCK_MAX_AGE (Task Scheduler kills a run after 2 hours
anyway). Stale locks are cleared automatically.
"""

import json
import os
import sys
from datetime import datetime, timedelta

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(_HERE, "reports", "logs")
LOCK_PATH = os.path.join(_HERE, "reports", "run_daily.lock")
LOCK_MAX_AGE = timedelta(hours=3)

ALREADY_DONE, IN_PROGRESS, NO_INTERNET, WEEKEND = 10, 11, 12, 13

# Any answer at all from either of these means we're online.
CONNECTIVITY_URLS = [
    "https://api-fxpractice.oanda.com",
    "https://query1.finance.yahoo.com",
]


def today_log_path(log_dir=LOG_DIR, today=None):
    today = today or datetime.now().date()
    return os.path.join(log_dir, f"run_{today:%Y-%m-%d}.txt")


def already_finished_ok(log_path):
    """True if this log contains a completed run that ended with all steps OK."""
    if not os.path.isfile(log_path):
        return False
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        return any("Daily run finished" in line and "all steps OK" in line for line in f)


def is_online(urls=CONNECTIVITY_URLS, timeout=10):
    for url in urls:
        try:
            requests.head(url, timeout=timeout)
            return True
        except requests.RequestException:
            continue
    return False


def pid_alive(pid):
    """Does a process with this id exist right now? (Windows and others)"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def read_lock(lock_path):
    """The lock's contents, or None if it can't be read (corrupt = treated as stale)."""
    try:
        with open(lock_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return {"pid": int(data["pid"]), "started": datetime.fromisoformat(data["started"]), "raw": data}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def lock_is_stale(lock, now, is_alive=pid_alive):
    return lock is None or now - lock["started"] > LOCK_MAX_AGE or not is_alive(lock["pid"])


def acquire_lock(pid, lock_path=LOCK_PATH, now=None, is_alive=pid_alive):
    """
    Returns (True, message) if the lock is now ours, (False, message) if a live
    run holds it. Creation is atomic (O_EXCL), so two runs starting at the same
    instant can't both get it.
    """
    now = now or datetime.now()
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    message = ""
    if os.path.exists(lock_path):
        lock = read_lock(lock_path)
        if not lock_is_stale(lock, now, is_alive):
            return False, (f"another run is in progress (pid {lock['pid']}, "
                           f"started {lock['started']:%H:%M})")
        what = "unreadable" if lock is None else f"pid {lock['pid']}, started {lock['started']:%Y-%m-%d %H:%M}"
        # Re-check right before deleting, so we never remove a lock someone else just took.
        if read_lock(lock_path) == lock or lock is None:
            try:
                os.remove(lock_path)
            except FileNotFoundError:
                pass
        message = f"cleared a stale lock left by a crashed run ({what}); "
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False, "another run took the lock at the same moment"
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "started": now.isoformat(timespec="seconds")}, f)
    return True, message + "lock taken"


def release_lock(pid, lock_path=LOCK_PATH):
    """Removes the lock only if it belongs to `pid`. Returns True if removed."""
    lock = read_lock(lock_path)
    if lock is not None and lock["pid"] == pid:
        os.remove(lock_path)
        return True
    return False


def start(pid, log_path, lock_path=LOCK_PATH, now=None, online=is_online, is_alive=pid_alive):
    """The whole 'should this run go ahead?' decision. Returns (exit_code, message)."""
    now = now or datetime.now()
    # Markets are closed: weekend runs only logged stale rows (project map M6).
    if now.weekday() >= 5:
        return WEEKEND, f"{now:%A} - no run on weekends"
    if already_finished_ok(log_path):
        return ALREADY_DONE, "today's run already finished all steps OK - nothing to do"
    got_it, message = acquire_lock(pid, lock_path, now, is_alive)
    if not got_it:
        return IN_PROGRESS, message
    if not online():
        release_lock(pid, lock_path)
        return NO_INTERNET, "NO INTERNET - skipping this run; the next scheduled trigger will retry"
    return 0, message


def note(log_path, message):
    """
    Prints the message and appends it to today's run log. run_daily.bat calls
    this script WITHOUT redirecting to the log: while another run is writing
    the log, Windows refuses a second redirect and the guard would never run.
    If the log is busy (exactly that case), the line is only printed.
    """
    line = f"[run_guard {datetime.now():%H:%M:%S}] {message}"
    print(line)
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("start", "finish"):
        print(__doc__)
        sys.exit(2)
    pid = os.getppid()   # the cmd.exe running run_daily.bat — lives exactly as long as the run
    log_path = today_log_path()
    if sys.argv[1] == "start":
        code, message = start(pid, log_path)
        note(log_path, message)
        sys.exit(code)
    released = release_lock(pid)
    note(log_path, "lock released" if released else "no lock of ours to release")


if __name__ == "__main__":
    main()
