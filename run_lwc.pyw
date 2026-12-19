"""Launcher for Local War Cabinet.

Double-click this file, or use the Start Menu shortcut that install_lwc.ps1
creates. It starts the desktop application without a console window.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from lwc.ui.app import main  # noqa: E402

if __name__ == "__main__":
    main()
