"""Tier "test" (TEST Entdeckung 12.12., Hold Pine v63): own risk, no breadth,
no breakeven stop, mailed like a Doji, counted in the Doji stats."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from test_tradeflow_doji import alert, handlers, settings  # noqa: E402
import alert_mail  # noqa: E402
import journal  # noqa: E402


class TestTier(unittest.TestCase):
    def test_risk_and_breakeven(self):
        self.assertEqual(handlers._doji_risk("test"), settings.doji_risk_test_usd)
        self.assertEqual(handlers._doji_breakeven_r("test"), float("inf"))
        self.assertEqual(handlers._doji_breakeven_r("green"), settings.doji_breakeven_r)

    def test_alert_accepts_test_tier(self):
        self.assertEqual(alert(tier="test").tier, "test")

    def test_mail_kind(self):
        self.assertEqual(alert_mail.category("NOW  DOJI TEST Entdeckung 12.12.  ohne Level @ 77.24"), "doji")

    def test_stats_bucket(self):
        out = journal.stats([{"tier": "test", "net_pnl_usd": "10", "r_multiple": "2"}])
        self.assertIn("test", out)


if __name__ == "__main__":
    unittest.main()
