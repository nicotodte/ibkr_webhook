import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import persist_env  # noqa: E402

FIELDS = ["webhook_secret", "journal_token", "telegram_bot_token", "telegram_chat_id", "ib_host", "ib_port",
          "state_file", "doji_risk_red_usd"]
ENV = {"WEBHOOK_SECRET": "s3cr$t x", "JOURNAL_TOKEN": "tok", "TELEGRAM_BOT_TOKEN": "1:a",
       "TELEGRAM_CHAT_ID": "55", "IB_USERID": "user", "IB_PASSWORD": "p'w", "DOMAIN": "x.example",
       "IB_HOST": "ib-gateway", "IB_PORT": "4004", "STATE_FILE": "/data/p.json", "PATH": "/bin",
       "DOJI_RISK_RED_USD": "", "HOME": "/root"}


class PersistEnv(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(), "bot.env")

    def test_keeps_the_deployment_values_and_the_gateway_login(self):
        self.assertTrue(persist_env.save(self.path, FIELDS, ENV))
        got = persist_env.read(self.path)
        self.assertEqual(got["WEBHOOK_SECRET"], "s3cr$t x")      # quoted and read back literally
        self.assertEqual(got["TWS_USERID"], "user")
        self.assertEqual(got["TWS_PASSWORD"], "p'w")
        self.assertEqual(got["DOMAIN"], "x.example")
        for key in ("IB_HOST", "IB_PORT", "STATE_FILE", "PATH", "HOME", "DOJI_RISK_RED_USD"):
            self.assertNotIn(key, got)

    def test_only_the_owner_can_read_it(self):
        persist_env.save(self.path, FIELDS, ENV)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_unchanged_values_are_not_rewritten(self):
        persist_env.save(self.path, FIELDS, ENV)
        self.assertFalse(persist_env.save(self.path, FIELDS, ENV))

    def test_a_restart_without_values_keeps_the_file(self):
        persist_env.save(self.path, FIELDS, ENV)
        self.assertFalse(persist_env.save(self.path, FIELDS, {"PATH": "/bin"}))
        self.assertEqual(persist_env.read(self.path)["IB_PASSWORD"], "p'w")

    def test_a_new_value_replaces_the_old_one(self):
        persist_env.save(self.path, FIELDS, ENV)
        self.assertTrue(persist_env.save(self.path, FIELDS, {**ENV, "IB_PASSWORD": "neu"}))
        got = persist_env.read(self.path)
        self.assertEqual((got["IB_PASSWORD"], got["TWS_PASSWORD"]), ("neu", "neu"))


if __name__ == "__main__":
    unittest.main()
