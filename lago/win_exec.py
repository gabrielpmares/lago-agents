"""Run a program with the arguments in a JSON file: win_exec.py <args.json> [<first prompt file>].
For the launch scripts on Windows, where Git Bash would rewrite arguments that look like paths
(a prompt starting with /) on their way to a Windows program."""

import json
import signal
import shutil
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    argv = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if len(sys.argv) > 2:  # the prompt goes first: see team.start
        argv.insert(1, Path(sys.argv[2]).read_text(encoding="utf-8"))
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl+C is for the program
    sys.exit(subprocess.call([shutil.which(argv[0]) or argv[0], *argv[1:]]))
