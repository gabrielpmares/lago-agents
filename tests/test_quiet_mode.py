"""Quiet (talk off) keeps Lago silent: replies, news, his own announcements and the greeting."""

import unittest
from unittest import mock

import support

import calls
import config_store
import lago_mcp
import voice


class QuietModeTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        config = config_store.load()
        config.setdefault("features", {})["voice"] = True
        config["voice"] = {**voice.settings(config), "enabled": True, "talk": False}
        config_store.save(config)

    def test_news_stays_silent_when_quiet(self):
        with mock.patch.object(voice, "say", return_value=True) as say:
            self.assertEqual(voice.announce(config_store.load(), "done", "Bookshelf"), "")
        say.assert_not_called()

    def test_reply_stays_silent_when_quiet(self):
        with mock.patch.object(voice, "say", return_value=True) as say, \
                mock.patch.object(calls, "active", return_value=False):  # on a call he always answers
            self.assertEqual(voice.speak_reply(config_store.load(), "Done.\n🔊 [done] All finished."), "")
        say.assert_not_called()

    def test_announce_tool_stays_silent_when_quiet(self):
        with mock.patch.object(voice, "say", return_value=True) as say:
            self.assertIn("quiet", lago_mcp.tool_announce("I need you"))
        say.assert_not_called()

    def test_news_speaks_when_talking(self):
        config = config_store.load()
        config["voice"]["talk"] = True
        with mock.patch.object(voice, "say", return_value=True) as say:
            self.assertTrue(voice.announce(config, "done", "Bookshelf"))
        say.assert_called_once()


if __name__ == "__main__":
    unittest.main()
