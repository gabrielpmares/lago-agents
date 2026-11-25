"""Lago natively on Windows: its pseudo-terminal, locks, links and psmux sessions."""

import os
import shutil
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import support

import accounts
import desktop
import filelock
import runner
import toolrules


class LockTests(unittest.TestCase):
    def test_one_at_a_time(self):
        path = support.TMP / "one.lock"
        with open(path, "w") as first, open(path, "w") as second:
            filelock.lock(first)
            with self.assertRaises(BlockingIOError):
                filelock.lock(second, wait=False)
            first.close()
            filelock.lock(second, wait=False)


@unittest.skipUnless(support.WINDOWS, "about Windows")
class WindowsTests(unittest.TestCase):
    def setUp(self):
        support.reset()

    def test_the_utf8_copy_ends_with_the_first(self):
        code = (f"import sys; sys.path.insert(0, {str(support.APP)!r}); import config_store; config_store.utf8_mode(); "
                "import os, time; print(os.getpid(), sys.flags.utf8_mode, flush=True); time.sleep(60)")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
        proc = subprocess.Popen([sys.executable, "-c", code], env=env, stdout=subprocess.PIPE, text=True)
        pid, mode = proc.stdout.readline().split()
        self.assertEqual(mode, "1")
        self.assertNotEqual(int(pid), proc.pid)
        proc.kill()
        proc.wait()
        proc.stdout.close()
        for _ in range(50):
            if not desktop.process_alive(int(pid)):
                break
            time.sleep(0.1)
        self.assertFalse(desktop.process_alive(int(pid)))

    def test_bash_is_gits_not_wsls(self):
        self.assertNotIn("system32", desktop.bash().lower())
        out = subprocess.run([desktop.bash(), "-c", "uname -s"], capture_output=True, text=True).stdout
        self.assertRegex(out, "MINGW|MSYS")

    def test_a_process_is_asked_about_not_interrupted(self):
        proc = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
        self.assertTrue(desktop.process_alive(proc.pid))
        self.assertIsNone(proc.poll())
        proc.communicate(b"\n")
        self.assertFalse(desktop.process_alive(proc.pid))

    def test_folder_links_go_without_what_they_point_to(self):
        target = support.TMP / "shared" / "projects"
        target.mkdir(parents=True, exist_ok=True)
        (target / "kept.txt").write_text("yours")
        with mock.patch.object(accounts, "ACCOUNTS_DIR", support.TMP / "accounts"), \
                mock.patch.object(accounts, "config_dir", lambda account: support.TMP / "accounts" / account):
            folder = support.TMP / "accounts" / "work"
            folder.mkdir(parents=True)
            with mock.patch("os.symlink", side_effect=OSError("no privilege")):
                desktop.link(folder / "projects", target)
            self.assertTrue(desktop.is_link(folder / "projects"))
            self.assertEqual((folder / "projects" / "kept.txt").read_text(), "yours")
            accounts.remove("work")
            self.assertFalse(folder.exists())
        self.assertEqual((target / "kept.txt").read_text(), "yours")

    def test_programs_are_shown_not_run(self):
        with mock.patch("os.startfile") as start, mock.patch("subprocess.Popen") as popen:
            for name in ("x.bat", "x.EXE", "x.ps1", "x.lnk"):
                self.assertTrue(desktop.open_target(rf"C:\\w\\{name}"))
            start.assert_not_called()
            self.assertEqual(popen.call_count, 4)
            desktop.open_target(r"C:\w\notes.md")
            start.assert_called_once()

    def test_a_deny_rule_covers_every_spelling_of_a_path(self):
        toolrules.add("Read", "deny", pattern="*/.env")
        for path in (r"C:\w\.env", "C:/w/.env", r"c:\w\.ENV"):
            self.assertEqual(toolrules.decide("dev-qa", "Read", {"file_path": path})["decision"], "deny", path)

    def test_permission_rules_name_paths_as_claude_code_does(self):
        self.assertEqual(desktop.rule_path(r"C:\Users\me\x"), "/c/Users/me/x")

    def test_a_pseudo_terminal_shows_takes_and_ends(self):
        import win_pty
        pty = win_pty.Pty([sys.executable, "-c", "import os; print(os.get_terminal_size()); print('got', input())"], 90, 20)
        out = []

        def read():
            while data := pty.read():
                out.append(data)
        thread = threading.Thread(target=read)
        thread.start()
        pty.write(b"hello\r")
        thread.join(15)
        self.assertFalse(thread.is_alive())
        text = b"".join(out).decode()
        self.assertIn("columns=90", text)
        self.assertIn("got hello", text)
        pty.close()

    @unittest.skipUnless(os.path.isfile(runner.program()) or shutil.which(runner.program()), "psmux isn't installed")
    def test_a_session_runs_takes_text_and_outlives_whoever_watches(self):
        import win_pty
        with mock.patch.object(runner, "SOCKET", f"lago-test-{os.getpid()}"), mock.patch.object(runner, "tmux", support.REAL_TMUX):
            self.addCleanup(support.REAL_TMUX, "kill-server")
            folder = support.TMP / "with space"
            folder.mkdir(exist_ok=True)
            script = folder / "launch.sh"
            runner.write_script(script, "#!/usr/bin/env bash\nread -r line; echo \"said: $line\"; read -r _\n")
            ok, output = runner.new_session("a", script, folder)
            self.assertTrue(ok, output)
            time.sleep(3)
            pty = win_pty.Pty(runner.attach_argv("a"), 100, 30, cwd=Path.home(), env=runner._env())
            threading.Thread(target=lambda: all(iter(pty.read, b"")), daemon=True).start()
            time.sleep(2)
            self.assertEqual(runner.paste("a", "ol\u00e1 $HOME")[0], True)
            time.sleep(2)
            self.assertIn("said: ol\u00e1 $HOME", runner.capture("a"))
            pty.close()
            time.sleep(2)
            self.assertTrue(support.REAL_TMUX("has-session", "-t", "=la-a")[0])
            runner.kill("a")


if __name__ == "__main__":
    unittest.main()
