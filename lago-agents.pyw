"""Start Lago Agents on Windows: the Start menu shortcut install.ps1 makes runs this. The app gets
a hidden console of its own, which the programs it runs share: none of them opens a window."""

import os
import subprocess
import sys
from pathlib import Path

PYTHON = Path(sys.executable).with_name("python.exe")
APP = Path(__file__).resolve().parent / "lago" / "lago_agents.py"
subprocess.Popen([str(PYTHON), "-X", "utf8", str(APP), *sys.argv[1:]], cwd=Path.home(),
                 env={**os.environ, "PYTHONUTF8": "1"}, creationflags=subprocess.CREATE_NO_WINDOW)
