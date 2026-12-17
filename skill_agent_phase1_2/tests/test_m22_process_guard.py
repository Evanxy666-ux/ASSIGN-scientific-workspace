"""Real Linux CPU-process tests. No CUDA, scheduler or scientific input."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from skill_agent_phase1_2.scientific import m22_process_guard as guard


@unittest.skipUnless(sys.platform == "linux", "Linux session and pidfd contract")
class DeadlineTests(unittest.TestCase):
    def outcome(self, experiment):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            supervisor = subprocess.Popen([sys.executable, "-B", __file__, experiment, tmp])
            try:
                deadline = time.monotonic() + 8
                ready = directory/"ready"
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(ready.exists())
                if experiment == "lost":
                    supervisor.kill()
                supervisor.wait(timeout=6)
                report = directory/"session-exit.json"
                while not report.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                result = json.loads(report.read_bytes())
                self.assertTrue(result["session_empty"])
                self.assertEqual(guard.session_members(result["session_id"]), [])
                return result["reason"]
            finally:
                if supervisor.poll() is None:
                    supervisor.kill()
                    supervisor.wait()

    def test_normal_and_residual(self):
        self.assertEqual(self.outcome("clean"), "NORMAL_EXIT")
        self.assertEqual(self.outcome("residual"), "RESIDUAL_PROCESS")

    def test_deadline_and_parent_loss(self):
        self.assertEqual(self.outcome("deadline"), "DEADLINE")
        # Kernel stops the leader. The independent watcher also reaps remaining work.
        self.assertIn(self.outcome("lost"), {"SUPERVISOR_LOST", "RESIDUAL_PROCESS"})


def run_fixture(kind, directory):
    leader = os.getpid()
    ticks = guard.identity(leader)[3]
    program = ("import pathlib,sys,subprocess,time,signal\n"
               "if sys.argv[1] != 'clean':\n"
               "    subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(5)'])\n"
               "pathlib.Path(sys.argv[2], 'ready').touch()\n"
               "time.sleep(0.25 if sys.argv[1] in ('clean','residual') else 5)\n")
    def start_guard():
        try:
            guard.arm(leader, ticks, time.monotonic()+1.5, directory)
        except BaseException as exc:
            os.write(2, (repr(exc) + "\n").encode())
            raise
    child = subprocess.Popen([sys.executable, "-B", "-c", program, kind, str(directory)],
              start_new_session=True, preexec_fn=start_guard)
    child.wait()


if __name__ == "__main__":
    run_fixture(sys.argv[1], Path(sys.argv[2]))
