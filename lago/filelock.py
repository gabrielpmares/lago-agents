"""One process at a time holding a file, on every system: flock on Linux and macOS, a locked
byte of the file on Windows. Either way the lock goes when the file is closed or the process ends."""

import sys
import time

if sys.platform == "win32":
    import msvcrt

    OFFSET = 1 << 30  # past anything written there: a locked byte can't be read by others

    def _try(handle):
        handle.seek(OFFSET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def lock(handle, wait=True):
        """Lock an open file. Without `wait`, BlockingIOError when someone else has it."""
        while True:
            try:
                return _try(handle)
            except OSError as error:
                if not wait:
                    raise BlockingIOError(str(error)) from error
            time.sleep(0.05)
else:
    import fcntl

    def lock(handle, wait=True):
        """Lock an open file. Without `wait`, BlockingIOError when someone else has it."""
        fcntl.flock(handle, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
