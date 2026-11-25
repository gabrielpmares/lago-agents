"""A pseudo-terminal on Windows (ConPTY), where Python has no pty module: a program started in
one, its output to read, its input to write, and its size. Windows 10 1809 or newer."""

import ctypes
import os
import subprocess
import threading
from ctypes import wintypes

PSEUDOCONSOLE = 0x20016  # PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE
EXTENDED_STARTUPINFO = 0x00080000
UNICODE_ENVIRONMENT = 0x00000400
USE_STD_HANDLES = 0x00000100
HPCON = wintypes.HANDLE

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEX(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFO), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


kernel32.CreatePipe.argtypes = [ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD]
kernel32.CreatePseudoConsole.argtypes = [COORD, wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(HPCON)]
kernel32.CreatePseudoConsole.restype = ctypes.c_long
kernel32.ResizePseudoConsole.argtypes = [HPCON, COORD]
kernel32.ResizePseudoConsole.restype = ctypes.c_long
kernel32.ClosePseudoConsole.argtypes = [HPCON]
kernel32.ClosePseudoConsole.restype = None
kernel32.InitializeProcThreadAttributeList.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                                       ctypes.POINTER(ctypes.c_size_t)]
kernel32.UpdateProcThreadAttribute.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p,
                                               ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p]
kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
kernel32.DeleteProcThreadAttributeList.restype = None
kernel32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL,
                                    wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p,
                                    ctypes.POINTER(PROCESS_INFORMATION)]
kernel32.ReadFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kernel32.WriteFile.argtypes = kernel32.ReadFile.argtypes
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]


def _check(ok):
    if not ok:
        raise ctypes.WinError(ctypes.get_last_error())


class Pty:
    """`argv` running in a pseudo-terminal of its own."""

    def __init__(self, argv, cols, rows, cwd=None, env=None):
        self.console, self.closed, self._lock = None, False, threading.Lock()
        child_in, self._in, self._out, child_out = (wintypes.HANDLE() for _ in range(4))
        _check(kernel32.CreatePipe(ctypes.byref(child_in), ctypes.byref(self._in), None, 0))
        _check(kernel32.CreatePipe(ctypes.byref(self._out), ctypes.byref(child_out), None, 0))
        console = HPCON()
        result = kernel32.CreatePseudoConsole(COORD(cols, rows), child_in, child_out, 0, ctypes.byref(console))
        kernel32.CloseHandle(child_in)  # the pseudo-console has its own copies
        kernel32.CloseHandle(child_out)
        if result != 0:
            kernel32.CloseHandle(self._in)
            kernel32.CloseHandle(self._out)
            raise OSError(f"Windows couldn't make a pseudo-terminal ({result & 0xffffffff:#x})")
        self.console = console
        try:
            self._start(argv, cwd, env)
        except OSError:
            kernel32.CloseHandle(self._out)  # first: closing the pseudo-console waits for its output to be taken
            kernel32.ClosePseudoConsole(console)
            kernel32.CloseHandle(self._in)
            raise
        # Reading only ends once the pseudo-console closes: that's when the program does.
        threading.Thread(target=self._wait, daemon=True).start()

    def _start(self, argv, cwd, env):
        size = ctypes.c_size_t()
        kernel32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        _check(kernel32.InitializeProcThreadAttributeList(attributes, 1, 0, ctypes.byref(size)))
        try:
            _check(kernel32.UpdateProcThreadAttribute(attributes, 0, PSEUDOCONSOLE, self.console,
                                                      ctypes.sizeof(HPCON), None, None))
            startup = STARTUPINFOEX()
            startup.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEX)
            startup.StartupInfo.dwFlags = USE_STD_HANDLES  # none given: ours may be redirected
            startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
            variables = sorted((env or os.environ).items(), key=lambda item: item[0].upper())
            block = "".join(f"{k}={v}\0" for k, v in variables) + "\0"
            info = PROCESS_INFORMATION()
            _check(kernel32.CreateProcessW(None, ctypes.create_unicode_buffer(subprocess.list2cmdline(argv)), None, None, False,
                                           EXTENDED_STARTUPINFO | UNICODE_ENVIRONMENT, ctypes.create_unicode_buffer(block),
                                           str(cwd) if cwd else None, ctypes.byref(startup), ctypes.byref(info)))
        finally:
            kernel32.DeleteProcThreadAttributeList(attributes)
        kernel32.CloseHandle(info.hThread)
        self.pid, self._process = info.dwProcessId, info.hProcess

    def _wait(self):
        kernel32.WaitForSingleObject(self._process, 0xffffffff)
        kernel32.CloseHandle(self._process)
        self._close_console()

    def _close_console(self):
        with self._lock:
            console, self.console = self.console, None
        if console is not None:
            kernel32.ClosePseudoConsole(console)

    def read(self):
        """The next output, b"" once it's over. One thread reads until the end: closing the
        pseudo-console waits for its output to be taken."""
        buffer, got = ctypes.create_string_buffer(65536), wintypes.DWORD()
        if not kernel32.ReadFile(self._out, buffer, 65536, ctypes.byref(got), None) or not got.value:
            kernel32.CloseHandle(self._out)
            return b""
        return buffer.raw[:got.value]

    def write(self, data):
        while data:
            if self.closed:
                raise OSError("That terminal closed")
            sent = wintypes.DWORD()
            _check(kernel32.WriteFile(self._in, data, len(data), ctypes.byref(sent), None))
            data = data[sent.value:]

    def resize(self, cols, rows):
        with self._lock:
            if self.console is not None:
                kernel32.ResizePseudoConsole(self.console, COORD(cols, rows))

    def close(self):
        """End the program in it, without waiting."""
        if self.closed:
            return
        self.closed = True
        kernel32.CloseHandle(self._in)
        threading.Thread(target=self._close_console, daemon=True).start()
