"""The crew (crew.py): every agent is one of a cast of AIs, given by its work, changeable."""

import unittest

import support

import api
import config_store
import crew
import hub
import team


class CrewTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        self.ws = hub.create_workspace("demo", None, "Demo task")
        hub.add_swarm_agent(f"w{self.ws}-implementer", self.ws, "demo", "implementer", "Implementer")
        hub.add_swarm_agent(f"w{self.ws}-code-reviewer", self.ws, "demo", "code-reviewer", "Reviewer")

    def test_each_agent_gets_the_character_for_its_work(self):
        out = crew.characters(config_store.load())
        self.assertEqual(out[config_store.ORCHESTRATOR_ID], "lago")
        self.assertEqual(out[config_store.conductor_id(self.ws)], "vector")
        self.assertEqual(out["dev-lead"], "vector")  # a team's lead
        self.assertEqual(out["dev-qa"], "probe")
        self.assertEqual(out[f"w{self.ws}-implementer"], "kernel")
        self.assertEqual(out[f"w{self.ws}-code-reviewer"], "lint")

    def test_unknown_work_falls_back_by_domain_then_to_patch(self):
        self.assertEqual(crew.default("x", {"swarm": True, "definition": "mystery"}, "research"), "query")
        self.assertEqual(crew.default("x", {"swarm": True, "definition": "mystery"}), "patch")

    def test_a_choice_covers_every_run_of_that_swarm_agent(self):
        crew.choose(f"w{self.ws}-implementer", "glyph")
        later = hub.create_workspace("demo", None, "Another task")
        hub.add_swarm_agent(f"w{later}-implementer", later, "demo", "implementer", "Implementer")
        out = crew.characters(config_store.load())
        self.assertEqual(out[f"w{self.ws}-implementer"], "glyph")
        self.assertEqual(out[f"w{later}-implementer"], "glyph")
        self.assertEqual(out[f"w{self.ws}-code-reviewer"], "lint")

    def test_the_catalog_shows_and_changes_the_same_choice(self):
        import agentdefs
        agentdefs.write_agent("translator", "Translator", "Translates documents.", prompt="Translate.", domain="meta")
        agentdefs.write_agent("implementer", "Implementer", "Writes the code.", prompt="Write it.", domain="development")
        listed = {a["id"]: a["character"] for a in api.Api(None).catalog()["agents"]}
        self.assertEqual(listed, {"translator": "glyph", "implementer": "kernel"})
        api.Api(None).set_catalog_character("implementer", "probe")
        self.assertEqual(crew.of(config_store.load(), f"w{self.ws}-implementer"), "probe")  # its runs follow
        api.Api(None).set_catalog_character("implementer", None)
        self.assertEqual(crew.of(config_store.load(), f"w{self.ws}-implementer"), "kernel")
        with self.assertRaises(api.ApiError):
            api.Api(None).set_catalog_character("nobody", "probe")

    def test_back_to_the_default_saves_nothing(self):
        crew.choose("dev-qa", "query")
        crew.choose("dev-qa", "probe")
        self.assertEqual(config_store.load().get("characters"), {})

    def test_lago_stays_lago_and_nobody_else_can_be_him(self):
        with self.assertRaises(ValueError):
            crew.choose(config_store.ORCHESTRATOR_ID, "kernel")
        with self.assertRaises(ValueError):
            crew.choose("dev-qa", "lago")
        with self.assertRaises(ValueError):
            crew.choose("dev-qa", "nobody")

    def test_the_teams_page_does_not_drop_choices(self):
        crew.choose("dev-qa", "lint")
        stale = config_store.load()
        stale.pop("characters")
        api.Api(None).save_config(stale)
        self.assertEqual(crew.of(config_store.load(), "dev-qa"), "lint")

    def test_the_temperament_reaches_the_agent_but_not_lago(self):
        config = config_store.load()
        prompt = team._system_prompt(config, "dev-qa", None)
        self.assertIn("## Your character", prompt)
        self.assertIn(crew.CAST["probe"]["manner"], prompt)
        lead = team._system_prompt(config, config_store.conductor_id(self.ws), None)
        self.assertIn(crew.CAST["vector"]["manner"], lead)
        self.assertEqual(crew.prompt_section(config, config_store.ORCHESTRATOR_ID), "")

    def test_every_character_has_its_sprites(self):
        folder = support.APP / "ui" / "crew"
        for cid in crew.CAST:
            self.assertTrue((folder / f"{cid}.png").is_file(), cid)
            for frame in crew.FRAMES.get(cid, ()):
                self.assertTrue((folder / f"{cid}-{frame}.png").is_file(), f"{cid}-{frame}")
        # Lago's other looks (personas.py), drawn the same way (app.js spriteFace)
        for name in ("chip", "chip-blink", "chip-talk", "chip-bulb", "atlas", "atlas-talk"):
            self.assertTrue((folder / f"{name}.png").is_file(), name)


if __name__ == "__main__":
    unittest.main()
