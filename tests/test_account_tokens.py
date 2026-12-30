"""Long-lived Claude account tokens (accounts.py): kept in the keyring, handed to `claude` as
CLAUDE_CODE_OAUTH_TOKEN, never written into a launch script."""

import os
import subprocess
import sys
import unittest
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

import support

import accounts
import config_store
import redact
import team
import token_usage

TOKEN = "sk-ant-oat01-" + "A1b2_C3d4-" * 8
OTHER = "sk-ant-oat01-" + "Z9y8_X7w6-" * 8
USAGE = "Current session: 12% used · resets 8:50pm (Europe/Lisbon)\nCurrent week (all models): 40% used"


def add_account(account_id="work"):
    config = config_store.load()
    config.setdefault("accounts", {})[account_id] = {"label": "Work"}
    config_store.save(config)
    return config_store.load()


class UsageReportTests(unittest.TestCase):
    def test_reads_how_far_into_the_window_and_the_year(self):
        limits = accounts.parse_usage(
            "Current session: 1% used · 3m of 5h · resets Dec 30, 9:30pm (Europe/Lisbon)\n"
            "Current week (all models): 96% used · day 5 of 7 · resets Jan 2, 2027, 3am (Europe/Lisbon)\n"
            "Current week (Opus): 7% used · day 5 of 7")["limits"]
        self.assertEqual([(l["window"], l["scope"], l["percent"], l["resets"]) for l in limits],
                         [("session", "", 1, "Dec 30, 9:30pm (Europe/Lisbon)"),
                          ("week", "all models", 96, "Jan 2, 2027, 3am (Europe/Lisbon)"),
                          ("week", "Opus", 7, "")])

    def test_reads_older_reports_too(self):
        self.assertEqual([(l["percent"], l["resets"]) for l in accounts.parse_usage(USAGE)["limits"]],
                         [(12, "8:50pm (Europe/Lisbon)"), (40, "")])

    def test_reset_dates_with_and_without_a_year(self):
        now = datetime(2026, 12, 30, 17, tzinfo=ZoneInfo("Europe/Lisbon")).timestamp()
        expected = datetime(2027, 1, 2, 3, tzinfo=ZoneInfo("Europe/Lisbon")).timestamp()
        for text in ("Jan 2, 2027, 3am (Europe/Lisbon)", "Jan 2, 3am (Europe/Lisbon)"):
            self.assertEqual(accounts.resets_at(text, now), expected)


class PriceTests(unittest.TestCase):
    def test_current_models_and_unknown_ones(self):
        usage = {"input_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000, "output_tokens": 1_000_000}
        for model, dollars in (("claude-opus-5-6", 24.2), ("claude-sonnet-5-6", 12.1),
                               ("claude-fable-5-2", 48.2), ("claude-opus-5", 30.5), ("", 24.2)):
            self.assertAlmostEqual(token_usage.cost(usage, model), dollars, msg=model)

    def test_haiku_costs_more_for_a_long_prompt(self):
        self.assertAlmostEqual(token_usage.cost({"input_tokens": 100_000}, "claude-haiku-5-5"), 0.01)
        self.assertAlmostEqual(token_usage.cost({"input_tokens": 200_000}, "claude-haiku-5-5"), 0.1)


class AccountTokenTests(unittest.TestCase):
    def setUp(self):
        support.reset()
        accounts.cache.forget("account:")

    def test_saved_in_the_keyring_not_the_config(self):
        config = add_account()
        accounts.save_token(config, "work", f"  {TOKEN}\n")
        self.assertEqual(accounts.token("work"), TOKEN)
        self.assertNotIn(TOKEN, config_store.CONFIG_PATH.read_text())
        info = accounts.token_info(config_store.load(), "work")
        self.assertAlmostEqual(info["expires_at"] - info["saved_at"], 365 * 86400)

    def test_refuses_what_isnt_a_token(self):
        config = add_account()
        for bad in ("", "sk-ant-api03-" + "a" * 40, "hello"):
            with self.assertRaises(accounts.AccountError):
                accounts.save_token(config, "work", bad)
        self.assertIsNone(accounts.token("work"))

    def test_env_carries_the_token_only_when_asked(self):
        config = add_account()
        self.assertNotIn(accounts.TOKEN_ENV, accounts.env("work"))
        accounts.save_token(config, "work", TOKEN)
        self.assertEqual(accounts.env("work")[accounts.TOKEN_ENV], TOKEN)
        self.assertNotIn(accounts.TOKEN_ENV, accounts.env("work", with_token=False))
        accounts.save_token(config_store.load(), "main", OTHER)
        self.assertEqual(accounts.env("main"), {accounts.TOKEN_ENV: OTHER})

    def test_claude_never_inherits_another_accounts_token(self):
        add_account()
        with mock.patch.dict(os.environ, {accounts.TOKEN_ENV: OTHER}), \
                mock.patch.object(subprocess, "run") as run:
            accounts._claude("work", "auth", "status")
        self.assertNotIn(accounts.TOKEN_ENV, run.call_args.kwargs["env"])

    def test_launch_script_reads_the_token_at_start(self):
        config = add_account()
        self.assertEqual(team._account_token_line("work"), f"unset {accounts.TOKEN_ENV}")
        accounts.save_token(config, "work", TOKEN)
        line = team._account_token_line("work")
        self.assertIn("vault.py", line)
        self.assertIn("--account work", line)
        self.assertNotIn(TOKEN, line)

    def test_vault_prints_the_export_line(self):
        import vault
        config = add_account()
        self.assertEqual(vault.account_export("work"), "")
        accounts.save_token(config, "work", TOKEN)
        self.assertEqual(vault.account_export("work"), f"export {accounts.TOKEN_ENV}='{TOKEN}'")

    def test_usage_falls_back_to_the_folder_login(self):
        """A setup token may not be allowed to read the plan's limits."""
        config = add_account()
        accounts.save_token(config, "work", TOKEN)

        def run(account_id, *args, with_token=True, **kw):
            out = "Error: missing scope user:profile" if with_token else USAGE
            return subprocess.CompletedProcess(args, 0, out, "")
        with mock.patch.object(accounts, "_claude", side_effect=run):
            self.assertEqual(accounts._usage("work")["limits"][0]["percent"], 12)

    def test_status_with_a_token_keeps_the_saved_email(self):
        config = add_account()
        config["accounts"]["work"]["email"] = "work@example.com"
        config_store.save(config)
        accounts.save_token(config_store.load(), "work", TOKEN)

        def status(account_id, with_token):
            if with_token:
                return {"logged_in": True, "email": "", "plan": "", "method": "oauth_token"}
            raise accounts.AccountError("login expired")
        with mock.patch.object(accounts, "_auth_status", side_effect=status):
            state = accounts._status("work")
        self.assertTrue(state["logged_in"] and state["token"])
        self.assertEqual(state["email"], "work@example.com")

    def test_hidden_on_screen_and_gone_with_the_account(self):
        config = add_account()
        accounts.save_token(config, "work", TOKEN)
        redact.forget()
        self.assertNotIn(TOKEN, redact.text(f"token is {TOKEN}"))
        accounts.clear_token(config_store.load(), "work")
        self.assertIsNone(accounts.token("work"))
        self.assertIsNone(accounts.token_info(config_store.load(), "work"))


    def test_finds_the_token_on_screen(self):
        screen = f"✓ Long-lived authentication token created successfully!\n\nYour OAuth token (valid for 1 year):\n\n{TOKEN}\n\nStore this token securely.\n"
        self.assertEqual(accounts.find_token(screen), TOKEN)
        self.assertIsNone(accounts.find_token("Opening browser to sign in…\nsk-ant-oat01-short\n"))

    def test_finds_a_token_wrapped_by_a_narrow_terminal(self):
        pieces = [TOKEN[:40], TOKEN[40:80], TOKEN[80:]]
        screen = "Your OAuth token (valid for 1 year):\n\n  " + "\n  ".join(pieces) + "\n\nStore this token securely.\n"
        self.assertEqual(accounts.find_token(screen), TOKEN)

    def test_saves_the_token_from_its_terminal(self):
        import runner
        add_account()
        with mock.patch.object(runner, "tmux", return_value=(True, f"token:\n{TOKEN}\n")) as tmux:
            self.assertTrue(accounts.capture_token("work"))
        self.assertIn(f"={runner.session_name('token-work')}:", tmux.call_args.args)
        self.assertEqual(accounts.token("work"), TOKEN)
        with mock.patch.object(runner, "tmux", return_value=(True, "Error: sign-in cancelled")):
            self.assertFalse(accounts.capture_token("main"))
        self.assertIsNone(accounts.token("main"))

    def test_token_command_saves_it_after_setup_token(self):
        command = accounts.token_command("work")
        self.assertTrue(command.startswith("claude setup-token\n"))
        self.assertIn("vault.py", command)
        self.assertIn("--capture-account work", command)


if __name__ == "__main__":
    unittest.main()
