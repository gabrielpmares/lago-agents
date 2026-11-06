"""MCP tools load when first needed: an agent with a fixed tool list keeps ToolSearch, without
which Claude Code sends every MCP tool's full definition on every turn."""

import unittest
from unittest import mock

import support

import config_store
import runner
import team


class ToolSearchTests(unittest.TestCase):
    def setUp(self):
        support.reset()

    def launch_tools(self, definition):
        """The --tools value in the launch script Lago's start writes for this definition."""
        with mock.patch.object(team, "_definition", return_value=definition), \
                mock.patch.object(runner, "is_running", return_value=False), \
                mock.patch.object(runner, "new_session", return_value=(True, "")) as new_session:
            team.start(config_store.ORCHESTRATOR_ID)
        script = new_session.call_args.args[1].read_text()
        return script.split("--tools ")[1].split(" ")[0].split(",") if "--tools " in script else None

    def test_a_fixed_tool_list_keeps_tool_search(self):
        tools = self.launch_tools({"name": "orchestrator", "body": "", "tools": ["Read", "Glob"]})
        self.assertEqual(tools, ["Read", "Glob", "Skill", "ToolSearch"])

    def test_listed_once_when_the_definition_names_it(self):
        tools = self.launch_tools({"name": "orchestrator", "body": "", "tools": ["ToolSearch", "Read"]})
        self.assertEqual(tools.count("ToolSearch"), 1)

    def test_no_fixed_list_is_left_alone(self):
        self.assertIsNone(self.launch_tools({"name": "orchestrator", "body": "", "tools": ["*"]}))


if __name__ == "__main__":
    unittest.main()
