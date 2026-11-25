"""Starting a program that outlives this one and the terminal it runs in. DETACHED is for
subprocess.Popen: a session of its own; on Windows, a hidden console of its own (programs in a
terminal's console end with it, and one without a console would open a window).

outliving(argv) is for what an agent's session starts and must outlive: psmux, on Windows, ends
everything a session started, by who started whom. There the program is started by a copy of
this file that ends at once, so nothing leads back to the session. Elsewhere it's `argv` itself."""

import subprocess
import sys

DETACHED = {"start_new_session": True}
if sys.platform == "win32":
    DETACHED = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}


def outliving(argv):
    return [sys.executable, __file__, *argv] if sys.platform == "win32" else argv


if __name__ == "__main__":
    try:
        subprocess.Popen(sys.argv[1:], creationflags=DETACHED["creationflags"] | subprocess.CREATE_BREAKAWAY_FROM_JOB)
    except OSError:  # a job that lets nothing out
        subprocess.Popen(sys.argv[1:], **DETACHED)
