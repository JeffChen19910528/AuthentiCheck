"""Local port selection for the web UI."""
import socket

DEFAULT_PORT = 5000
FALLBACK_PORTS = (8000, 8080, 8765, 18765)


def can_bind(host: str, port: int) -> bool:
    # A bind can succeed next to a wildcard listener on Windows; probe first.
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return False
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(host: str, preferred: int = DEFAULT_PORT) -> int:
    """preferred if usable, else the first usable fallback. Windows may reserve
    whole port ranges (often including 5000) for Hyper-V/WSL."""
    candidates = (preferred, *FALLBACK_PORTS)
    for port in candidates:
        if can_bind(host, port):
            return port
    raise OSError(f"No usable port among {candidates}")
