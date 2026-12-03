"""Linux per-run subreaper. No app imports, database credentials, or queue logic.

setsid/double-fork do not escape ancestry. Reap adopted children before issuing a
completion receipt. Missing receipt, escaped sessions or residual descendants
are uncertainty, even if the original make process returned zero.
"""
import argparse
import ctypes
import json
import os
from pathlib import Path
import signal
import subprocess
import time


def children(pid):
    result = set()
    for task in Path(f"/proc/{pid}/task").glob("*/children"):
        try:
            result.update(map(int, task.read_text().split()))
        except FileNotFoundError:
            pass
    return result


class Supervisor:
    def __init__(self, grace):
        self.grace = grace
        self.cancelled = False
        self.escaped = False
        self.handles = {}
        self.proc = None

    def stop(self, *_):
        self.cancelled = True

    def discover(self):
        pending, seen = [os.getpid()], set()
        while pending:
            parent = pending.pop()
            for pid in children(parent):
                if pid in seen:
                    continue
                seen.add(pid)
                try:
                    if pid not in self.handles:
                        # pidfds prevent signaling a recycled numeric PID later.
                        fd = os.pidfd_open(pid)
                        if pid not in children(parent):
                            os.close(fd)
                            continue
                        self.handles[pid] = fd
                    if self.proc and os.getpgid(pid) != self.proc.pid:
                        self.escaped = True
                    pending.append(pid)
                except ProcessLookupError:
                    pass
        return seen

    def reap(self):
        if self.proc:
            self.proc.poll()
        for pid in children(os.getpid()):
            if self.proc and pid == self.proc.pid:
                continue
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass

    def signal_all(self, sig):
        for fd in self.handles.values():
            try:
                signal.pidfd_send_signal(fd, sig)
            except ProcessLookupError:
                pass

    def run(self, argv):
        parent = os.getppid()
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER
            raise OSError(ctypes.get_errno(), "subreaper unavailable")
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:  # PR_SET_PDEATHSIG
            raise OSError(ctypes.get_errno(), "parent death notification unavailable")
        if os.getppid() != parent:
            self.cancelled = True
        if self.cancelled:
            return {"clean": True, "cancelled": True, "returncode": None, "reason": "cancelled_before_spawn"}
        try:
            self.proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return {"clean": True, "cancelled": False, "returncode": None, "reason": "spawn_failed"}
        residual = False
        try:
            while True:
                self.discover()
                rc = self.proc.poll()
                if rc is not None:
                    # Even an in-group orphan at normal exit is an unexpected residual.
                    self.reap()
                    residual = bool(self.discover()) and not self.cancelled
                    break
                if self.cancelled:
                    break
                self.reap()
                time.sleep(.02)
        finally:
            deadline = time.monotonic() + self.grace
            hard_deadline = deadline + 2
            while True:
                self.discover()
                self.signal_all(signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL)
                self.reap()
                if not children(os.getpid()):
                    break
                if time.monotonic() >= hard_deadline:
                    break
                time.sleep(.02)
        clean = not children(os.getpid()) and not self.escaped and not residual
        for fd in self.handles.values():
            os.close(fd)
        return {"clean": clean, "cancelled": self.cancelled, "returncode": self.proc.returncode,
                "reason": "descendant_uncertain" if not clean else "process_exited"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--receipt", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--grace", type=float, required=True)
    parser.add_argument("argv", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    argv = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
    result = Supervisor(args.grace).run(argv)
    result["token"] = args.token
    with open(args.receipt, "x", encoding="utf-8") as f:
        json.dump(result, f)
        f.flush()
        os.fsync(f.fileno())


if __name__ == "__main__":
    main()
