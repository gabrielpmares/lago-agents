"""The Lago account: two computers signed in to one account end up with the same settings,
memory, agents and skills; project folders, the first sign-in and the limits behave."""

import contextlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import support  # noqa: F401  (isolates the state folder)

import account_sync
import config_store


class FakeServer:
    """The sync server's rules (sync-server/lago_sync/app.py) in memory: newest change wins."""

    def __init__(self):
        self.records, self.seq, self.devices, self.max_agents = {}, 0, {}, 300

    def call(self, method, path, body=None, token=None, timeout=30):
        if path == "/auth/start":
            return {"sent": True}
        if path == "/auth/verify":
            assert body["code"] == "123456"
            token = f"token-{len(self.devices)}"
            self.devices[token] = f"dev{len(self.devices)}"
            return {"token": token, "email": body["email"], "device": self.devices[token], "has_data": bool(self.records)}
        if token not in self.devices:
            account_sync._signed_out_elsewhere()
            raise account_sync.SyncError("This computer was signed out. Sign in again.")
        if path == "/auth/signout":
            self.devices.pop(token)
            return {}
        if path == "/account":
            return {"email": "me@example.com", "used": 10, "quota": 5 << 20, "counts": self.counts(),
                    "limits": {"agent": 300, "skill": 200, "record": 262144},
                    "devices": [{"id": d, "name": d, "created": 0, "last_seen": 0} for d in self.devices.values()]}
        if path == "/sync/push":
            out = {"accepted": 0, "stale": [], "waiting": [], "refused": [], "used": 0, "quota": 5 << 20}
            for r in body["records"]:
                current = self.records.get(r["key"])
                if current and (current["updated"], current["device"]) >= (r["updated"], r["device"]):
                    out["stale"].append(r["key"])
                    continue
                kind, group = r["key"].split(":", 1)[0], r["key"].split(":", 1)[1].split("/")[0]
                if kind == "agent" and r["data"] is not None and group not in self.groups("agent") \
                        and len(self.groups("agent")) >= self.max_agents:
                    out["waiting"].append({"key": r["key"], "reason": "too_many_agents"})
                    continue
                self.seq += 1
                self.records[r["key"]] = {**r, "seq": self.seq}
                out["accepted"] += 1
            out["counts"] = self.counts()
            return out
        if path.startswith("/sync/pull"):
            since = int(path.split("since=")[1])
            rows = sorted((r for r in self.records.values() if r["seq"] > since), key=lambda r: r["seq"])
            return {"records": [{k: r[k] for k in ("key", "data", "updated", "device")} for r in rows],
                    "cursor": rows[-1]["seq"] if rows else since, "more": False}
        raise AssertionError(path)

    def groups(self, kind):
        return {k.split(":", 1)[1].split("/")[0] for k, r in self.records.items()
                if k.startswith(kind + ":") and r["data"] is not None}

    def counts(self):
        return {"agent": len(self.groups("agent")), "skill": len(self.groups("skill"))}


class Computer:
    """One computer's folders and keyring."""

    def __init__(self, root):
        self.root = Path(root)
        self.data, self.state, self.home = self.root / "data", self.root / "state", self.root / "home"
        for folder in (self.data, self.state, self.home):
            folder.mkdir(parents=True)
        self.keyring = {}
        self.write_config({"teams": {}, "agents": {}, "projects": {}})

    @contextlib.contextmanager
    def active(self):
        with mock.patch.object(config_store, "DATA_DIR", self.data), \
                mock.patch.object(config_store, "CONFIG_PATH", self.data / "config.json"), \
                mock.patch.object(config_store, "ORCHESTRATOR_DIR", self.state / "orchestrator"), \
                mock.patch.object(account_sync, "STATE_FILE", self.state / "account-sync.json"), \
                mock.patch.object(account_sync, "LOCK_PATH", self.state / "account-sync.lock"), \
                mock.patch.object(Path, "home", lambda: self.home), \
                mock.patch.object(account_sync, "_token", lambda: self.keyring.get("token")), \
                mock.patch.object(account_sync, "_store_token", lambda t: self.keyring.__setitem__("token", t)), \
                mock.patch.object(account_sync, "_clear_token", lambda: self.keyring.pop("token", None)):
            account_sync._account_cache.update(at=0, data=None)
            yield self

    def write_config(self, config):
        (self.data / "config.json").write_text(json.dumps(config))

    def config(self):
        return json.loads((self.data / "config.json").read_text())

    def file(self, relative, text=None, older=0):
        path = (self.state / "orchestrator" / "memory" / relative[7:]) if relative.startswith("memory/") else self.data / relative
        if text is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if older:
                os.utime(path, (time.time() - older, time.time() - older))
        return path


class AccountSyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.server = FakeServer()
        patcher = mock.patch.object(account_sync, "_call", self.server.call)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.a, self.b = Computer(Path(folder.name) / "linux"), Computer(Path(folder.name) / "windows")

    def sign_in_and_sync(self, computer):
        with computer.active():
            account_sync.start("me@example.com")
            account_sync.verify("me@example.com", "123456")
            return account_sync.sync()

    def sync(self, computer):
        with computer.active():
            return account_sync.sync()

    def test_a_new_computer_gets_everything_but_keeps_its_own_project_folders(self):
        self.a.write_config({"user_name": "Gabriel", "voice": {"voice": "kokoro:pm_alex"}, "projects": {"p": {"path": "/home/a/p"}},
                             "teams": {"mkt": {"name": "Marketing", "cwd": "~/projects/a-side"}}, "agents": {}})
        self.a.file("memory/threads.md", "# Where things stand\n")
        self.a.file("catalog/agents/reviewer.md", "---\nname: reviewer\n---\nReview.")
        self.a.file("claude-agents/architect.md", "# Architect")
        self.a.file("claude-skills/notes/SKILL.md", "---\nname: notes\n---\n")
        self.a.file("claude-skills/notes/logo.png").write_bytes(b"\x89PNG\0\0binary")
        self.sign_in_and_sync(self.a)

        self.b.write_config({"teams": {"mkt": {"name": "Old name", "cwd": "D:\\work\\mkt"}}, "agents": {}, "projects": {},
                             "voice": {"voice": "edge:default"}})  # fresh defaults: newer, but the account wins
        status = self.sign_in_and_sync(self.b)
        config = self.b.config()
        self.assertEqual(config["user_name"], "Gabriel")
        self.assertEqual(config["voice"], {"voice": "kokoro:pm_alex"})
        self.assertEqual(config["teams"]["mkt"], {"name": "Marketing", "cwd": "D:\\work\\mkt"})
        self.assertEqual(config["projects"], {})
        self.assertEqual(self.b.file("memory/threads.md").read_text(), "# Where things stand\n")
        self.assertTrue(self.b.file("catalog/agents/reviewer.md").exists())
        self.assertTrue((self.b.home / ".claude" / "agents" / "architect.md").exists())
        self.assertTrue((self.b.home / ".claude" / "skills" / "notes" / "SKILL.md").exists())
        self.assertFalse(self.b.file("claude-skills/notes/logo.png").exists())
        self.assertNotIn("settings:projects", self.server.records)
        self.assertIsNone(status["last_error"])

    def test_changes_and_deletions_go_both_ways(self):
        self.a.file("catalog/agents/reviewer.md", "v1")
        self.sign_in_and_sync(self.a)
        self.sign_in_and_sync(self.b)
        self.b.file("catalog/agents/reviewer.md", "v2")
        self.b.file("catalog/agents/writer.md", "new")
        self.sync(self.b)
        self.sync(self.a)
        self.assertEqual(self.a.file("catalog/agents/reviewer.md").read_text(), "v2")
        self.assertEqual(self.a.file("catalog/agents/writer.md").read_text(), "new")
        self.a.file("catalog/agents/writer.md").unlink()
        self.sync(self.a)
        self.sync(self.b)
        self.assertFalse(self.b.file("catalog/agents/writer.md").exists())

    def test_the_newer_change_wins_a_clash(self):
        self.a.file("memory/threads.md", "start")
        self.sign_in_and_sync(self.a)
        self.sign_in_and_sync(self.b)
        self.a.file("memory/threads.md", "older edit on A", older=60)
        self.b.file("memory/threads.md", "newer edit on B")
        self.sync(self.b)
        self.sync(self.a)
        self.assertEqual(self.a.file("memory/threads.md").read_text(), "newer edit on B")

    def test_a_day_written_on_both_computers_keeps_both(self):
        self.sign_in_and_sync(self.a)
        self.sign_in_and_sync(self.b)
        self.a.file("memory/days/2026-11-25.md", "## Morning on Linux\n")
        self.b.file("memory/days/2026-11-25.md", "## Afternoon on Windows\n")
        self.sync(self.a)
        self.sync(self.b)
        self.sync(self.a)
        for computer in (self.a, self.b):
            text = computer.file("memory/days/2026-11-25.md").read_text()
            self.assertIn("Morning on Linux", text)
            self.assertIn("Afternoon on Windows", text)

    def test_a_skill_from_github_travels_as_a_link(self):
        self.a.file("claude-skills/animate/SKILL.md", "big skill")
        self.a.file("claude-skills/animate/.source.json", json.dumps(
            {"repo": "https://github.com/me/skills", "commit": "abc1234", "path": "animate"}))
        self.sign_in_and_sync(self.a)
        self.assertEqual(self.server.records["skill:animate"]["data"],
                         {"source": {"repo": "https://github.com/me/skills", "commit": "abc1234", "path": "animate"}})
        self.assertNotIn("skill:animate/SKILL.md", self.server.records)
        installed = []
        with mock.patch.object(account_sync, "_install_skill", lambda name, link: installed.append((name, link))):
            self.sign_in_and_sync(self.b)
        self.assertEqual(installed[0][0], "animate")

    def test_a_skill_that_wont_install_is_shown_and_tried_later(self):
        self.a.file("claude-skills/animate/.source.json", json.dumps({"repo": "https://github.com/me/x", "commit": "abc1234"}))
        self.sign_in_and_sync(self.a)
        with mock.patch.object(account_sync, "_install_skill", side_effect=account_sync.SyncError("git isn't installed")):
            status = self.sign_in_and_sync(self.b)
        self.assertEqual(status["problems"][0]["key"], "skill:animate")
        self.assertIn("git", status["problems"][0]["error"])

    def test_a_link_must_be_https_at_a_commit(self):
        for link in ({"source": {"repo": "file:///etc", "commit": "abc1234"}},
                     {"source": {"repo": "https://github.com/me/x", "commit": "main; rm -rf"}},
                     {"source": {"repo": "https://github.com/me/x", "commit": "abc1234", "path": "../../.ssh"}}):
            with self.a.active(), self.assertRaises(account_sync.SyncError):
                account_sync._install_skill("x", link)

    def test_what_the_server_holds_back_waits_here(self):
        self.server.max_agents = 1
        self.a.file("catalog/agents/one.md", "1")
        self.a.file("catalog/agents/two.md", "2")
        status = self.sign_in_and_sync(self.a)
        self.assertEqual(status["waiting"], [{"key": "agent:two/agent.md", "reason": "too_many_agents"}])
        self.server.max_agents = 5
        self.assertEqual(self.sync(self.a)["waiting"], [])
        self.assertIn("agent:two/agent.md", self.server.records)

    def test_a_kind_switched_off_stays_here(self):
        self.a.file("memory/about-you.md", "private")
        with self.a.active():
            account_sync.set_kinds({"memory": False})
        self.sign_in_and_sync(self.a)
        self.assertNotIn("memory:about-you.md", self.server.records)
        with self.a.active():
            account_sync.set_kinds({"memory": True})
        self.sync(self.a)
        self.assertIn("memory:about-you.md", self.server.records)

    def test_signed_out_from_another_computer(self):
        self.sign_in_and_sync(self.a)
        self.server.devices.clear()
        with self.a.active():
            with self.assertRaises(account_sync.SyncError):
                account_sync.sync()
            status = account_sync.status()
        self.assertFalse(status["signed_in"])
        self.assertIn("signed out", status["last_error"])

    def test_nothing_lands_outside_its_folder(self):
        self.assertFalse(account_sync._valid("skill:../../.bashrc"))
        self.assertFalse(account_sync._valid("skill:x/../../y"))
        self.assertFalse(account_sync._valid("secret:anthropic"))
        self.assertTrue(account_sync._valid("skill:x/refs/a.md"))
        self.sign_in_and_sync(self.a)
        self.server.seq += 1
        self.server.records["skill:x/../../../evil"] = {"key": "skill:x/../../../evil", "data": "no", "updated": time.time(),
                                                        "device": "z", "seq": self.server.seq}
        self.sync(self.a)
        self.assertFalse((self.a.root / "evil").exists())
        self.assertFalse((self.a.data / "evil").exists())


if __name__ == "__main__":
    unittest.main()
