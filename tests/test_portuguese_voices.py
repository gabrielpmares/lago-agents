"""The Portuguese voices in Lago's settings: listed first, labelled, and kept when the
language they speak is the one chosen."""

import unittest
from unittest import mock

import support

import api
import config_store
import languages
import voice

PORTUGUESE = ["kokoro:pm_alex@pt", "kokoro:pm_santa@pt", "kokoro:pf_dora@pt", "piper:pt_BR-cadu-medium",
              "edge:pt-PT-DuarteNeural", "edge:pt-PT-RaquelNeural", "edge:pt-BR-AntonioNeural",
              "edge:pt-BR-FranciscaNeural", "edge:pt-BR-ThalitaMultilingualNeural"]


class PortugueseVoicesTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        with mock.patch("background.start_loops"):
            self.api = api.Api(None)

    def listed(self):
        with mock.patch.object(voice.Path, "exists", return_value=True), \
                mock.patch("voice.piper_ready", return_value=True), mock.patch("shutil.which", return_value=None):
            return voice.voices()

    def test_every_portuguese_voice_is_listed_first_with_its_country_and_language(self):
        found = self.listed()
        ids = [v["id"] for v in found]
        self.assertEqual(sorted(ids[:len(PORTUGUESE)]), sorted(PORTUGUESE))
        self.assertIn("kokoro:bm_george", ids)  # the English ones are still there, after
        by_id = {v["id"]: v for v in found}
        self.assertEqual(by_id["kokoro:pm_alex@pt"]["label"], "Alex (Portugal, offline)")
        self.assertEqual(by_id["piper:pt_BR-cadu-medium"]["label"], "Cadu (Brazil, offline)")
        self.assertEqual(by_id["edge:pt-PT-RaquelNeural"]["label"], "Raquel (Portugal, online)")
        self.assertEqual(by_id["edge:pt-BR-ThalitaMultilingualNeural"]["label"], "Thalita (Brazil, online)")
        self.assertEqual([by_id[v]["language"] for v in ("kokoro:pf_dora@pt", "edge:pt-PT-DuarteNeural",
                                                         "edge:pt-BR-AntonioNeural", "kokoro:bm_george")],
                         ["pt-pt", "pt-pt", "pt-br", ""])

    def test_the_women_are_women(self):
        self.assertEqual([v for v in PORTUGUESE if languages.woman(v)],
                         ["kokoro:pf_dora@pt", "edge:pt-PT-RaquelNeural", "edge:pt-BR-FranciscaNeural",
                          "edge:pt-BR-ThalitaMultilingualNeural"])

    def command(self, **settings):
        config = config_store.without_swarm(config_store.load())
        available = [{"id": v, "offline": True} for v in PORTUGUESE + ["kokoro:bm_george", "kokoro:bm_lewis"]]
        with mock.patch("voice.voices", return_value=available), \
                mock.patch.object(voice.Path, "exists", return_value=True), \
                mock.patch("voice.to_phone", return_value=False), mock.patch("features.on", return_value=True), \
                mock.patch("voice._remember"), mock.patch("subprocess.Popen") as popen:
            self.assertTrue(support.REAL_SAY("Olá", {**voice.settings(config), **settings}))
        return popen.call_args.args[0][-1]

    def test_a_voice_already_in_the_language_is_kept(self):
        command = self.command(voice="edge:pt-PT-DuarteNeural", fallback="kokoro:bm_lewis", language="pt-pt")
        self.assertIn("--voice edge:pt-PT-DuarteNeural ", command)
        self.assertIn("--fallback kokoro:pm_alex@pt ", command)  # not English Lewis reading Portuguese
        self.assertIn("--voice piper:pt_BR-cadu-medium ", self.command(voice="piper:pt_BR-cadu-medium", language="pt-br"))
        # Another language's voice is still replaced: Kokoro's Dora with Brazilian pronunciation.
        self.assertIn("--voice kokoro:pf_dora@pt-br ", self.command(voice="kokoro:pf_dora@pt", language="pt-br"))
        self.assertIn("--voice kokoro:pm_alex@pt ", self.command(voice="kokoro:bm_george", language="pt-pt", persona="lago"))
        self.assertIn("--voice kokoro:bm_george ", self.command(voice="kokoro:bm_george", language=""))

    def test_a_missing_english_voice_is_stood_in_for_by_an_english_one(self):
        with mock.patch("voice.voices", return_value=[{"id": v, "offline": False} for v in
                                                      ("edge:pt-PT-DuarteNeural", "edge:en-GB-RyanNeural")]), \
                mock.patch.object(voice.Path, "exists", return_value=False), \
                mock.patch("voice.to_phone", return_value=False), mock.patch("features.on", return_value=True), \
                mock.patch("voice._remember"), mock.patch("subprocess.Popen") as popen:
            self.assertTrue(support.REAL_SAY("Hello", {**voice.DEFAULTS, "voice": "kokoro:bm_george"}))
        self.assertIn("--voice edge:en-GB-RyanNeural ", popen.call_args.args[0][-1])

    def test_testing_a_portuguese_voice_speaks_portuguese(self):
        with mock.patch("voice.say", return_value=True) as say:
            self.api.test_voice({"voice": "edge:pt-BR-FranciscaNeural", "language": ""})
        text, settings = say.call_args.args[:2]
        self.assertEqual(settings["language"], "pt-br")
        self.assertIn("etapa do trabalho", text)
        with mock.patch("voice.say", return_value=True) as say:
            self.api.test_voice({"voice": "kokoro:bm_george", "language": ""})
        self.assertIn("a stage of the work", say.call_args.args[0])

    def test_the_filter_is_on_by_default_and_saved(self):
        self.assertTrue(voice.settings(config_store.load())["pt_only"])
        self.api.save_voice({**voice.settings(config_store.load()), "pt_only": False})
        self.assertFalse(voice.settings(config_store.load())["pt_only"])


if __name__ == "__main__":
    unittest.main()
