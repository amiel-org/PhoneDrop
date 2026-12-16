"""Entry point for PhoneDrop desktop application."""

from __future__ import annotations

import argparse
import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from phonedrop.desktop_ui import run_application


def main() -> None:
    parser = argparse.ArgumentParser(description="PhoneDrop LAN photo/video/camera drop tool")
    parser.add_argument("--headless", action="store_true", help="Run server without desktop window")
    parser.add_argument("--hide-console", action="store_true", help="Hide Windows console window for GUI mode")
    args = parser.parse_args()
    if args.hide_console and not args.headless:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    run_application(headless=args.headless)


if __name__ == "__main__":
    main()
