"""The parts of the computer that differ from one system to the next (Linux distributions,
macOS, and Windows through WSL), found rather than assumed: the app's window, opening a file or link, a terminal to open
a window in, the light or dark preference, a program that records the microphone, one that
plays a sound, a sandbox for setup scripts you didn't write, what a process is, the keyring
and background services.
"""

import json
import os
import plistlib
import re
import shutil
import signal
import stat
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from detach import DETACHED

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform == "win32"  # natively; in WSL it's IS_WSL


def _is_wsl():
    """Linux running in the Windows Subsystem for Linux (WSL 2 or 1)."""
    if sys.platform != "linux":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        return "microsoft" in Path("/proc/sys/kernel/osrelease").read_text().lower()
    except OSError:
        return False


# On Windows, Lago runs inside WSL: agents, tmux and the app are Linux; its window, the
# links and files it opens, terminal windows and secrets are Windows' (see WINDOWS below).
IS_WSL = _is_wsl()

# Terminals and how each runs a command line in a new window, most specific first.
# x-terminal-emulator is Debian and Ubuntu's choice of default.
TERMINALS = (
    ("ptyxis", ["--new-window", "-x"]),
    ("gnome-terminal", ["--window", "--", "sh", "-c"]),
    ("konsole", ["-e", "sh", "-c"]),
    ("xfce4-terminal", ["-x", "sh", "-c"]),
    ("kitty", ["sh", "-c"]),
    ("alacritty", ["-e", "sh", "-c"]),
    ("foot", ["sh", "-c"]),
    ("wezterm", ["start", "--", "sh", "-c"]),
    ("x-terminal-emulator", ["-e", "sh", "-c"]),
    ("xterm", ["-e", "sh", "-c"]),
)


def terminal_argv(command):
    """The argv that opens `command` (a shell command line) in a new terminal window, or None
    when no known terminal is installed. $TERMINAL wins when it's one we know how to drive.
    On macOS: iTerm if it's there, else Terminal."""
    if IS_MAC:
        quoted = command.replace("\\", "\\\\").replace('"', '\\"')
        if Path("/Applications/iTerm.app").exists():
            script = f'tell application "iTerm" to create window with default profile command "sh -c \\"{quoted}\\""'
        else:
            script = f'tell application "Terminal" to do script "{quoted}"\ntell application "Terminal" to activate'
        return ["osascript", "-e", script]
    if IS_WSL:
        return _windows_terminal_argv(command)
    if IS_WINDOWS:
        return _native_terminal_argv(command)
    preferred = os.path.basename(os.environ.get("TERMINAL", ""))
    for name, args in sorted(TERMINALS, key=lambda t: t[0] != preferred):
        path = shutil.which(name)
        if path:
            return [path, *args, command]
    return None


def color_scheme():
    """"dark", "light" or None: the desktop's preference, from the freedesktop setting that
    GNOME, KDE Plasma and others share, else GNOME's own; on macOS, its appearance."""
    if IS_MAC:
        try:
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True, text=True, timeout=3).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        return "dark" if "Dark" in out else "light"
    if IS_WSL or IS_WINDOWS:
        return _windows_color_scheme()
    try:
        out = subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                              "--object-path", "/org/freedesktop/portal/desktop", "--method",
                              "org.freedesktop.portal.Settings.Read", "org.freedesktop.appearance",
                              "color-scheme"], capture_output=True, text=True, timeout=3).stdout
        # "(<<uint32 1>>,)": 1 prefers dark, 2 prefers light, 0 has no preference
        if "uint32 1" in out:
            return "dark"
        if "uint32 2" in out:
            return "light"
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        scheme = subprocess.run(["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                                capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if "dark" in scheme:
        return "dark"
    if "light" in scheme:
        return "light"
    return None


def recorder_argv(rate, out):
    """The argv that records the microphone as 16-bit mono at `rate` Hz into `out`: a WAV
    file's path, or "-" for raw samples on stdout. SIGINT ends it with the file complete.
    PipeWire's pw-record, else PulseAudio's parecord, else ALSA's arecord; on macOS, ffmpeg
    (from the default input) or SoX's rec. None without any."""
    if IS_MAC:
        if shutil.which("ffmpeg"):
            return ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "avfoundation", "-i", ":0",
                    "-ac", "1", "-ar", str(rate)] + (["-f", "s16le", "-"] if out == "-" else ["-y", out])
        if shutil.which("rec"):
            return ["rec", "-q", "-c", "1", "-r", str(rate), "-b", "16"] + (["-t", "raw", "-"] if out == "-" else [out])
        return None
    if shutil.which("pw-record"):
        return ["pw-record", "--rate", str(rate), "--channels", "1", "--format", "s16", out]
    if shutil.which("parecord"):
        argv = ["parecord", f"--rate={rate}", "--channels=1", "--format=s16le"]
        return argv + (["--raw"] if out == "-" else ["--file-format=wav", out])  # stdout by default
    if shutil.which("arecord"):
        argv = ["arecord", "-q", "-f", "S16_LE", "-r", str(rate), "-c", "1"]
        return argv + (["-t", "raw"] if out == "-" else ["-t", "wav", out])
    return None


# Folders under your home a sandboxed script never sees, even when they're on your PATH.
PRIVATE = (".ssh", ".gnupg", ".config", ".claude", ".aws", ".kube", ".docker", ".netrc", ".password-store")


def sandbox_argv(argv, folder, env=None):
    """`argv` run inside bubblewrap, or None when it isn't installed. Inside, the script sees
    the system's programs read-only, the programs on your PATH (Node, uv...) read-only, the
    network, and `folder`, which is all it can write and is its home. Not your home folder,
    your keys, your config or your environment: only `env` (a dict) is set."""
    if IS_MAC:
        return _seatbelt_argv(argv, folder, env)
    if IS_WINDOWS:  # no counterpart
        return None
    bwrap = shutil.which("bwrap")
    if not bwrap:
        return None
    home, folder = Path.home(), Path(folder)
    args = [bwrap, "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc",
            "--ro-bind-try", "/opt", "/opt", "--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for top in ("bin", "lib", "lib64", "sbin"):  # merged /usr (most distributions): links; else the folder itself
        path = Path("/") / top
        if path.is_symlink():
            args += ["--symlink", os.readlink(path), str(path)]
        elif path.is_dir():
            args += ["--ro-bind", str(path), str(path)]
    path_dirs, bound = [], set()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        where = Path(entry).expanduser()
        if not where.is_absolute() or not where.is_dir():
            continue
        if where.is_relative_to(home):
            inside = where.relative_to(home)
            if not inside.parts or inside.parts[0] in PRIVATE:
                continue
            # A bin folder next to its lib (~/.npm-global, nvm's node) needs both.
            mount = where.parent if where.name == "bin" and (where.parent / "lib").is_dir() and where.parent != home / ".local" else where
            if mount not in bound:
                args += ["--ro-bind", str(mount), str(mount)]
                bound.add(mount)
        elif not str(where).startswith(("/usr", "/bin", "/sbin", "/opt")):
            continue
        path_dirs.append(str(where))
    return args + ["--bind", str(folder), str(folder), "--chdir", str(folder),
                   "--unshare-all", "--share-net", "--die-with-parent", "--new-session", "--clearenv",
                   "--setenv", "PATH", os.pathsep.join(dict.fromkeys(path_dirs + ["/usr/bin", "/bin"])),
                   "--setenv", "HOME", str(folder), "--setenv", "LANG", os.environ.get("LANG", "C.UTF-8"),
                   *[arg for name, value in (env or {}).items() for arg in ("--setenv", name, str(value))],
                   "--", *argv]


def _seatbelt_argv(argv, folder, env=None):
    """On macOS, its own sandbox (sandbox-exec): the script writes only its folder and the
    temporary folders, reads nothing private in your home (keys, config, Claude's and your
    browsers' data), and gets none of your environment. None without sandbox-exec."""
    if not shutil.which("sandbox-exec"):
        return None
    home, folder = Path.home().resolve(), Path(folder).resolve()
    quote = lambda path: '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
    private = [home / name for name in PRIVATE] + [home / "Library" / name for name in ("Keychains", "Cookies", "Mail", "Messages",
                                                                                         "Application Support", "Safari")]
    profile = "\n".join([
        "(version 1)", "(allow default)",
        f"(deny file-write* (subpath {quote(home)}))",
        f"(allow file-write* (subpath {quote(folder)}) (subpath \"/private/tmp\") (subpath \"/private/var/folders\") (literal \"/dev/null\"))",
        *[f"(deny file-read* (subpath {quote(p)}))" for p in private]])
    path = os.pathsep.join(dict.fromkeys([p for p in os.environ.get("PATH", "").split(os.pathsep)
                                          if p and not any(p.startswith(str(x)) for x in private)] + ["/usr/bin", "/bin"]))
    variables = {"PATH": path, "HOME": str(folder), "LANG": os.environ.get("LANG", "en_US.UTF-8"), **{k: str(v) for k, v in (env or {}).items()}}
    # It starts in its folder, as bubblewrap's --chdir does.
    return ["sandbox-exec", "-p", profile, "/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', "sh", str(folder),
            "/usr/bin/env", "-i", *[f"{k}={v}" for k, v in variables.items()], *argv]


# ---------------------------------------------------------------- opening things

def open_target(target):
    """Open a URL in the browser, or a file or folder in its usual app. True if it started."""
    if IS_WSL:
        return _windows_open(str(target))
    if IS_WINDOWS:
        return _native_open(target)
    command = ["open", str(target)] if IS_MAC else ["xdg-open", str(target)]
    try:
        subprocess.Popen(command, **DETACHED, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except OSError:
        return False


# The browsers that open a page as an app window (no tabs or address bar), with where macOS keeps them.
APP_BROWSERS = (
    ("google-chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    ("chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
    ("chromium-browser", None),
    ("microsoft-edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
    ("brave-browser", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
)


def open_url(url):
    """Open a web page in your browser (on Windows, Windows' default browser)."""
    if IS_WSL and _windows_open(url):
        return True
    return webbrowser.open(url)


def _app_browser():
    if IS_WSL or IS_WINDOWS:
        return _windows_app_browser()
    for name, mac_path in APP_BROWSERS:
        if IS_MAC and mac_path and Path(mac_path).exists():
            return mac_path
        if not IS_MAC and shutil.which(name):
            return shutil.which(name)
    return None


def app_window(url, profile_dir=None):
    """Show the app at `url` in a window of its own, and return once it closes: a native
    window when pywebview is installed (macOS's WebKit), else an app window of Chrome, Chromium,
    Edge or Brave with its own profile (on Windows, Windows' own Edge or Chrome). Without
    either, the default browser opens it and this returns at once: False."""
    webview = None
    if not IS_WSL:
        try:
            import webview  # pywebview: pip install pywebview
        except ImportError:
            webview = None
    if webview is not None:
        if IS_MAC:
            _mac_app_identity()
        webview.create_window("Lago Agents", url, width=1440, height=880, min_size=(900, 600))
        webview.start(private_mode=False)
        return True
    browser = _app_browser()
    profile = _window_profile(profile_dir)
    if browser and profile:
        try:
            subprocess.run([browser, f"--app={url}", f"--user-data-dir={profile}", "--no-first-run",
                            "--no-default-browser-check", "--window-size=1440,880"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        except OSError:
            pass
    open_url(url)
    return False


def _mac_app_identity():
    """The window's Python shows as Lago Agents in the Dock and the menu bar, with its icon
    (LAGO_APP_ICON, set by the app's launch script), instead of Python's name and rocket."""
    try:
        from AppKit import NSApplication, NSImage  # pyobjc, which pywebview brings on a Mac
        from Foundation import NSBundle
    except ImportError:
        return
    try:
        info = NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = info["CFBundleDisplayName"] = "Lago Agents"
        icon = os.environ.get("LAGO_APP_ICON", "")
        if icon and Path(icon).exists():
            image = NSImage.alloc().initWithContentsOfFile_(icon)
            if image is not None:
                NSApplication.sharedApplication().setApplicationIconImage_(image)
    except Exception:  # cosmetic: the window opens either way
        pass


def _window_profile(profile_dir=None):
    """The browser profile the app's window keeps (sign-ins, zoom), apart from yours. On Windows
    it's a Windows folder (%LOCALAPPDATA%\\lago-agents\\window): Edge and Chrome can't keep a
    profile in WSL's files."""
    if IS_WSL and not profile_dir:
        local = windows_env("LOCALAPPDATA")
        return local + "\\lago-agents\\window" if local else None
    profile = Path(profile_dir or Path.home() / ".local" / "state" / "lago-agents" / "window")
    if IS_WINDOWS and not profile_dir:
        profile = Path(os.environ["LOCALAPPDATA"]) / "lago-agents" / "window"
    profile.mkdir(parents=True, exist_ok=True)
    return str(profile)


def open_app_window(url):
    """Bring up another window on an app that's already running (a second launch)."""
    browser = _app_browser()
    if browser and (IS_WSL or IS_WINDOWS or not _has_pywebview()):
        profile = _window_profile()
        argv = [browser, f"--app={url}"] + ([f"--user-data-dir={profile}"] if (IS_WSL or IS_WINDOWS) and profile else [])
        try:
            subprocess.Popen(argv, **DETACHED, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except OSError:
            pass
    open_url(url)


def _has_pywebview():
    try:
        import webview  # noqa: F401
        return True
    except ImportError:
        return False


# ---------------------------------------------------------------- processes

def process_command(pid):
    """A process's command line as a list (empty when it's gone): /proc on Linux, ps elsewhere."""
    if IS_WINDOWS:
        line = _windows_process(pid).get("CommandLine") or ""
        return [quoted or plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', line)]
    proc = Path(f"/proc/{int(pid)}/cmdline")
    if proc.exists():
        try:
            return [part.decode(errors="replace") for part in proc.read_bytes().split(b"\0") if part]
        except OSError:
            return []
    try:
        out = subprocess.run(["ps", "-o", "command=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return []
    return out.split() if out else []


def process_name(pid):
    """A process's program name ("claude"), or "" when it's gone."""
    if IS_WINDOWS:
        return (_windows_process(pid).get("Name") or "").removesuffix(".exe")
    comm = Path(f"/proc/{int(pid)}/comm")
    if comm.exists():
        try:
            return comm.read_text().strip()
        except OSError:
            return ""
    try:
        out = subprocess.run(["ps", "-o", "comm=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return Path(out).name if out else ""


def process_start(pid):
    """When a process started, as a comparable token (so a reused pid isn't mistaken for it),
    or None when it's gone."""
    if IS_WINDOWS:
        return _windows_process(pid).get("Started") or None
    stat = Path(f"/proc/{int(pid)}/stat")
    if stat.exists():
        try:
            return stat.read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out or None


def process_alive(pid):
    """Whether a process is still running."""
    if IS_WINDOWS:  # os.kill(pid, 0) there sends Ctrl+C
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return code.value == 259  # STILL_ACTIVE
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def end_group(pid, sig):
    """Signal a process started DETACHED and what it started (`sig` None: kill them)."""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/pid", str(int(pid)), "/t", "/f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    os.killpg(pid, signal.SIGKILL if sig is None else sig)


def claude_processes():
    """Claude Code processes of yours: [{"pid", "cwd", "args" (list), "started", "lago"}] where
    "lago" says Lago Agents started it (LAGO_AGENT_ID in its environment)."""
    if IS_WINDOWS:
        return _windows_claude_processes()
    uid, found = os.getuid(), []
    if Path("/proc").is_dir() and not IS_MAC:
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if proc.stat().st_uid != uid or (proc / "comm").read_text().strip() != "claude":
                    continue
                found.append({"pid": int(proc.name), "cwd": os.readlink(proc / "cwd"),
                              "args": [a.decode(errors="replace") for a in (proc / "cmdline").read_bytes().split(b"\0") if a],
                              "started": proc.stat().st_mtime, "lago": b"LAGO_AGENT_ID=" in (proc / "environ").read_bytes()})
            except OSError:
                continue
        return found
    try:  # macOS: ps for the processes (with their environment, `eww`), lsof for each one's folder
        out = subprocess.run(["ps", "-x", "-o", "pid=,etime=,command=", "-ww", "-E"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        pid, etime, command = parts
        words = command.split()
        if not words or Path(words[0]).name != "claude":
            continue
        try:
            listing = subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"], capture_output=True, text=True, timeout=5).stdout
            cwd = next((l[1:] for l in listing.splitlines() if l.startswith("n")), "")
        except (OSError, subprocess.TimeoutExpired):
            cwd = ""
        found.append({"pid": int(pid), "cwd": cwd, "args": [w for w in words if "=" not in w or w.startswith("-")],
                      "started": _etime_start(etime), "lago": "LAGO_AGENT_ID=" in command})
    return found


def _etime_start(etime):
    """ps's elapsed time ([[dd-]hh:]mm:ss) as the epoch second the process started."""
    import time
    days, _, clock = etime.rpartition("-")
    parts = [int(x) for x in clock.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    seconds = (int(days or 0) * 86400) + parts[0] * 3600 + parts[1] * 60 + parts[2]
    return time.time() - seconds


# ---------------------------------------------------------------- background services

class ServiceError(Exception):
    pass


SYSTEMD_DIR = Path.home() / ".config" / "systemd" / "user"
LAUNCH_DIR = Path.home() / "Library" / "LaunchAgents"
LAUNCH_LOGS = Path.home() / "Library" / "Logs" / "lago-agents"


def _label(name):
    return "com.lago-agents." + name.removesuffix(".service").removeprefix("lago-agents-")


def service_path(name):
    """Where a service's definition lives: a systemd user unit, or a launchd agent's plist."""
    return LAUNCH_DIR / f"{_label(name)}.plist" if IS_MAC else SYSTEMD_DIR / name


def service_write(name, argv, description, env=None, restart="always", after=""):
    """Define a service of yours that runs `argv` while you're logged in, restarting when it
    stops (`restart`: "always" or "on-failure"). It follows this checkout and this PATH."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(env or {})}
    path = service_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    if IS_MAC:
        LAUNCH_LOGS.mkdir(parents=True, exist_ok=True)
        log = str(LAUNCH_LOGS / f"{_label(name).rsplit('.', 1)[-1]}.log")
        plist = {"Label": _label(name), "ProgramArguments": [str(a) for a in argv], "EnvironmentVariables": env,
                 "RunAtLoad": True, "KeepAlive": True if restart == "always" else {"SuccessfulExit": False},
                 "ThrottleInterval": 10, "ProcessType": "Background", "StandardOutPath": log, "StandardErrorPath": log}
        path.write_bytes(plistlib.dumps(plist))
        return path
    quoted = " ".join(f'"{a}"' if " " in str(a) else str(a) for a in argv)
    lines = ["[Unit]", f"Description={description}"] + ([f"After={after}"] if after else []) + [
        "", "[Service]", f"ExecStart={quoted}"] + [f'Environment="{k}={v}"' for k, v in env.items()] + [
        f"Restart={restart}", "RestartSec=10", "Nice=5", "", "[Install]", "WantedBy=default.target", ""]
    path.write_text("\n".join(lines))
    _systemctl("daemon-reload", check=False)
    return path


def _systemctl(*args, check=True):
    try:
        proc = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(f"Background services need systemd user services: {error}") from error
    if check and proc.returncode != 0:
        raise ServiceError(proc.stderr.strip() or f"systemctl {' '.join(args)} failed")
    return proc


def _launchctl(*args, check=True):
    try:
        proc = subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ServiceError(f"launchctl failed: {error}") from error
    if check and proc.returncode != 0:
        raise ServiceError(proc.stderr.strip() or f"launchctl {' '.join(args)} failed")
    return proc


def _domain():
    return f"gui/{os.getuid()}"


def service_enable(name, start=True):
    """Start a defined service now and with every login."""
    if IS_MAC:
        _launchctl("bootout", f"{_domain()}/{_label(name)}", check=False)  # reload a changed plist
        # bootout returns before the old process has gone, and bootstrapping meanwhile fails
        # ("Bootstrap failed: 5: Input/output error"), so give it a few seconds.
        for attempt in range(20):
            try:
                _launchctl("bootstrap", _domain(), str(service_path(name)))
                break
            except ServiceError:
                if attempt == 19:
                    raise
                time.sleep(0.25)
        _launchctl("enable", f"{_domain()}/{_label(name)}", check=False)
        return
    _systemctl("enable", *(["--now"] if start else []), name)


def service_disable(name, remove=False):
    """Stop a service and don't start it at login; `remove` deletes its definition too."""
    if IS_MAC:
        _launchctl("bootout", f"{_domain()}/{_label(name)}", check=False)
    else:
        _systemctl("disable", "--now", name, check=False)
    if remove:
        service_path(name).unlink(missing_ok=True)
        if not IS_MAC:
            _systemctl("daemon-reload", check=False)


def service_restart(name):
    if IS_MAC:
        if _launchctl("kickstart", "-k", f"{_domain()}/{_label(name)}", check=False).returncode != 0:
            service_enable(name)
        return
    _systemctl("restart", name)


def service_state(name):
    """{"active": running now, "enabled": starts at login}."""
    if IS_MAC:
        try:
            proc = _launchctl("print", f"{_domain()}/{_label(name)}", check=False)
        except ServiceError:
            return {"active": False, "enabled": False}
        loaded = proc.returncode == 0
        return {"active": loaded and "state = running" in proc.stdout, "enabled": loaded and service_path(name).exists()}
    try:
        active = _systemctl("is-active", name, check=False).stdout.strip()
        enabled = _systemctl("is-enabled", name, check=False).stdout.strip()
    except ServiceError:
        return {"active": False, "enabled": False}
    return {"active": active == "active", "enabled": enabled == "enabled"}


def services_available():
    """Whether this computer runs background services for you (systemd user services, or
    launchd on macOS)."""
    if IS_MAC:
        return shutil.which("launchctl") is not None
    try:
        return subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tailscale_cli():
    """Tailscale's command: on PATH (Linux, Homebrew), else inside the Mac app."""
    found = shutil.which("tailscale")
    if found:
        return found
    app = Path("/Applications/Tailscale.app/Contents/MacOS/Tailscale")
    return str(app) if app.exists() else "tailscale"


# ---------------------------------------------------------------- Windows, natively
#
# Agents run in psmux (tmux for Windows, see runner.py) and their launch scripts in Git Bash,
# which Claude Code on Windows uses too.

def bash():
    """bash; on Windows, Git's. Not the one in System32, which is WSL's."""
    if not IS_WINDOWS:
        return "bash"
    candidates = [os.environ.get("CLAUDE_CODE_GIT_BASH_PATH")]
    git = shutil.which("git")
    if git:
        candidates += [parent / "bin" / "bash.exe" for parent in list(Path(git).resolve().parents)[:3]]
    candidates += [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git" / "bin" / "bash.exe"]
    for path in candidates:
        if path and Path(path).is_file():
            return str(path)
    raise FileNotFoundError("Git Bash wasn't found: install Git for Windows (https://git-scm.com)")


def shell():
    """The shell a command line of Lago's runs in."""
    return bash() if IS_WINDOWS else "sh"


def link(path, target):
    """Link `path` to `target`. Windows lets few people make symbolic links: there a folder
    becomes a junction and a file a hard link, which need no permission."""
    try:
        os.symlink(target, path, target_is_directory=os.path.isdir(target))
    except OSError:
        if not IS_WINDOWS:
            raise
        if os.path.isdir(target):
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            os.link(target, path)


def is_link(path):
    """A symbolic link or, on Windows, a junction."""
    if os.path.islink(path):
        return True
    try:
        return IS_WINDOWS and os.lstat(path).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except OSError:
        return False


# What Windows would run rather than show. Opening a file an agent made must never run it.
PROGRAMS = {".exe", ".com", ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".msi", ".msp", ".scr",
            ".hta", ".cpl", ".lnk", ".pif", ".reg", ".py", ".pyw", ".jar", ".url", ".msc", ".application", ".appref-ms"}


def rule_path(path):
    """A path as Claude Code's permission rules name it: on Windows, C:\\Users is /c/Users."""
    path = str(path)
    if IS_WINDOWS:
        path = re.sub(r"^([A-Za-z]):", lambda m: "/" + m.group(1).lower(), path.replace("\\", "/"))
    return path


def _native_open(target):
    try:
        if not re.match(r"https?://", str(target), re.I) and Path(target).suffix.lower().rstrip(". ") in PROGRAMS:
            subprocess.Popen(["explorer.exe", "/select,", str(Path(target))])  # show it in its folder
            return True
        os.startfile(str(target))
        return True
    except OSError:
        return False


def _native_terminal_argv(command):
    """A Windows Terminal window (else a console window) running `command` in Git Bash. It
    travels in a script that removes itself, not through Windows Terminal's quoting."""
    import tempfile
    fd, script = tempfile.mkstemp(prefix="lago-terminal-", suffix=".sh")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(f'rm -f "$0"\ncd\n{command}\n')
    inner = [bash(), Path(script).as_posix()]
    wt = shutil.which("wt.exe")
    return [wt, "-w", "new", *inner] if wt else [shutil.which("conhost.exe") or "conhost.exe", *inner]


def _powershell_json(script):
    try:
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                              "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script],
                             capture_output=True, encoding="utf-8", timeout=20, **DETACHED).stdout.strip()
        return json.loads(out) if out else []
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return []


PROCESS_FIELDS = ("ProcessId, ParentProcessId, Name, CommandLine, @{n='Started'; e={if ($_.CreationDate) "
                  "{([DateTimeOffset]$_.CreationDate).ToUnixTimeMilliseconds()}}}")


def _windows_process(pid):
    found = _powershell_json(f"Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}' | "
                             f"Select-Object {PROCESS_FIELDS} | ConvertTo-Json -Compress")
    return found if isinstance(found, dict) else {}


def _windows_claude_processes():
    """Windows doesn't tell a process's folder or environment: "cwd" is "", and "lago" is
    whether one of Lago's psmux sessions started it."""
    rows = _powershell_json(f"ConvertTo-Json -Compress @(Get-CimInstance Win32_Process | Select-Object {PROCESS_FIELDS})")
    by_pid = {row["ProcessId"]: row for row in rows}

    def lago(row):
        for _ in range(12):
            if "lago-agents" in (row.get("CommandLine") or "") and \
                    (row.get("Name") or "").lower() in ("psmux.exe", "tmux.exe", "pmux.exe", "bash.exe", "python.exe"):
                return True
            row = by_pid.get(row["ParentProcessId"])
            if not row:
                return False
        return False

    found = []
    for row in rows:
        if (row.get("Name") or "").lower() != "claude.exe":
            continue
        args = [quoted or plain for quoted, plain in re.findall(r'"([^"]*)"|(\S+)', row.get("CommandLine") or "")]
        found.append({"pid": row["ProcessId"], "cwd": "", "args": args, "started": (row.get("Started") or 0) / 1000,
                      "lago": lago(row)})
    return found


# ---------------------------------------------------------------- Windows, through WSL
#
# Lago runs in a WSL distribution (Ubuntu, Debian...), where tmux, Claude Code and the agents
# are; Windows' own programs are reachable from there (WSL interop): explorer.exe opens
# links and files, Edge or Chrome is the app's window (WSL forwards localhost to Windows),
# Windows Terminal opens terminal windows, and DPAPI (through PowerShell) keeps secrets.

WINDOWS_BROWSERS = (
    r"Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"Program Files\Microsoft\Edge\Application\msedge.exe",
    r"Program Files\Google\Chrome\Application\chrome.exe",
    r"Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
)


def windows_drive():
    """Where WSL mounts Windows' C: drive (/mnt/c unless wsl.conf moved it), or None."""
    try:
        out = subprocess.run(["wslpath", "-u", "C:\\"], capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    for candidate in (out, "/mnt/c"):
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    return None


def windows_program(name):
    """A Windows program by name ("powershell.exe"): on the PATH (WSL appends Windows' own), else
    in its usual folder. None without one."""
    found = shutil.which(name)
    if found:
        return found
    drive = windows_drive()
    if drive is None:
        return None
    for folder in (r"Windows\System32", r"Windows", r"Windows\System32\WindowsPowerShell\v1.0", r"Program Files\WSL"):
        path = drive.joinpath(*folder.split("\\"), name)
        if path.exists():
            return str(path)
    return None


def windows_env(name):
    """A Windows environment variable ("LOCALAPPDATA"), or "" when Windows can't be asked."""
    cmd = windows_program("cmd.exe")
    if not cmd:
        return ""
    drive = windows_drive()
    try:
        # From a Windows folder: cmd.exe warns about (and won't start in) a WSL one.
        out = subprocess.run([cmd, "/d", "/c", f"echo %{name}%"], capture_output=True, text=True, timeout=10,
                             cwd=str(drive) if drive else None).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "" if not out or out == f"%{name}%" else out.splitlines()[-1].strip()


def windows_path(path):
    """A WSL path as Windows sees it (\\\\wsl.localhost\\Ubuntu\\home\\... or C:\\...), or None."""
    try:
        proc = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else None


def _windows_open(target):
    """Open a link in Windows' default browser, or a file or folder in its Windows app.
    wslview (wslu) when it's installed, else explorer.exe."""
    if not re.match(r"[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("file:"):
        path = target[len("file://"):] if target.startswith("file://") else target
        target = windows_path(Path(path).expanduser()) or target
    wslview = shutil.which("wslview")
    command = [wslview, target] if wslview else [windows_program("explorer.exe") or "explorer.exe", target]
    try:
        subprocess.Popen(command, **DETACHED, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         cwd=str(windows_drive() or Path.home()))
        return True
    except OSError:
        return False


def _windows_app_browser():
    """Windows' Edge (always there on Windows 10 and 11), else Chrome or Brave."""
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\") if IS_WINDOWS else windows_drive()
    if drive is None:
        return None
    for relative in WINDOWS_BROWSERS:
        path = drive.joinpath(*relative.split("\\"))
        if path.exists():
            return str(path)
    return None


def _windows_color_scheme():
    """Windows' app mode (Settings, Personalization, Colors)."""
    reg = shutil.which("reg.exe") if IS_WINDOWS else windows_program("reg.exe")
    if not reg:
        return None
    try:
        out = subprocess.run([reg, "query", r"HKCU\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                              "/v", "AppsUseLightTheme"], capture_output=True, text=True, timeout=5,
                             cwd=str(windows_drive() or Path.home())).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"AppsUseLightTheme\s+REG_DWORD\s+0x([0-9a-f]+)", out, re.I)
    if not match:
        return None
    return "light" if int(match.group(1), 16) else "dark"


def _windows_terminal_argv(command):
    """A new Windows Terminal window (else a console window) running `command` in this WSL
    distribution. The command travels in a script file, not through Windows' quoting rules
    (or Windows Terminal's, where ";" starts another tab); the script removes itself."""
    import tempfile
    wsl = windows_program("wsl.exe")
    if not wsl:
        return None
    fd, script = tempfile.mkstemp(prefix="lago-terminal-", suffix=".sh")
    with os.fdopen(fd, "w") as handle:
        handle.write(f'rm -f "$0"\ncd\n{command}\n')
    distro = os.environ.get("WSL_DISTRO_NAME")
    inner = [wsl, *(["-d", distro] if distro else []), "-e", "sh", script]
    wt = windows_program("wt.exe")
    if wt:
        return [wt, "-w", "new", *inner]
    conhost = windows_program("conhost.exe")
    return [conhost, *inner] if conhost else None


def wsl_keep_alive(socket="lago-agents"):
    """Keep this WSL distribution running while the app is open or agents are at work.
    WSL stops a distribution soon after the last Windows program using it ends, which
    would stop every agent with it once the window closes. A hidden Windows process waits
    in the distribution instead, as long as Lago's tmux server has sessions, so agents
    keep working as they do on Linux and macOS. One at a time (flock). False when it can't."""
    if not IS_WSL:
        return False
    powershell, wsl = windows_program("powershell.exe"), windows_program("wsl.exe")
    if not powershell or not wsl or not shutil.which("flock"):
        return False
    import config_store
    lock = config_store.STATE_DIR / "wsl-keep-alive.lock"
    app = config_store.STATE_DIR / "app-server.json"
    # Waits while the app is open (its state file) or tmux has sessions; checks once a minute.
    loop = (f"sleep 60; while [ -e '{app}' ] || tmux -L {socket} has-session 2>/dev/null; "
            f"do sleep 60; done")
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    arguments = ([f"-d {distro}"] if distro else []) + [f"-e flock -n {lock} sh -c \"{loop}\""]
    # Start-Process: a Windows process of its own, hidden, that outlives this one.
    ps_quote = lambda text: "'" + text.replace("'", "''") + "'"  # noqa: E731
    script = (f"Start-Process -WindowStyle Hidden -FilePath {ps_quote(wsl)} "
              f"-ArgumentList {ps_quote(' '.join(arguments))}")
    try:
        subprocess.Popen([powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **DETACHED,
                         cwd=str(windows_drive() or Path.home()))
        return True
    except OSError:
        return False
