"""CI, Windows: a store install's tidy-up. No console window the "installer"
opens may stay visible, and a "browser" window whose title turns into a
bit.ly page after the install started must get Ctrl+W (here: a small window
that closes itself on Ctrl+W and leaves a file saying so).

    python tests/windows/tidy_check.py <work folder>
"""

import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from nsgm import embed, winproc  # noqa: E402

# The app is a windowed program, without a console of its own, which is what
# lets it look into an installer's console; so is this check from here on.
# (Its output goes to a pipe, which stays.)
import ctypes  # noqa: E402
ctypes.windll.kernel32.FreeConsole()

work = Path(sys.argv[1]).resolve()
work.mkdir(parents=True, exist_ok=True)
marker = work / "tab-closed.txt"

page = f"""
import tkinter as tk
root = tk.Tk()
root.title("New Tab - Test Browser")
root.geometry("500x300+100+100")
def close(_event=None):
    open(r"{marker}", "w").write("closed")
    root.destroy()
root.bind_all("<Control-w>", close)
root.after(2500, lambda: root.title("Bitly | bit.ly/fitgirl-repacks-site - Test Browser"))
root.after(30000, root.destroy)
root.mainloop()
"""
browser = subprocess.Popen([sys.executable, "-c", page])
time.sleep(1.5)                      # the browser was open before the install
before = {h for h in embed._top_level_windows() if embed._IsWindowVisible(h)}

console = subprocess.Popen(["cmd.exe", "/c", "title Applying redirection rules & ping -n 15 127.0.0.1 >nul"],
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
tree = winproc.ProcessTree(winproc.Launched(console.pid, popen=console))
browser_name = Path(sys.executable).name.lower()
tidy = embed.Tidy(tree, lambda name: (name or "").lower() == browser_name).start()


def names() -> dict:
    return {pid: name for pid, (_parent, name) in winproc._snapshot().items()}


# What the outcome must be: no console window the install brought up stays
# visible. Whether Windows shows one at all, and whose window it is (the
# console's own, or Windows Terminal's when that hosts consoles), depends on
# the machine; every new window is printed, to tell.
seen: dict[int, tuple] = {}
lingering: dict[int, float] = {}
deadline = time.time() + 12
while time.time() < deadline:
    table = names()
    for hwnd in embed._top_level_windows():
        if hwnd in before or not embed._IsWindowVisible(hwnd):
            lingering.pop(hwnd, None)
            continue
        pid = embed._pid(hwnd)
        seen.setdefault(hwnd, (embed._class(hwnd), embed._text(hwnd)[:60], pid, table.get(pid, "?"),
                               "in the tree" if pid in tree.pids() else "not in the tree"))
        if embed._class(hwnd) in embed.CONSOLE_CLASSES:
            lingering.setdefault(hwnd, time.time())
    time.sleep(0.25)
print("notes:", tidy.notes)
print("new windows during the install:")
for hwnd, info in seen.items():
    print("   ", hwnd, info, "visible now" if embed._IsWindowVisible(hwnd) else "hidden now")
stuck_visible = [seen[h] for h, since in lingering.items()
                 if embed._IsWindow(h) and embed._IsWindowVisible(h) and time.time() - since > 2]
tidy.stop()
console.kill()
browser.kill()
assert not stuck_visible, f"a console window stayed visible: {stuck_visible}"
assert marker.exists(), "the bit.ly page was not closed"
print("the tidy-up leaves no console showing and closes the page the installer opens: fine")
