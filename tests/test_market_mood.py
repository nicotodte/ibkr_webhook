import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import journal  # noqa: E402
import market_mood  # noqa: E402


class MarketMoodTest(unittest.TestCase):
    def setUp(self):
        market_mood._cache.update(vix=None, prev=None, at=0.0)

    def test_parse_yahoo_meta(self):
        payload = {"chart": {"result": [{"meta": {"regularMarketPrice": 22.18, "chartPreviousClose": 20.73}}]}}
        self.assertEqual(market_mood.parse(payload), (22.18, 20.73))

    def test_columns_empty_without_data(self):
        self.assertEqual(market_mood.columns(), {"vix": "", "vix_chg_pct": ""})

    def test_columns_with_change(self):
        market_mood.update(22.0, 20.0, at=1000.0)
        self.assertEqual(market_mood.columns(now=1060.0), {"vix": 22.0, "vix_chg_pct": 10.0})

    def test_stale_value_is_dropped(self):
        market_mood.update(22.0, 20.0, at=1000.0)
        self.assertEqual(market_mood.columns(now=1000.0 + 16 * 60)["vix"], "")

    def test_journal_has_the_columns(self):
        for fields in (journal.SIGNAL_FIELDS, journal.TF_SIGNAL_FIELDS, journal.OTHER_ALERT_FIELDS):
            self.assertIn("vix", fields)
            self.assertIn("vix_chg_pct", fields)
        # the candle block stays the candle block
        self.assertNotIn("vix", journal.CANDLE_FIELDS)


if __name__ == "__main__":
    unittest.main()
