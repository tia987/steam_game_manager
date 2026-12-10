"""A stuck install: noticing it, and the retry with the installer's RAM limit.

Run from the ``src`` folder::

    python -m unittest discover -s tests
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TEMP = tempfile.mkdtemp(prefix="nsgm-stuck-test-")
os.environ["XDG_CONFIG_HOME"] = TEMP
os.environ["APPDATA"] = TEMP

from nsgm import autoinstall, library, store  # noqa: E402


class MemoryFailureTests(unittest.TestCase):
    def test_unpacker_errors_that_a_ram_limit_can_help(self):
        log = ("2026-12-10 13:00:01.000   Message box (OK):\n"
               "2026-12-10 13:00:01.001   ISDone.dll: Unarc.dll returned an error code: -11\n"
               "ERROR: not enough memory for decompression\n")
        self.assertEqual(autoinstall.memory_failure(log), "The installer's unpacker stopped with error -11.")
        self.assertTrue(autoinstall.memory_failure(
            "It is not found any file specified for ISArcExtract\nUnarc.dll returned an error code: -1\n"
            "ERROR: archive data corrupted (decompression fails)"))

    def test_errors_a_ram_limit_cannot_help(self):
        self.assertEqual(autoinstall.memory_failure(
            "Unarc.dll returned an error code: -6\nERROR: can't open file fg-01.bin"), "")
        self.assertEqual(autoinstall.memory_failure(
            "Unarc.dll returned an error code: -7\nERROR: can't write file"), "")
        self.assertEqual(autoinstall.memory_failure(
            "Unarc.dll returned an error code: -1\nThere is not enough space on the disk"), "")
        self.assertEqual(autoinstall.memory_failure("Installation process succeeded."), "")
        self.assertEqual(autoinstall.memory_failure(""), "")


class StallWatchTests(unittest.TestCase):
    """Folder size, log size and processor time are scripted; time is stepped."""

    def watch(self, minutes=10, armed=True):
        watch = autoinstall.StallWatch(minutes, Path(TEMP), "", armed=armed)
        self.size, self.cpu = 0, {}
        watch._sizes = lambda: (self.size, 0)
        patch = mock.patch.object(autoinstall.winproc, "cpu_times", side_effect=lambda pids: dict(self.cpu))
        patch.start()
        self.addCleanup(patch.stop)
        return watch

    def run_for(self, watch, start, seconds, step=15.0, grow=0, cpu_per_second=0.0):
        now = start
        while now < start + seconds:
            now += step
            self.size += grow
            self.cpu = {1: self.cpu.get(1, 0.0) + cpu_per_second * step}
            if watch.stuck({1}, now=now):
                return now
        return None

    def test_idle_for_the_limit_is_stuck(self):
        watch = self.watch(minutes=10)
        self.assertIsNone(self.run_for(watch, 0, 9 * 60))
        stuck_at = self.run_for(watch, 9 * 60, 3 * 60)
        self.assertIsNotNone(stuck_at)
        self.assertGreaterEqual(stuck_at, 10 * 60)

    def test_writing_files_or_busy_cores_is_progress(self):
        watch = self.watch(minutes=5)
        self.assertIsNone(self.run_for(watch, 0, 30 * 60, grow=10 * 1024 * 1024))
        self.assertIsNone(self.run_for(watch, 30 * 60, 30 * 60, cpu_per_second=1.0))   # one full core
        # A trickle of processor time (thrashing, a busy wait) is not progress.
        self.assertIsNotNone(self.run_for(watch, 60 * 60, 7 * 60, cpu_per_second=0.1))

    def test_never_when_turned_off(self):
        watch = self.watch(minutes=0)
        self.assertIsNone(self.run_for(watch, 0, 5 * 3600))

    def test_the_retry_is_only_timed_once_its_install_started(self):
        watch = self.watch(minutes=5, armed=False)
        self.assertIsNone(self.run_for(watch, 0, 60 * 60))           # still on its pages
        self.run_for(watch, 60 * 60, 30, grow=5 * 1024 * 1024)       # files start to arrive
        self.assertTrue(watch.armed)
        self.assertIsNotNone(self.run_for(watch, 60 * 60 + 30, 7 * 60))


class RetryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(dir=TEMP))
        (self.folder / "setup.exe").write_bytes(b"MZ")
        (self.folder / "fg-01.bin").write_bytes(b"x")
        self.info = {"kind": "installer", "framework": "inno", "source": str(self.folder / "setup.exe")}
        self.task = autoinstall.Task(id="t1", path=str(self.folder / "setup.exe"), name="Game",
                                     mode="quiet", stall_minutes=10)
        patch = mock.patch.object(autoinstall.winproc, "IS_WINDOWS", True)
        patch.start()
        self.addCleanup(patch.stop)

    def run_with(self, first_error, log=""):
        attempts = []

        def run(task, info, target):
            attempts.append((task.mode, task.ram_limit, task.auto_drive))
            if len(attempts) == 1 and first_error:
                raise first_error

        with mock.patch.object(autoinstall.QUEUE, "_run_installer", side_effect=run), \
                mock.patch.object(autoinstall.QUEUE, "_install_log", return_value=log):
            autoinstall.QUEUE._run_with_retry(self.task, self.info, Path(TEMP) / "Game")
        return attempts

    def test_stuck_is_tried_again_with_the_ram_limit(self):
        attempts = self.run_with(autoinstall.Stuck("The installer made no progress for 10 minutes."))
        self.assertEqual(attempts, [("quiet", False, False), ("classic", True, True)])
        self.assertTrue(self.task.retried)
        self.assertTrue(any("Trying again with the installer's RAM limit" in line for line in self.task.log))

    def test_an_unpacker_memory_error_is_tried_again(self):
        attempts = self.run_with(RuntimeError("The installer exited with code 2."),
                                 log="Unarc.dll returned an error code: -11")
        self.assertEqual(len(attempts), 2)

    def test_other_failures_are_not(self):
        with self.assertRaises(RuntimeError):
            self.run_with(RuntimeError("The installer exited with code 2."),
                          log="Unarc.dll returned an error code: -6\nERROR: can't open file")

    def test_only_once_and_only_for_repacks(self):
        self.task.retried = True
        with self.assertRaises(RuntimeError) as caught:
            self.run_with(autoinstall.Stuck("The installer made no progress for 10 minutes."))
        self.assertIn("It was stopped", str(caught.exception))
        self.task.retried = False
        (self.folder / "fg-01.bin").unlink()                      # not a repack
        with self.assertRaises(RuntimeError):
            self.run_with(autoinstall.Stuck("The installer made no progress for 10 minutes."))


class RamBoxAndPagesTests(unittest.TestCase):
    def task(self, **flags):
        task = autoinstall.Task(id="t", path="setup.exe", skip_redists=True, skip_finish=True,
                                skip_checkers=True)
        for key, value in flags.items():
            setattr(task, key, value)
        return task

    def test_the_ram_limit_box_is_ticked_only_when_asked(self):
        boxes = [{"label": "Limit installer to 2 GB of RAM usage", "checked": False, "hwnd": 7, "index": -1},
                 {"label": "Install DirectX", "checked": True, "hwnd": 8, "index": -1}]
        for ram_limit, expected in ((True, [("Limit installer to 2 GB of RAM usage", True),
                                            ("Install DirectX", False)]),
                                    (False, [("Install DirectX", False)])):
            calls = []
            task = self.task(ram_limit=ram_limit)
            with mock.patch.object(autoinstall.embed, "IS_WINDOWS", True), \
                    mock.patch.object(autoinstall.embed, "page_options", return_value=[dict(b) for b in boxes]), \
                    mock.patch.object(autoinstall.embed, "set_option",
                                      side_effect=lambda o, want: calls.append((o["label"], want)) or True):
                autoinstall.PageOptions(autoinstall.QUEUE, task).check(mock.Mock(pids=lambda: {1}))
            self.assertEqual(calls, expected)

    def test_pages_are_pressed_on_once_settled(self):
        task = self.task(ram_limit=True, auto_drive=True)
        pages = autoinstall.PageOptions(autoinstall.QUEUE, task)
        pressed = []
        clock = [100.0]
        tree = mock.Mock(pids=lambda: {1})
        with mock.patch.object(autoinstall.embed, "IS_WINDOWS", True), \
                mock.patch.object(autoinstall.embed, "finished_page", return_value=False), \
                mock.patch.object(autoinstall.embed, "page_options", return_value=[]), \
                mock.patch.object(autoinstall.embed, "advance_button", return_value=(42, "next >")), \
                mock.patch.object(autoinstall.embed, "press", side_effect=pressed.append), \
                mock.patch.object(autoinstall.time, "time", side_effect=lambda: clock[0]):
            pages.advance(tree)                 # first look
            clock[0] += 0.5
            pages.advance(tree)                 # not settled yet
            self.assertEqual(pressed, [])
            clock[0] += 1.0
            pages.advance(tree)
            self.assertEqual(pressed, [42])
        normal = autoinstall.PageOptions(autoinstall.QUEUE, self.task())
        with mock.patch.object(autoinstall.embed, "press") as press:
            normal.advance(tree)                # a person's own install is never pressed through
        press.assert_not_called()

    def test_store_passes_the_settings_on(self):
        library.save_settings({"store_stall_minutes": 20})
        self.assertEqual(store.stall_minutes(), 20)
        library.save_settings({"store_stall_minutes": 7})
        self.assertEqual(store.stall_minutes(), 10)            # not a choice: the default
        self.assertEqual(store.save_store_settings({"stall": 0})["stall"], 0)


if __name__ == "__main__":
    unittest.main()
