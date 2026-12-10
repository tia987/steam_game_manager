"""Notice when a newer release exists, and fetch its installer.

The app does not overwrite itself. A running program cannot replace its
own file on Windows, and the workarounds - a helper that waits for the
process to die, then swaps the file and restarts it - fail in exactly the
situations where failing is worst. Downloading the installer and letting
it do the job is what it is for, and it keeps the uninstall entry and
shortcuts correct on the way through.
"""

from __future__ import annotations

import json
import platform
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO = "tia987/steam_game_manager"
API = "https://api.github.com/repos/{repo}/releases/latest"
USER_AGENT = "NonSteamGameManager (+update check)"


class UpdateError(RuntimeError):
    pass


def parse_version(text: str) -> tuple:
    """Turn 'v1.2.3' into (1, 2, 3) for comparison. Unknown parts sort low."""
    numbers = re.findall(r"\d+", str(text or ""))
    return tuple(int(n) for n in numbers[:4]) or (0,)


def is_newer(candidate: str, current: str) -> bool:
    return parse_version(candidate) > parse_version(current)


def _asset_for_this_system(assets: list) -> dict | None:
    """Pick the download that suits the machine asking."""
    system = platform.system()
    wanted = {
        "Windows": ("setup.exe", "windows.exe", "windows"),
        "Darwin": ("macos", "darwin"),
        "Linux": ("linux",),
    }.get(system, ())
    if not wanted:
        return None

    # An installer is preferred over a bare binary: it puts things where
    # they belong and leaves an uninstall entry behind.
    ranked = []
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith((".dmg", ".txt", ".sha256")):
            continue
        if not any(hint in name for hint in wanted):
            continue
        score = 20 if "setup" in name or "install" in name else 10
        ranked.append((score, asset))
    if not ranked:
        return None
    ranked.sort(key=lambda pair: -pair[0])
    return ranked[0][1]


def _plain_binary(assets: list) -> dict | None:
    """The bare executable for this system, for replacing in place."""
    system = platform.system()
    hint = {"Windows": "windows.exe", "Darwin": "macos", "Linux": "linux"}.get(system)
    if not hint:
        return None
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith((".dmg", ".txt", ".sha256")) or "setup" in name:
            continue
        if hint in name:
            return asset
    return None


# --------------------------------------------------------------------------
# replacing the running program with a newer one
# --------------------------------------------------------------------------

SIGNATURES = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xcf")
OLD_SUFFIX = ".old-version"


def running_binary() -> "Path | None":
    """The file to replace, or None when running from source."""
    from pathlib import Path

    if not getattr(sys, "frozen", False):
        return None
    return Path(sys.executable).resolve()


def can_replace_itself() -> tuple:
    """Whether an in-place update is possible, and why not if it is not."""
    from pathlib import Path

    target = running_binary()
    if target is None:
        return False, "Running from source; update with git instead."
    if not target.exists():
        return False, "Cannot find the running program on disk."
    folder = target.parent
    probe = folder / ".write-test"
    try:
        probe.write_bytes(b"x")
        probe.unlink()
    except OSError:
        return False, f"No permission to write to {folder}."
    return True, ""


def cleanup_previous() -> None:
    """Remove the copy left behind by the last update.

    The old executable cannot be deleted while it is the one running, so
    it is renamed aside during the update and cleared away next start.
    """
    target = running_binary()
    if target is None:
        return
    for stale in target.parent.glob(f"*{OLD_SUFFIX}"):
        try:
            stale.unlink()
        except OSError:
            pass


def download_replacement(url: str, target, progress=None, timeout: int = 120):
    """Fetch the new executable beside the current one."""
    from pathlib import Path

    target = Path(target)
    temp = target.with_name(target.name + ".new-version")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            with open(temp, "wb") as handle:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    done += len(chunk)
                    if progress:
                        progress(done, total)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        try:
            temp.unlink()
        except OSError:
            pass
        raise UpdateError(f"Download failed: {exc}") from exc

    head = temp.read_bytes()[:4] if temp.stat().st_size else b""
    if not any(head.startswith(sig) for sig in SIGNATURES):
        temp.unlink()
        raise UpdateError("What downloaded is not a program. Nothing was changed.")
    if temp.stat().st_size < 1_000_000:
        temp.unlink()
        raise UpdateError("The download is too small to be the program.")
    return temp


def apply(url: str, progress=None) -> dict:
    """Replace the running program with the newer one.

    The trick that makes this work everywhere: a running executable cannot
    be *overwritten*, but on Windows, macOS and Linux alike it can be
    *renamed*. So the current one is moved aside, the new one takes its
    place, and the leftover is deleted on the next start. No helper script
    waiting on a process id, which is the part that usually goes wrong.
    """
    ok, why = can_replace_itself()
    if not ok:
        raise UpdateError(why)

    target = running_binary()
    temp = download_replacement(url, target, progress)
    aside = target.with_name(target.name + OLD_SUFFIX)

    try:
        if aside.exists():
            aside.unlink()
        target.rename(aside)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise UpdateError(f"Could not move the current version aside: {exc}") from exc

    try:
        temp.rename(target)
        if platform.system() != "Windows":
            target.chmod(0o755)
    except OSError as exc:
        # Put it back rather than leave nothing runnable behind.
        try:
            aside.rename(target)
        except OSError:
            pass
        raise UpdateError(f"Could not put the new version in place: {exc}") from exc

    return {"replaced": str(target), "restart": True}


# --------------------------------------------------------------------------
# starting again, as the new version
# --------------------------------------------------------------------------
#
# After ``apply`` the new program sits at the path this one was started from,
# so starting that path again runs it. The new copy is told to wait for this
# one to be gone (``--after-pid``) before it does anything: no two windows
# at once, and the old file, renamed aside, can be deleted as it starts.

# Options that belong to this run only: a starter to follow, a one-off job.
ONE_SHOT = ("--parent-pid", "--after-pid", "--relaunch-store", "--steam-refresh",
            "--steam-background", "--quit-store")
TAKES_VALUE = ("--parent-pid", "--after-pid")


def restart_arguments(argv) -> list:
    """This run's options for the next one: the same, less the one-shot ones."""
    out, skip = [], False
    for arg in argv:
        if skip:
            skip = False
            continue
        name = arg.split("=", 1)[0]
        if name in ONE_SHOT:
            skip = name in TAKES_VALUE and "=" not in arg
            continue
        out.append(arg)
    return out


def restart_command(argv=None, pid=None) -> list:
    """The command that starts this program again: [program, arguments...]."""
    import os

    args = restart_arguments(list(sys.argv[1:] if argv is None else argv))
    args.append(f"--after-pid={pid or os.getpid()}")
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "nsgm", *args]          # run from source


def restart_environment(base=None) -> dict:
    """The environment for the new copy.

    A one-file PyInstaller program tells the programs it starts where it
    unpacked itself (``_PYI_*``, ``_MEIPASS2`` before PyInstaller 6). A copy
    of itself started with those would use the old version's folder, which
    is deleted as the old version exits. PyInstaller 6.9 and later start
    afresh when ``PYINSTALLER_RESET_ENVIRONMENT`` is set; the variables are
    removed as well, for anything older.
    """
    import os

    env = dict(os.environ if base is None else base)
    for key in list(env):
        if key.startswith("_PYI_") or key == "_MEIPASS2":
            env.pop(key)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def relaunch() -> int:
    """Start this program again as a process of its own; its process id.

    The caller then closes this one; the new copy waits for that.
    """
    import os
    import subprocess

    command = restart_command()
    if getattr(sys, "frozen", False) and not os.path.exists(command[0]):
        raise UpdateError(f"Cannot find {command[0]} to start again.")
    cwd = os.path.dirname(command[0]) if getattr(sys, "frozen", False) else os.getcwd()
    options = dict(env=restart_environment(), cwd=cwd, close_fds=True,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if os.name == "nt":
        group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        breakaway = 0x01000000      # CREATE_BREAKAWAY_FROM_JOB: outlive a job this one is in
        try:
            return subprocess.Popen(command, creationflags=group | breakaway, **options).pid
        except OSError:
            # The job, if any, does not allow leaving it; inside it is fine.
            return subprocess.Popen(command, creationflags=group, **options).pid
    return subprocess.Popen(command, start_new_session=True, **options).pid


def check(current_version: str, repo: str = REPO, timeout: int = 15) -> dict:
    """Ask GitHub what the newest release is.

    Never raises for the ordinary failures - no network, rate limited, no
    releases yet - because a background check that interrupts with an
    error box is worse than one that stays quiet.
    """
    request = urllib.request.Request(
        API.format(repo=repo),
        headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"checked": True, "available": False,
                    "note": "That repository has published no releases yet."}
        if exc.code in (403, 429):
            return {"checked": True, "available": False,
                    "note": "GitHub's hourly limit is spent; try again later."}
        return {"checked": False, "available": False,
                "note": f"GitHub answered HTTP {exc.code}."}
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        return {"checked": False, "available": False,
                "note": f"Could not reach GitHub ({exc})."}

    tag = str(data.get("tag_name", ""))
    newer = is_newer(tag, current_version)
    asset = _asset_for_this_system(data.get("assets") or []) if newer else None
    return {
        "checked": True,
        "available": newer,
        "version": tag,
        "current": current_version,
        "published": str(data.get("published_at", ""))[:10],
        "notes": str(data.get("body", ""))[:2000],
        "page": data.get("html_url", ""),
        "download": (asset or {}).get("browser_download_url", ""),
        "filename": (asset or {}).get("name", ""),
        "size": (asset or {}).get("size", 0),
        # The bare executable is what an in-place update swaps in; the
        # installer above is the fallback when that is not possible.
        "binary": (_plain_binary(data.get("assets") or []) or {}).get(
            "browser_download_url", "") if newer else "",
        "can_replace": can_replace_itself()[0],
        "why_not": can_replace_itself()[1],
        "note": "" if not newer or asset else
                "A newer version exists but has no download for this system.",
    }
