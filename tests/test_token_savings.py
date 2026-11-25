"""Lago spends tokens only when it's worth a turn: progress news waits for his next message,
the status turn on opening the app comes once in a while, and his conversation restarts
before it gets heavy (every call re-reads all of it)."""

import contextlib
import io
import json
import time
import unittest
from unittest import mock

import support

import api
import config_store
import hub
import lago_hook
import memory
import notify

LAGO = config_store.ORCHESTRATOR_ID


class LaterNewsTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        self.ws = hub.create_workspace("demo", None, "Ship it")
        hub.update_workspace(self.ws, orchestrated=1)

    def report(self, kind, text, form=None):
        with mock.patch("voice.announce", return_value=""), mock.patch("team.pump") as pump:
            notify.report(self.ws, kind, text, form)
        return pump

    def test_progress_news_does_not_wake_him(self):
        pump = self.report("waiting", "The lead is waiting for the implementer.")
        self.report("update", "Step 2 of 4 done.")
        pump.assert_not_called()
        self.assertFalse(hub.has_inbox(LAGO))
        self.assertEqual(hub.take_inbox(LAGO), [])
        self.assertEqual(len(hub.events("workspace = ?", (self.ws,), limit=10)), 2)  # still in the app

    def test_what_needs_him_wakes_him_and_leaves_the_news_for_later(self):
        self.report("update", "Step 2 of 4 done.")
        pump = self.report("question", "Which database?")
        pump.assert_called_once()
        texts = hub.take_inbox(LAGO)
        self.assertEqual(len(texts), 1)
        self.assertIn("Which database?", texts[0])
        self.assertEqual(len(hub.take_later(LAGO)), 1)

    def test_the_news_goes_along_with_his_next_message_once(self):
        self.report("update", "Step 2 of 4 done.")
        self.report("waiting", "The lead waits for QA.")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lago_hook.on_event(LAGO, {"hook_event_name": "UserPromptSubmit", "prompt": "how is it going?"})
        context = json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Step 2 of 4 done.", context)
        self.assertLess(context.index("Step 2 of 4"), context.index("waits for QA"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            lago_hook.on_event(LAGO, {"hook_event_name": "UserPromptSubmit", "prompt": "and now?"})
        self.assertEqual(out.getvalue(), "")

    def test_a_lead_that_asks_something_still_wakes_him(self):
        pump = self.report("waiting", "The lead is waiting. Its last message: Deploy to staging or prod?")
        pump.assert_called_once()
        self.assertTrue(hub.has_inbox(LAGO))

    def test_a_pile_of_news_shows_the_latest(self):
        note = lago_hook.later_note([f"news {n}" for n in range(30)])
        self.assertIn("the latest 12 of 30", note)
        self.assertIn("news 29", note)
        self.assertNotIn("news 17\n", note + "\n")


class StatusTurnTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        for name in ("last-welcome", "last-status"):
            (config_store.STATE_DIR / name).unlink(missing_ok=True)

    def open_app(self):
        app = api.Api.__new__(api.Api)
        app.welcomed = False
        with mock.patch.object(api.onboarding, "needed", return_value=False), \
                mock.patch.object(api.voice, "say") as say, \
                mock.patch.object(api.voice, "quiet_now", return_value=False), \
                mock.patch.object(api, "_write_down_last_conversation"), \
                mock.patch.object(api, "_skip_permissions", return_value=False), \
                mock.patch.object(api.notify, "tell_orchestrator") as tell, \
                mock.patch("lago_mcp.tool_work_sessions", return_value=""), \
                mock.patch.object(api.open_tasks, "brief", return_value=""):
            app.welcome()
        return say.called, tell.called

    def test_the_status_turn_comes_once_in_a_while(self):
        self.assertEqual(self.open_app(), (True, True))
        (config_store.STATE_DIR / "last-welcome").write_text(str(time.time() - 3600))
        self.assertEqual(self.open_app(), (True, False))  # greeted aloud, no status turn
        (config_store.STATE_DIR / "last-welcome").write_text(str(time.time() - 3600))
        (config_store.STATE_DIR / "last-status").write_text(str(time.time() - api.STATUS_AGAIN_SECONDS - 1))
        self.assertEqual(self.open_app(), (True, True))


class FreshConversationTests(unittest.TestCase):
    def test_he_starts_fresh_at_100k(self):
        self.assertEqual(memory.NEW_CONVERSATION_TOKENS, 100_000)


if __name__ == "__main__":
    unittest.main()
