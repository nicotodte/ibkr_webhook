"""Ladder alerts that reach the bot before their entry is bought are kept and
applied right after the buy (BA 20.11., PEP 03.12.: the 0.843 alert came first)."""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))

from test_tf_journal import FakeIBKR, handlers, journal, position_store, run  # noqa: E402
from models import BotAlert  # noqa: E402
from config import settings  # noqa: E402


class LadderBuffer(unittest.TestCase):
    def setUp(self):
        run(position_store.delete("NVS"))
        handlers._pending_ladder.clear()
        for p in (os.environ["TF_TRADES_FILE"], os.environ["TF_SIGNALS_FILE"], os.environ["TF_LADDER_FILE"]):
            if os.path.exists(p):
                os.remove(p)
        self.ib = FakeIBKR()
        quote = SimpleNamespace(bid=99.99, ask=100.01, spread_pct=0.02, spread_pct_of_risk=2.0,
                                slippage_pct_of_risk=1.0)

        async def checks(alert, *a, **k):
            return SimpleNamespace(symbol="NVS"), 100, quote, 1.08, 50000.0

        self.patches = [
            mock.patch.object(handlers, "ibkr_client", self.ib),
            mock.patch.object(handlers, "_pretrade_checks", checks),
            mock.patch.object(handlers, "is_within_trading_hours", lambda *a, **k: True),
            mock.patch.object(handlers, "LADDER_REPLAY_IN_BACKGROUND", False),
            mock.patch.object(settings, "tf_ladder_position_wait_seconds", 0.0),
            mock.patch.object(settings, "tf_ladder_buffer_seconds", 600.0),   # off by default
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def a(self, event="entry", **kw):
        base = dict(secret="x", event=event, symbol="NVS", trade_id="42", entry=100.0, stop=99.0,
                    info="TF 0.9 R: 1 SL: 99 | Chart 15")
        base.update(kw)
        return BotAlert(**base)

    def be(self, tid="42"):
        return self.a("stop_to_breakeven", level="0.843", entry=None, stop=None, info=None, trade_id=tid)

    def lvl(self, level="0.786", new_stop=99.5):
        return self.a("level", level=level, new_stop=new_stop, entry=None, stop=None, info=None)

    def test_breakeven_before_the_entry_is_applied_after_the_buy(self):
        res = run(handlers.handle_stop_to_breakeven(self.be()))
        self.assertEqual(res["reason"], "no_open_position")
        self.assertEqual(run(handlers.handle_entry(self.a()))["status"], "submitted")
        st = run(position_store.get("NVS"))
        self.assertEqual(st.stop_price, st.entry_price)
        self.assertEqual(st.levels_hit, ["0.843=Stop auf Einstand"])
        self.assertEqual(handlers._pending_ladder, {})
        sig = journal.read_rows(os.environ["TF_SIGNALS_FILE"])
        self.assertIn("nachgeholt=ja", sig[-1]["detail"])

    def test_breakeven_and_a_level_are_applied_in_order(self):
        run(handlers.handle_stop_to_breakeven(self.be()))
        run(handlers.handle_level(self.lvl()))
        run(handlers.handle_entry(self.a()))
        st = run(position_store.get("NVS"))
        self.assertEqual(st.levels_hit, ["0.843=Stop auf Einstand", "0.786"])
        self.assertEqual(st.quantity, 50)
        self.assertEqual(st.stop_price, 99.5)
        self.assertEqual(self.ib.position, 50)
        self.assertEqual([o for o in self.ib.orders if o[0] == "SELL"], [("SELL", 50)])

    def test_alerts_of_another_trade_are_not_applied(self):
        run(handlers.handle_stop_to_breakeven(self.be(tid="7")))
        run(handlers.handle_entry(self.a()))
        st = run(position_store.get("NVS"))
        self.assertEqual(st.stop_price, 99.0)
        self.assertIn(("NVS", "7"), handlers._pending_ladder)

    def test_old_alerts_expire(self):
        with mock.patch.object(settings, "tf_ladder_buffer_seconds", 0.0):
            run(handlers.handle_stop_to_breakeven(self.be()))
        self.assertEqual(handlers._pending_ladder, {})
        run(handlers.handle_entry(self.a()))
        self.assertEqual(run(position_store.get("NVS")).stop_price, 99.0)

    def test_nothing_is_sold_while_ibkr_does_not_show_the_position(self):
        run(handlers.handle_stop_to_breakeven(self.be()))
        run(handlers.handle_level(self.lvl()))

        async def not_yet(symbol):
            return None

        with mock.patch.object(self.ib, "get_position", not_yet):
            run(handlers.handle_entry(self.a()))
        st = run(position_store.get("NVS"))
        self.assertEqual(st.status, "open")              # trade kept, not finalised
        self.assertEqual(st.stop_price, 99.0)
        self.assertEqual([o for o in self.ib.orders if o[0] == "SELL"], [])

    def test_off_by_default(self):
        self.assertEqual(type(settings).model_fields["tf_ladder_buffer_seconds"].default, 0.0)

    def test_a_level_whose_stop_is_above_the_market_changes_nothing(self):
        # VZ 09.12.: bought 47.89, "0.707 reached" from the signal candle, stop 48.00
        run(handlers.handle_entry(self.a()))

        async def quote(contract, *a, **k):
            return [SimpleNamespace(bid=99.2, ask=99.3)]

        self.ib.get_quote_samples = quote
        res = run(handlers.handle_level(self.lvl(new_stop=99.5)))
        self.assertEqual(res["reason"], "stop_above_market")
        res = run(handlers.handle_stop_to_breakeven(self.be()))          # entry 100, bid 99.2
        self.assertEqual(res["reason"], "stop_above_market")
        st = run(position_store.get("NVS"))
        self.assertEqual((st.quantity, st.stop_price), (100, 99.0))
        self.assertEqual([o for o in self.ib.orders if o[0] == "SELL"], [])

    def test_a_level_really_reached_is_applied(self):
        run(handlers.handle_entry(self.a()))

        async def quote(contract, *a, **k):
            return [SimpleNamespace(bid=101.0, ask=101.1)]

        self.ib.get_quote_samples = quote
        self.assertEqual(run(handlers.handle_level(self.lvl(new_stop=99.5)))["status"], "partial_exit")
        self.assertEqual(run(handlers.handle_stop_to_breakeven(self.be()))["status"], "stop_updated")

    def test_a_rejected_entry_applies_nothing(self):
        run(handlers.handle_stop_to_breakeven(self.be()))

        async def reject(alert, *a, **k):
            return {"status": "rejected", "reason": "spread_too_wide"}

        with mock.patch.object(handlers, "_pretrade_checks", reject):
            run(handlers.handle_entry(self.a()))
        self.assertIsNone(run(position_store.get("NVS")))
        self.assertEqual(self.ib.orders, [])


if __name__ == "__main__":
    unittest.main()
