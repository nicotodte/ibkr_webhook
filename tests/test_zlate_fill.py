"""A buy the bot gave up on that fills later (IBIT 11.12.2026: 277 CFDs without a
stop until 23.12.): wait for the final status after the cancel, watch an order
that stays open, protect a late fill like a normal entry -- Doji and TF -- and
the account reconcile that reports positions nobody knows."""
import asyncio
import os
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.dirname(__file__))

_tmp = tempfile.mkdtemp()
os.environ.setdefault("WEBHOOK_SECRET", "test-secret")
os.environ.setdefault("STATE_FILE", os.path.join(_tmp, "positions.json"))

if "ib_async" not in sys.modules:
    try:
        import ib_async  # noqa: F401
    except Exception:
        stub = types.ModuleType("ib_async")
        for name in ("CFD", "IB", "Forex", "LimitOrder", "MarketOrder", "Order", "Position", "Stock",
                     "StopOrder", "Trade"):
            setattr(stub, name, mock.MagicMock())
        sys.modules["ib_async"] = stub

import handlers  # noqa: E402
import reconcile  # noqa: E402
from config import settings  # noqa: E402
from state import doji_key, position_store, TradeState  # noqa: E402
from test_tradeflow_doji import FakeIBKR, alert  # noqa: E402
from models import BotAlert  # noqa: E402


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


class StuckBuyIBKR(FakeIBKR):
    """The buy stays "Submitted" after the cancel (what IBIT did)."""
    def __init__(self, *a, cancel_works=False, **k):
        super().__init__(*a, **k)
        self.buy = None
        self.cancels = 0
        self.cancel_works = cancel_works

    def _stuck(self):
        self.buy = self._trade(0, 0.0, "Submitted")
        return self.buy

    async def place_limit_order(self, contract, action, qty, price, outside_rth=True, tif="GTC", oca_group=""):
        if action == "BUY":
            self.orders.append(("LMT", contract.secType, action, qty, price, outside_rth, tif, oca_group))
            return self._stuck()
        return await super().place_limit_order(contract, action, qty, price, outside_rth, tif, oca_group)

    async def place_market_order(self, contract, action, qty):
        self.orders.append(("MKT", contract.secType, action, qty))
        return self._stuck()

    async def wait_for_fill(self, trade, timeout=15.0):
        raise RuntimeError("did not fill")

    async def cancel_order(self, order_id):
        self.cancels += 1
        if self.cancel_works and self.buy is not None and order_id == self.buy.order.orderId:
            self.buy.orderStatus.status = "Cancelled"


class LateFill(unittest.TestCase):
    def setUp(self):
        handlers._breadth = handlers.doji.Breadth(600)
        for t in list(run(position_store.all_open())):
            run(position_store.delete(doji_key(t.symbol) if t.strategy == "doji" else t.symbol))
        self.notes = []

        async def send(text):
            self.notes.append(text)
            return True
        self.p = [mock.patch.object(handlers, "is_within_doji_entry_hours", return_value=True),
                  mock.patch.object(handlers, "is_within_trading_hours", return_value=True),
                  mock.patch.object(settings, "dry_run", False),
                  mock.patch.object(settings, "entry_settle_seconds", 0.5),
                  mock.patch.object(settings, "doji_signals_file", os.path.join(_tmp, "s.csv")),
                  mock.patch.object(settings, "doji_trades_file", os.path.join(_tmp, "t.csv")),
                  mock.patch.object(handlers, "LATE_FILL_POLL_SECONDS", 0.05),
                  mock.patch.object(handlers.notify, "send", send)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def _late(self, fake, enter, fill_price):
        """Enter, then let the stuck buy fill; returns (entry result, watch result)."""
        async def flow():
            res = await enter()
            self.assertEqual(res["reason"], "order_not_filled")
            self.assertIn("beobachtet", res["detail"])
            tasks = list(handlers._late_fill_tasks)
            self.assertEqual(len(tasks), 1)
            await asyncio.sleep(0.2)                       # still open, nothing protected yet
            self.assertFalse([o for o in fake.orders if o[0] == "STP"])
            qty = [o for o in fake.orders if o[2] == "BUY"][0][3]
            fake.buy.orderStatus.status, fake.buy.orderStatus.filled = "Filled", qty
            fake.buy.orderStatus.avgFillPrice = fill_price
            return res, await asyncio.wait_for(tasks[0], 5), qty
        with mock.patch.object(handlers, "ibkr_client", fake):
            return run(flow())

    def test_doji_late_fill_gets_stops_like_a_normal_entry(self):
        fake = StuckBuyIBKR(bid=26.20, ask=26.23, fill=26.20, etf=True)
        a = alert(symbol="IBIT", entry=26.23, stop=26.06, tier="yellow")
        res, watch, qty = self._late(fake, lambda: handlers.handle_doji(a), 26.20)
        self.assertEqual(watch, "protected")
        stops = [o for o in fake.orders if o[0] == "STP"]
        self.assertEqual(sum(o[3] for o in stops), qty)            # every late share has a stop
        self.assertTrue(all(o[4] == 26.06 for o in stops))
        state = run(position_store.get(doji_key("IBIT")))
        self.assertEqual(state.quantity, qty)
        self.assertEqual(state.sec_type, "CFD")
        self.assertTrue(any("noch offen" in n for n in self.notes))
        self.assertTrue(any("doch noch ausgefuehrt" in n for n in self.notes))

    def test_doji_cancel_confirmed_means_no_watch(self):
        fake = StuckBuyIBKR(bid=99.98, ask=100.02, fill=100.0, cancel_works=True)
        with mock.patch.object(handlers, "ibkr_client", fake):
            res = run(handlers.handle_doji(alert()))
        self.assertEqual(res["reason"], "order_not_filled")
        self.assertNotIn("beobachtet", res["detail"])
        self.assertFalse(handlers._late_fill_tasks)
        self.assertFalse(self.notes)

    def test_tf_late_fill_gets_its_stop(self):
        fake = StuckBuyIBKR(bid=50.0, ask=50.02, fill=50.01)
        a = BotAlert(secret="test-secret", event="entry", symbol="TFX", trade_id="7", entry=50.0, stop=49.5)
        res, watch, qty = self._late(fake, lambda: handlers.handle_entry(a), 50.01)
        self.assertEqual(watch, "protected")
        stops = [o for o in fake.orders if o[0] == "STP"]
        self.assertEqual([(o[3], o[4]) for o in stops], [(qty, 49.5)])
        state = run(position_store.get("TFX"))
        self.assertEqual(state.quantity, qty)
        self.assertEqual(state.status, "open")

    def test_late_fill_while_another_doji_is_open_gets_a_plain_stop(self):
        fake = StuckBuyIBKR(bid=99.98, ask=100.02, fill=100.0)

        async def flow():
            await handlers.handle_doji(alert(symbol="XYZ"))
            task = list(handlers._late_fill_tasks)[0]
            await position_store.set(doji_key("XYZ"), TradeState(symbol="XYZ", trade_id="other", quantity=5,
                                     stop_order_id=1, stop_price=90.0, entry_price=100.0, status="open",
                                     strategy="doji"))
            fake.buy.orderStatus.status, fake.buy.orderStatus.filled = "Filled", 3
            fake.buy.orderStatus.avgFillPrice = 100.0
            return await asyncio.wait_for(task, 5)
        with mock.patch.object(handlers, "ibkr_client", fake):
            self.assertEqual(run(flow()), "protected")
        self.assertEqual([(o[0], o[3]) for o in fake.orders if o[0] == "STP"], [("STP", 3)])
        self.assertEqual(run(position_store.get(doji_key("XYZ"))).trade_id, "other")
        self.assertTrue(any("nur einfacher Stopp" in n for n in self.notes))

    def test_watch_recancels_and_gives_up_with_a_warning(self):
        fake = StuckBuyIBKR(bid=1, ask=1, fill=1)
        trade = fake._stuck()

        async def never(qty):
            raise AssertionError("no fill expected")
        with mock.patch.object(handlers, "ibkr_client", fake), \
                mock.patch.object(handlers, "LATE_FILL_RECANCEL_SECONDS", 0.1):
            out = run(handlers._late_fill_watch(trade, "Doji TEST", never, poll=0.05, max_seconds=0.5))
        self.assertEqual(out, "still_open")
        self.assertGreaterEqual(fake.cancels, 2)
        self.assertIn("immer noch offen", self.notes[-1])

    def test_watch_cancelled_without_fill(self):
        fake = StuckBuyIBKR(bid=1, ask=1, fill=1)
        trade = fake._stuck()

        async def flow():
            task = asyncio.ensure_future(handlers._late_fill_watch(trade, "TF T", None, poll=0.05))
            await asyncio.sleep(0.1)
            trade.orderStatus.status = "Cancelled"
            return await asyncio.wait_for(task, 5)
        with mock.patch.object(handlers, "ibkr_client", fake):
            self.assertEqual(run(flow()), "cancelled")
        self.assertIn("Entwarnung", self.notes[-1])


class Reconcile(unittest.TestCase):
    def setUp(self):
        for t in list(run(position_store.all_open())):
            run(position_store.delete(doji_key(t.symbol) if t.strategy == "doji" else t.symbol))
        reconcile._seen_once = set()
        if os.path.exists(reconcile._reported_file()):
            os.remove(reconcile._reported_file())
        self.notes = []

        async def send(text):
            self.notes.append(text)
            return True
        self.p = [mock.patch.object(reconcile.notify, "send", send),
                  mock.patch.object(reconcile.k0, "positions", return_value=[
                      {"symbol": "EUNL", "sec_type": "STK", "status": "open"}])]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def _pos(self, sym, typ, qty, cost=10.0):
        return SimpleNamespace(contract=SimpleNamespace(symbol=sym, secType=typ), position=qty, avgCost=cost)

    def test_unknown_stock_or_cfd_reported_once_options_and_known_skipped(self):
        run(position_store.set(doji_key("NVDA"), TradeState(symbol="NVDA", trade_id="1", quantity=10,
            stop_order_id=1, stop_price=1.0, entry_price=2.0, status="open", strategy="doji")))
        positions = [self._pos("IBIT", "CFD", 277, 26.2), self._pos("SPY", "OPT", -1),
                     self._pos("NVDA", "STK", 10), self._pos("EUNL", "STK", 5), self._pos("X", "STK", 0)]
        ib = SimpleNamespace(isConnected=lambda: True, positions=lambda: positions)
        with mock.patch.object(reconcile, "ibkr_client", SimpleNamespace(ib=ib)):
            self.assertEqual(run(reconcile.check_unknown_positions()), [])      # first sight: wait
            lines = run(reconcile.check_unknown_positions())
            self.assertEqual(len(lines), 1)
            self.assertIn("IBIT CFD 277", lines[0])
            self.assertEqual(run(reconcile.check_unknown_positions()), [])      # only once
            positions[:] = [p for p in positions if p.contract.symbol != "IBIT"]
            run(reconcile.check_unknown_positions())                            # gone: forgotten
            positions.append(self._pos("IBIT", "CFD", 277))
            run(reconcile.check_unknown_positions())
            self.assertEqual(len(run(reconcile.check_unknown_positions())), 1)  # new again -> reported
        self.assertEqual(len(self.notes), 2)
        self.assertIn("KEINEN Stopp", self.notes[0])


if __name__ == "__main__":
    unittest.main()
