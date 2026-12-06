"""Punkt startowy: `uv run python -m gyvt` (albo dwuklik w start.bat)."""

from __future__ import annotations

import logging
import socket
import sys
import threading
import webbrowser

from . import __version__
from .config import DATA_DIR, load_config


def _port_in_use(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # polskie znaki w konsoli Windows
        except (AttributeError, ValueError):
            pass

    cfg = load_config()
    host, port = cfg["app"]["host"], int(cfg["app"]["port"])
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}"

    if _port_in_use("127.0.0.1", port):
        print(f"GetYourVidTogether już działa – otwieram {url}")
        webbrowser.open(url)
        return

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.FileHandler(DATA_DIR / "gyvt.log", encoding="utf-8"), logging.StreamHandler()],
    )

    import uvicorn

    from .app import app

    print(f"\n  GetYourVidTogether v{__version__}")
    print(f"  Panel: {url}")
    print("  Zamknij to okno (albo Ctrl+C), aby wyłączyć aplikację.\n")

    if cfg["app"].get("open_browser", True):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    uvicorn.run(app, host=host, port=port, log_level="warning")


if __name__ == "__main__":
    main()
