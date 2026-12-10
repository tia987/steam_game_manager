"""CI, Windows: a stuck install and the retry with the installer's RAM limit.

Runs a repack-like installer through the store's own install code, silently
as a store install does. It hangs unless its RAM limit box is ticked; the
store must stop it after its time limit, run it again with its pages shown,
tick the box, press through every page and close it on its last one.

    python tests/windows/stuck_retry_check.py <installer.exe> <work folder>
"""

import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nsgm import autoinstall  # noqa: E402

installer = Path(sys.argv[1]).resolve()
work = Path(sys.argv[2]).resolve()
work.mkdir(parents=True, exist_ok=True)

# A repack: setup.exe with its .bin data next to it.
folder = work / "download"
folder.mkdir(exist_ok=True)
setup = folder / "setup.exe"
shutil.copy2(installer, setup)
(folder / "fg-01.bin").write_bytes(b"repack data")
target = work / "Games" / "Stuck Retry Test"

autoinstall.StallWatch.SAMPLE = 2.0          # look every 2 s rather than 15 s
task = autoinstall.Task(id="stuck-ci", path=str(setup), name="Stuck Retry Test", mode="quiet",
                        framework="inno", target_dir=str(target), stall_minutes=1,
                        skip_redists=True, skip_checkers=True, skip_finish=True)
info = {"kind": "installer", "framework": "inno", "source": str(setup), "quiet": True}

started = time.time()
error = None
try:
    autoinstall.QUEUE._run_with_retry(task, info, target)
except Exception as exc:              # reported below with the log
    error = exc
took = time.time() - started
present = sorted(p.name for p in target.iterdir()) if target.exists() else []
print(f"took {took:.0f} s | error: {error!r}")
print("log:")
for line in task.log:
    print("   ", line)
print("folder:", present)
assert error is None, error
assert task.retried and task.ram_limit and task.auto_drive, "it was not tried again with the RAM limit"
assert any("made no progress for 1 minutes" in line for line in task.log), "the stall was not noticed"
assert any("Ticked" in line and "RAM" in line for line in task.log), "the RAM limit box was not ticked"
assert "ram-limit-was-on.txt" in present, "the second attempt did not install with the box ticked"
print("a stuck install is stopped and finished with the installer's RAM limit: fine")
