"""
One-click launcher for AuthentiCheck web UI.
Works on Windows, macOS, and Linux.
Replaces an existing AuthentiCheck instance on the port; if some other program
(or an OS reservation) holds the port, another free port is used instead.
"""
import os
import platform
import shutil
import signal
import socket
import subprocess  # nosec B404
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

from core.net import DEFAULT_PORT, pick_port

HOST = "127.0.0.1"


def is_authenticheck(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/", timeout=2) as resp:  # nosec B310
            return b"<title>AuthentiCheck</title>" in resp.read(4096)
    except (OSError, ValueError):
        return False


def listening_pids(port: int) -> set:
    """PIDs listening on exactly this port (not e.g. 50000 when asked for 5000)."""
    windows = platform.system() == "Windows"
    tool = shutil.which("netstat" if windows else "lsof")
    if not tool:
        return set()
    args = [tool, "-ano", "-p", "TCP"] if windows else [tool, "-ti", f"tcp:{port}", "-sTCP:LISTEN"]
    out = subprocess.run(args, capture_output=True, text=True, errors="replace").stdout  # nosec B603
    if not windows:
        pids = {int(p) for p in out.split()}
    else:
        pids = set()
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 5 and parts[3] == "LISTENING" and parts[1].rsplit(":", 1)[-1] == str(port):
                pids.add(int(parts[4]))
    return pids - {0, os.getpid()}


def stop_previous_instance(port: int) -> None:
    if not is_authenticheck(port):
        return
    try:
        for pid in listening_pids(port):
            os.kill(pid, signal.SIGTERM)
            print(f"Stopped previous AuthentiCheck (PID {pid}) on port {port}")
        time.sleep(0.5)
    except (OSError, ValueError) as e:
        print(f"Note: could not stop the previous instance — {e}")


def wait_for_server(host: str, port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.3)
    return False


def main():
    print("=" * 48)
    print("  AuthentiCheck — One-Click Launcher")
    print("=" * 48)

    # Change to project root so relative paths work
    os.chdir(Path(__file__).parent)

    preferred = int(os.environ.get("AUTHENTICHECK_PORT", DEFAULT_PORT))
    stop_previous_instance(preferred)
    port = pick_port(HOST, preferred)
    if port != preferred:
        print(f"Port {preferred} is unavailable, using {port}")
    url = f"http://{HOST}:{port}"

    app_path = Path("app.py")
    if not app_path.exists():
        print("Error: app.py not found.", file=sys.stderr)
        sys.exit(1)

    print(f"Starting server on {url} ...")
    proc = subprocess.Popen(  # nosec B603
        [sys.executable, str(app_path)],
        env={**os.environ, "AUTHENTICHECK_PORT": str(port)},
    )

    # Wait for server to be ready, then open browser
    if wait_for_server(HOST, port):
        print(f"Server ready — opening {url}")
        webbrowser.open(url)
    else:
        print("Warning: server did not respond in time. Try opening manually:")
        print(f"  {url}")

    print("\nPress Ctrl+C to stop the server.\n")
    try:
        proc.wait()
    except KeyboardInterrupt:
        print("\nShutting down...")
        proc.terminate()
        proc.wait()
        print("Done.")


if __name__ == "__main__":
    main()
