"""The Lago sync server: sign-in by emailed code, newest change wins, and the limits that
keep one fixed-size server fair to many people."""

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from lago_sync import app as sync  # noqa: E402

MB = 1024 * 1024


class SyncServerTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.sent = {}
        patcher = mock.patch.object(sync, "send_code", side_effect=lambda email, code: self.sent.__setitem__(email, code))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client = TestClient(sync.create_app(Path(self.folder.name)))

    def sign_in(self, email="me@example.com", device="Linux PC"):
        self.assertEqual(self.client.post("/auth/start", json={"email": email}).status_code, 200)
        answer = self.client.post("/auth/verify", json={"email": email, "code": self.sent[email], "device": device})
        self.assertEqual(answer.status_code, 200, answer.text)
        return {"Authorization": f"Bearer {answer.json()['token']}"}

    def push(self, auth, *records):
        answer = self.client.post("/sync/push", headers=auth, json={"records": [
            {"key": key, "data": data, "updated": updated, "device": "d"} for key, data, updated in records]})
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()

    def pull(self, auth, since=0):
        return self.client.get(f"/sync/pull?since={since}", headers=auth).json()

    # ---------------------------------------------------------------- sign-in

    def test_a_code_signs_in_once(self):
        self.client.post("/auth/start", json={"email": "Me@Example.com"})
        code = self.sent["me@example.com"]
        answer = self.client.post("/auth/verify", json={"email": "me@example.com", "code": code})
        self.assertIn("token", answer.json())
        again = self.client.post("/auth/verify", json={"email": "me@example.com", "code": code})
        self.assertEqual(again.status_code, 400)

    def test_wrong_codes_run_out(self):
        self.client.post("/auth/start", json={"email": "me@example.com"})
        right = self.sent["me@example.com"]
        wrong = "000000" if right != "000000" else "111111"
        for _ in range(sync.CODE_ATTEMPTS):
            self.assertEqual(self.client.post("/auth/verify", json={"email": "me@example.com", "code": wrong}).status_code, 400)
        late = self.client.post("/auth/verify", json={"email": "me@example.com", "code": right})
        self.assertEqual(late.status_code, 400)
        self.assertIn("expired", late.json()["detail"])

    def guess_wrong(self, email, times):
        """Wrong codes for `email`, asking for a new code whenever one runs out."""
        answers = []
        for n in range(times):
            if n % sync.CODE_ATTEMPTS == 0:
                self.client.post("/auth/start", json={"email": email})
            wrong = "000000" if self.sent[email] != "000000" else "111111"
            answers.append(self.client.post("/auth/verify", json={"email": email, "code": wrong}))
        return answers

    def test_wrong_codes_lock_the_email_for_a_day(self):
        answers = self.guess_wrong("me@example.com", sync.WRONG_CODES_PER_DAY)
        self.assertEqual([a.status_code for a in answers[:-1]], [400] * (sync.WRONG_CODES_PER_DAY - 1))
        self.assertEqual(answers[-1].status_code, 429)
        # Locked: no new code is sent, and the last one sent no longer works.
        last = self.sent["me@example.com"]
        self.assertEqual(self.client.post("/auth/start", json={"email": "me@example.com"}).status_code, 429)
        self.assertEqual(self.sent["me@example.com"], last)
        self.assertEqual(self.client.post("/auth/verify", json={"email": "me@example.com", "code": last}).status_code, 429)
        # Other emails, and computers already signed in, carry on.
        self.sign_in("you@example.com")
        # A restart doesn't forgive, but the next day does.
        self.client = TestClient(sync.create_app(Path(self.folder.name)))
        self.assertEqual(self.client.post("/auth/start", json={"email": "me@example.com"}).status_code, 429)
        later = time.time() + 86400 + 1
        with mock.patch.object(sync.time, "time", return_value=later):
            self.sign_in()

    def test_signing_in_clears_the_wrong_codes(self):
        self.guess_wrong("me@example.com", sync.WRONG_CODES_PER_DAY - 1)
        self.sign_in()
        self.assertEqual([a.status_code for a in self.guess_wrong("me@example.com", sync.WRONG_CODES_PER_DAY - 1)],
                         [400] * (sync.WRONG_CODES_PER_DAY - 1))

    def test_a_made_up_cloudflare_header_isnt_believed(self):
        for n in range(sync.CODES_PER_IP_PER_HOUR):
            self.client.post("/auth/start", json={"email": f"a{n}@example.com"}, headers={"CF-Connecting-IP": f"10.0.0.{n}"})
        answer = self.client.post("/auth/start", json={"email": "b@example.com"}, headers={"CF-Connecting-IP": "10.0.1.1"})
        self.assertEqual(answer.status_code, 429)

    def test_codes_are_rate_limited_per_email(self):
        for _ in range(sync.CODES_PER_EMAIL_PER_HOUR):
            self.client.post("/auth/start", json={"email": "me@example.com"})
        self.assertEqual(self.client.post("/auth/start", json={"email": "me@example.com"}).status_code, 429)

    def test_no_token_no_data(self):
        self.assertEqual(self.client.get("/sync/pull").status_code, 401)
        self.assertEqual(self.client.get("/sync/pull", headers={"Authorization": "Bearer nope"}).status_code, 401)

    # ---------------------------------------------------------------- syncing

    def test_another_computer_gets_the_change(self):
        linux, windows = self.sign_in(device="Linux PC"), self.sign_in(device="Windows PC")
        self.push(linux, ("settings:voice", {"voice": "kokoro:pm_alex"}, 100.0), ("settings:auto_switch", False, 100.0),
                  ("memory:threads.md", "# Where things stand\n", 100.0))
        pulled = self.pull(windows)
        self.assertEqual({r["key"]: r["data"] for r in pulled["records"]},
                         {"settings:voice": {"voice": "kokoro:pm_alex"}, "settings:auto_switch": False, "memory:threads.md": "# Where things stand\n"})
        self.assertEqual(self.pull(windows, pulled["cursor"])["records"], [])

    def test_newest_change_wins(self):
        auth = self.sign_in()
        self.push(auth, ("settings:voice", {"v": "new"}, 200.0))
        answer = self.push(auth, ("settings:voice", {"v": "old"}, 100.0))
        self.assertEqual(answer["stale"], ["settings:voice"])
        self.assertEqual(self.pull(auth)["records"][0]["data"], {"v": "new"})

    def test_a_clock_far_ahead_cannot_win_forever(self):
        auth = self.sign_in()
        self.push(auth, ("settings:voice", {"v": "future"}, time.time() + 10 * 365 * 86400))
        self.push(auth, ("settings:voice", {"v": "later"}, time.time() + sync.CLOCK_SLACK + 60))
        self.assertEqual(self.pull(auth)["records"][0]["data"], {"v": "later"})

    def test_deletions_reach_other_computers(self):
        auth = self.sign_in()
        self.push(auth, ("agent:reviewer", {"md": "x"}, 1.0))
        self.push(auth, ("agent:reviewer", None, 2.0))
        record = self.pull(auth)["records"][0]
        self.assertIsNone(record["data"])
        self.assertEqual(self.client.get("/account", headers=auth).json()["counts"]["agent"], 0)

    def test_only_known_kinds_and_safe_names(self):
        auth = self.sign_in()
        answer = self.push(auth, ("secret:anthropic", "sk-...", 1.0), ("skill:../etc/passwd", "x", 1.0),
                           ("skill:logo/.hidden", "x", 1.0), ("skill:logo/SKILL.md", "# Logo", 1.0))
        self.assertEqual(answer["accepted"], 1)
        self.assertEqual(len(answer["refused"]), 3)

    # ---------------------------------------------------------------- limits

    def test_a_record_over_the_limit_waits(self):
        auth = self.sign_in()
        answer = self.push(auth, ("skill:logo/big.svg", "x" * (sync.RECORD_LIMIT + 1), 1.0))
        self.assertEqual(answer["waiting"], [{"key": "skill:logo/big.svg", "reason": "too_large"}])

    def test_a_full_account_still_syncs_settings_and_memory(self):
        auth = self.sign_in()
        with mock.patch.dict(os.environ, {"LAGO_SYNC_FREE_QUOTA_MB": "0.5", "LAGO_SYNC_CORE_EXTRA_MB": "0.3"}):
            chunk = "x" * 200_000
            answer = self.push(auth, ("agent:a", chunk, 1.0), ("agent:b", chunk, 1.0), ("agent:c", chunk, 1.0))
            self.assertEqual(answer["accepted"], 2)
            self.assertEqual(answer["waiting"], [{"key": "agent:c", "reason": "full"}])
            answer = self.push(auth, ("memory:threads.md", "y" * 150_000, 1.0))
            self.assertEqual(answer["accepted"], 1)
            answer = self.push(auth, ("memory:days", "z" * 200_000, 1.0), ("memory:more", "z" * 100_000, 1.0))
            self.assertEqual(answer["waiting"], [{"key": "memory:more", "reason": "full"}])
            # A change that doesn't grow the record always goes through.
            self.assertEqual(self.push(auth, ("agent:a", "small", 2.0))["accepted"], 1)

    def test_too_many_agents_wait_but_existing_ones_still_change(self):
        auth = self.sign_in()
        with mock.patch.dict(sync.LIMITED_KINDS, {"agent": 2}):
            answer = self.push(auth, ("agent:a", "1", 1.0), ("agent:b", "1", 1.0), ("agent:c", "1", 1.0))
            self.assertEqual(answer["waiting"], [{"key": "agent:c", "reason": "too_many_agents"}])
            answer = self.push(auth, ("agent:a/tests.json", ["t"], 1.0), ("agent:b", "22", 2.0))
            self.assertEqual(answer["accepted"], 2)

    def test_a_skill_counts_once_however_many_files(self):
        auth = self.sign_in()
        self.push(auth, ("skill:logo/SKILL.md", "#", 1.0), ("skill:logo/refs/a.md", "#", 1.0),
                  ("skill:animate", {"source": "github:me/animate@abc"}, 1.0))
        self.assertEqual(self.client.get("/account", headers=auth).json()["counts"], {"agent": 0, "skill": 2})

    def test_forgetting_frees_space_without_deleting_elsewhere(self):
        auth = self.sign_in()
        self.push(auth, ("skill:logo/SKILL.md", "x" * 1000, 1.0), ("skill:logo/b.md", "x" * 1000, 1.0),
                  ("agent:a", "1", 1.0))
        answer = self.client.post("/sync/forget", headers=auth, json={"groups": ["skill:logo"]}).json()
        self.assertEqual(answer["forgotten"], 2)
        self.assertLess(answer["used"], 100)
        self.assertEqual([r["key"] for r in self.pull(auth)["records"]], ["agent:a"])

    def test_accounts_are_kept_apart(self):
        mine, theirs = self.sign_in("me@example.com"), self.sign_in("them@example.com")
        self.push(mine, ("memory:about-you.md", "private", 1.0))
        self.assertEqual(self.pull(theirs)["records"], [])

    # ---------------------------------------------------------------- computers and the account

    def test_sign_out_a_lost_computer(self):
        linux = self.sign_in(device="Linux PC")
        lost = self.sign_in(device="Old laptop")
        devices = self.client.get("/account", headers=linux).json()["devices"]
        self.assertEqual({d["name"]: d["this"] for d in devices}, {"Linux PC": True, "Old laptop": False})
        laptop = next(d["id"] for d in devices if d["name"] == "Old laptop")
        self.assertEqual(self.client.post(f"/account/devices/{laptop}/signout", headers=linux).status_code, 200)
        self.assertEqual(self.client.get("/account", headers=lost).status_code, 401)
        self.assertEqual(self.client.get("/account", headers=linux).status_code, 200)

    def test_cannot_sign_out_someone_elses_computer(self):
        mine, theirs = self.sign_in("me@example.com"), self.sign_in("them@example.com")
        their_id = self.client.get("/account", headers=theirs).json()["devices"][0]["id"]
        self.assertEqual(self.client.post(f"/account/devices/{their_id}/signout", headers=mine).status_code, 404)

    def test_too_many_computers_drops_the_one_unused_longest(self):
        with mock.patch.object(sync, "MAX_DEVICES", 2):
            first = self.sign_in(device="one")
            self.sign_in(device="two")
            self.sign_in(device="three")
        self.assertEqual(self.client.get("/account", headers=first).status_code, 401)

    def test_delete_account_needs_the_email_and_removes_everything(self):
        auth = self.sign_in()
        self.push(auth, ("memory:about-you.md", "x", 1.0))
        self.assertEqual(self.client.post("/account/delete", headers=auth, json={"email": "other@x.com"}).status_code, 400)
        self.assertEqual(self.client.post("/account/delete", headers=auth, json={"email": "me@example.com"}).status_code, 200)
        self.assertEqual(self.client.get("/account", headers=auth).status_code, 401)
        again = self.sign_in()
        self.assertEqual(self.pull(again)["records"], [])


if __name__ == "__main__":
    unittest.main()
