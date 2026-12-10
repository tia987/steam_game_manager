"""Restarting the app, as the update badge's "Restart" does.

Run from the ``src`` folder::

    python -m unittest discover -s tests
"""

from __future__ import annotations

import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from nsgm import updater, winproc

SRC = Path(__file__).resolve().parents[1]


class RestartCommandTests(unittest.TestCase):
    def test_one_shot_options_are_dropped(self):
        argv = ["--store", "--streaming", "--parent-pid=4321", "--port", "8800",
                "--after-pid", "99", "--no-elevate", "--relaunch-store", "--windowed"]
        self.assertEqual(updater.restart_arguments(argv),
                         ["--store", "--streaming", "--port", "8800", "--no-elevate", "--windowed"])
        self.assertEqual(updater.restart_arguments([]), [])

    def test_the_new_copy_waits_for_this_one(self):
        with mock.patch.object(updater.sys, "frozen", True, create=True), \
                mock.patch.object(updater.sys, "executable", r"C:\Apps\nonsteam-game-manager.exe"):
            command = updater.restart_command(["--store", "--parent-pid=7"], pid=1234)
        self.assertEqual(command, [r"C:\Apps\nonsteam-game-manager.exe", "--store", "--after-pid=1234"])
        from_source = updater.restart_command(["--browser"], pid=5)
        self.assertEqual(from_source[1:], ["-m", "nsgm", "--browser", "--after-pid=5"])

    def test_pyinstaller_starts_afresh(self):
        env = updater.restart_environment({"PATH": "x", "_PYI_APPLICATION_HOME_DIR": r"C:\Temp\_MEI123",
                                           "_PYI_ARCHIVE_FILE": "a", "_MEIPASS2": "b", "_PYI_PARENT_PROCESS_LEVEL": "1"})
        self.assertEqual(env, {"PATH": "x", "PYINSTALLER_RESET_ENVIRONMENT": "1"})

    def test_waiting_for_a_process(self):
        quick = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.3)"])
        # This test is its parent; on Linux an ended child lingers until its
        # parent collects it, which the app's old copy never is to the new one.
        import threading
        threading.Thread(target=quick.wait, daemon=True).start()
        started = time.time()
        self.assertTrue(winproc.wait_for_exit(quick.pid, timeout=10))
        self.assertLess(time.time() - started, 5)
        slow = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.assertFalse(winproc.wait_for_exit(slow.pid, timeout=0.5))
        finally:
            slow.kill()
            slow.wait()
        self.assertTrue(winproc.wait_for_exit(0))


class RestartEndToEndTests(unittest.TestCase):
    def test_the_app_comes_back_as_a_new_process(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        try:
            import restart_check
        finally:
            sys.path.pop(0)
        restart_check.run([sys.executable, "-m", "nsgm"], cwd=str(SRC))


if __name__ == "__main__":
    unittest.main()
