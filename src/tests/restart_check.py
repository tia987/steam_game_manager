"""Restart, end to end: the app is asked to restart, and must come back as a new process.

Starts the program with no window (``--no-browser``) in a config folder of
its own, asks it to restart through ``/api/restart`` (what the update
badge's "Restart" does), and checks that the old process ends and a new one,
with a process id of its own, answers. Then closes that one.

For a one-file build this also checks the part that is easy to get wrong:
the new copy must unpack itself afresh rather than reuse the old one's
folder, which is deleted as the old one exits.

    python tests/restart_check.py dist/nonsteam-game-manager.exe
    python tests/restart_check.py python -m nsgm          (from the src folder)
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path


def notes(home: str) -> list[dict]:
    found = []
    for path in Path(home).rglob("running/*.json"):
        try:
            found.append(json.loads(path.read_text("utf-8")))
        except (OSError, ValueError):
            pass
    return found


def listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", int(port))) == 0


def wait(test, timeout: float, step: float = 0.25):
    deadline = time.time() + timeout
    while time.time() < deadline:
        result = test()
        if result:
            return result
        time.sleep(step)
    return None


def post(port: int, token: str, path: str) -> dict:
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=b"{}", method="POST",
                                     headers={"Content-Type": "application/json", "X-NSGM-Token": token})
    with urllib.request.urlopen(request, timeout=10) as reply:
        return json.loads(reply.read().decode("utf-8"))


def page(port: int) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as reply:
        return reply.read().decode("utf-8", "replace")


def free_port(start: int = 18931) -> int:
    for port in range(start, start + 400, 20):
        if not any(listening(p) for p in range(port, port + 20)):
            return port
    return start


def run(command: list[str], cwd: str | None = None) -> None:
    home = tempfile.mkdtemp(prefix="nsgm-restart-")
    env = dict(os.environ, APPDATA=home, XDG_CONFIG_HOME=home, HOME=home)
    port = free_port()
    old = subprocess.Popen([*command, "--no-browser", f"--port={port}"], env=env, cwd=cwd,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    new_pid = 0
    try:
        first = wait(lambda: next((n for n in notes(home) if listening(n["port"])), None), 90)
        assert first, "the program did not start"
        print(f"running: process {first['pid']} on port {first['port']}")
        answer = post(first["port"], first["token"], "/api/restart")
        print("asked to restart:", answer)
        assert answer.get("restarting"), answer
        assert wait(lambda: old.poll() is not None, 60), "the old copy did not close"
        print("the old copy closed")
        new = wait(lambda: next((n for n in notes(home)
                                 if n["pid"] != first["pid"] and listening(n["port"])), None), 90)
        assert new, "no new copy started"
        new_pid = int(new["pid"])
        text = page(new["port"])
        token = re.search(r'name="nsgm-token" content="([^"]+)"', text)
        assert token and token.group(1) == new["token"], "the new copy does not serve its page"
        print(f"back: process {new['pid']} on port {new['port']}, serving its page")
        post(new["port"], new["token"], "/api/quit")
        assert wait(lambda: not listening(new["port"]), 30), "the new copy did not close"
        new_pid = 0
        print("restart works: a new process came back and closed again")
    finally:
        if old.poll() is None:
            old.kill()
        if new_pid:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(new_pid), "/F"], capture_output=True)
                else:
                    os.kill(new_pid, 9)
            except OSError:
                pass


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    run(sys.argv[1:])
