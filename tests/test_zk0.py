"""K=0 long-term test (k0.py) with a fake IBKR client: buy size per timeframe,
US ETF as CFD, EUR listing, no adding, TP sells everything, journals, and that
the other strategies don't see the K=0 shares."""
import asyncio
import csv
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.setdefault("WEBHOOK_SECRET", "test-secret")
if "ib_async" not in sys.modules:
    try:
        import ib_async  # noqa: F401
    except Exception:
        stub = types.ModuleType("ib_async")
        for name in ("CFD", "IB", "Forex", "LimitOrder", "MarketOrder", "Order", "Position", "Stock",
                     "StopOrder", "Trade"):
            setattr(stub, name, mock.MagicMock())
        sys.modules["ib_async"] = stub

import k0  # noqa: E402
from config import settings  # noqa: E402
from ibkr_client import ibkr_client  # noqa: E402
from models import BotAlert  # noqa: E402
from spread import QuoteSample  # noqa: E402


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


class FakeIBKR:
    def __init__(self, bid=99.0, ask=100.0, etf=False, quote=True, fill=True):
        self.bid, self.ask, self.etf, self.quote, self.fill = bid, ask, etf, quote, fill
        self.orders, self.cancelled, self.held = [], [], {}
        self.next_id = 500

    async def qualify_stock(self, symbol, exchange, currency):
        return SimpleNamespace(symbol=symbol, secType="STK", currency=currency)

    async def qualify_cfd(self, symbol, currency):
        return SimpleNamespace(symbol=symbol, secType="CFD", currency=currency)

    async def stock_type(self, contract):
        return "ETF" if self.etf else "COMMON"

    async def get_quote_samples(self, contract, max_wait, accept, timeout=10.0):
        if not self.quote:
            raise RuntimeError("no quote")
        return [QuoteSample(self.bid, self.ask)]

    async def get_fx_rate(self, pair="EURUSD", timeout=10.0):
        return 1.10

    async def get_available_cash_base_currency(self):
        return 1_000_000.0

    async def place_limit_order(self, contract, action, qty, price, outside_rth=True, tif="GTC", oca_group=""):
        self.next_id += 1
        self.orders.append((action, contract.secType, contract.currency, qty, price, outside_rth, tif))
        if self.fill:
            sign = 1 if action == "BUY" else -1
            self.held[(contract.symbol, contract.secType)] = self.held.get((contract.symbol, contract.secType), 0) + sign * qty
        return SimpleNamespace(order=SimpleNamespace(orderId=self.next_id),
                               orderStatus=SimpleNamespace(status="Filled" if self.fill else "Submitted",
                                                           filled=qty if self.fill else 0,
                                                           avgFillPrice=price if self.fill else 0))

    async def wait_for_fill(self, trade, timeout=15.0):
        return trade.orderStatus.filled

    async def get_position_raw(self, symbol, sec_type=""):
        q = self.held.get((symbol, sec_type), 0)
        return SimpleNamespace(position=q) if q else None

    async def cancel_order(self, oid):
        self.cancelled.append(oid)

    def order_state(self, oid):
        return ("Cancelled", 0, 0)

    def fills_for(self, symbol, since):
        return []


def alert(event, sym="NVDA", tf="M", price=100.0, info="stock|USD|NASDAQ"):
    return BotAlert(secret="x", event=event, symbol=sym, trade_id="1", entry=price, level=tf, info=info)


class K0Test(unittest.TestCase):
    def setUp(self):
        d = tempfile.mkdtemp()
        settings.k0_positions_file = os.path.join(d, "k0.json")
        settings.k0_trades_file = os.path.join(d, "k0_trades.csv")
        settings.k0_signals_file = os.path.join(d, "k0_signals.csv")
        settings.k0_account_eur = 100000.0
        settings.k0_pct = "M:3,3M:4,6M:5"
        self._map = settings.k0_ucits_map
        settings.k0_ucits_map = ""
        settings.dry_run = False
        self.fake = FakeIBKR()
        self.p = mock.patch.multiple(ibkr_client, **{n: getattr(self.fake, n) for n in (
            "qualify_stock", "qualify_cfd", "stock_type", "get_quote_samples", "get_fx_rate",
            "get_available_cash_base_currency", "place_limit_order", "wait_for_fill", "get_position_raw",
            "cancel_order", "order_state", "fills_for")})
        self.p.start()

    def tearDown(self):
        self.p.stop()
        settings.k0_ucits_map = self._map

    def test_default_twins(self):
        self.assertEqual(self._map.count("SMH=VVSM@EUR"), 1)
        settings.k0_ucits_map = self._map
        self.assertEqual(k0._ucits("QQQ"), ("SXRV", "EUR"))
        self.assertIsNone(k0._ucits("SOXL"))

    def test_buy_size_per_timeframe(self):
        r = run(k0.handle_k0(alert("k0", tf="M")))
        self.assertEqual(r["status"], "submitted")
        action, sec, cur, qty, price, rth, tif = self.fake.orders[-1]
        # 3 % of 100k EUR = 3000 EUR = 3300 USD at 1.10, limit = ask + 0.3 %
        self.assertEqual((action, sec, cur, tif), ("BUY", "STK", "USD", "GTC"))
        self.assertAlmostEqual(price, 100.3)
        self.assertEqual(qty, int(3300 / 100.3))
        run(k0.handle_k0(alert("k0", sym="AMD", tf="6M")))
        self.assertEqual(self.fake.orders[-1][3], int(5500 / 100.3))

    def test_no_adding_and_week_ignored(self):
        run(k0.handle_k0(alert("k0", tf="M")))
        self.assertEqual(run(k0.handle_k0(alert("k0", tf="M")))["reason"], "already_held")
        self.assertEqual(run(k0.handle_k0(alert("k0", tf="W")))["status"], "ignored")
        self.assertEqual(len(self.fake.orders), 1)

    def test_us_etf_never_cfd_only_ucits_twin(self):
        r = run(k0.handle_k0(alert("k0", sym="SMH", info="fund|USD|NASDAQ")))
        self.assertTrue(r["reason"].startswith("us_etf_no_ucits"))
        self.assertEqual(self.fake.orders, [])
        settings.k0_ucits_map = "SMH=VVSM@EUR"
        try:
            r = run(k0.handle_k0(alert("k0", sym="SMH", info="fund|USD|NASDAQ", price=420.0)))
        finally:
            settings.k0_ucits_map = ""
        self.assertEqual(r["status"], "submitted")
        self.assertEqual(self.fake.orders[-1][1:3], ("STK", "EUR"))
        p = k0.positions()[0]
        self.assertEqual((p["symbol"], p["signal_symbol"]), ("VVSM", "SMH"))
        # the TP comes for SMH and sells the twin
        r = run(k0.handle_k0_tp(alert("k0_tp", sym="SMH", info="fund|USD|NASDAQ", price=450.0)))
        self.assertEqual(r["status"], "closed")
        self.assertEqual(self.fake.orders[-1][:3], ("SELL", "STK", "EUR"))

    def test_eur_listing(self):
        run(k0.handle_k0(alert("k0", sym="EXH9", info="fund|EUR|GETTEX")))
        self.assertEqual(self.fake.orders[-1][1:3], ("STK", "EUR"))
        self.assertEqual(self.fake.orders[-1][3], int(3000 / 100.3))

    def test_crypto_and_wrong_listing_rejected(self):
        self.assertEqual(run(k0.handle_k0(alert("k0", sym="BTCUSD", info="crypto|USD|CRYPTO")))["status"], "ignored")
        self.assertEqual(run(k0.handle_k0(alert("k0", price=50.0)))["reason"], "price_mismatch")
        self.assertEqual(self.fake.orders, [])

    def test_tp_sells_everything_and_journals(self):
        run(k0.handle_k0(alert("k0", tf="3M")))
        qty = self.fake.orders[-1][3]
        self.fake.bid, self.fake.ask = 119.0, 120.0
        r = run(k0.handle_k0_tp(alert("k0_tp", tf="3M", price=120.0)))
        self.assertEqual(r["status"], "closed")
        self.assertEqual(self.fake.orders[-1][:4], ("SELL", "STK", "USD", qty))
        self.assertEqual(k0.positions(), [])
        rows = list(csv.DictReader(open(settings.k0_trades_file)))
        self.assertEqual(rows[0]["symbol"], "NVDA")
        self.assertGreater(float(rows[0]["ret_pct"]), 18)
        sig = list(csv.DictReader(open(settings.k0_signals_file)))
        self.assertEqual([s["event"] for s in sig], ["k0", "k0_tp"])

    def test_tp_without_position_is_ignored(self):
        self.assertEqual(run(k0.handle_k0_tp(alert("k0_tp")))["reason"], "not_held")
        self.assertEqual(self.fake.orders, [])

    def test_closed_market_rests_until_open(self):
        self.fake.quote, self.fake.fill = False, False
        r = run(k0.handle_k0(alert("k0", sym="EXH9", info="fund|EUR|GETTEX", price=61.40)))
        self.assertEqual(r["status"], "pending")
        self.assertAlmostEqual(self.fake.orders[-1][4], 62.01)
        self.assertEqual(k0.positions()[0]["status"], "pending")

    def test_other_strategies_do_not_see_k0_shares(self):
        run(k0.handle_k0(alert("k0", tf="M")))
        held = k0.positions()[0]["qty"]
        self.assertEqual(k0.reserved("NVDA", "STK"), held)
        self.assertEqual(k0.reserved("NVDA", "CFD"), 0)

        class Pos:
            def __init__(self, q):
                self.contract = SimpleNamespace(symbol="NVDA", secType="STK"); self.position = q

            def _replace(self, position):
                return Pos(position)
        with mock.patch.object(ibkr_client, "connect", mock.AsyncMock()), \
                mock.patch.object(ibkr_client, "ib", SimpleNamespace(positions=lambda: [Pos(held + 7)])):
            self.assertEqual(run(ibkr_client.get_position("NVDA")).position, 7)
        with mock.patch.object(ibkr_client, "connect", mock.AsyncMock()), \
                mock.patch.object(ibkr_client, "ib", SimpleNamespace(positions=lambda: [Pos(held)])):
            self.assertIsNone(run(ibkr_client.get_position("NVDA")))

    def test_option_positions_are_not_the_bots_trades(self):
        class Pos:
            def __init__(self, sec_type, q):
                self.contract = SimpleNamespace(symbol="QQQ", secType=sec_type); self.position = q

            def _replace(self, position):
                return Pos(self.contract.secType, position)
        with mock.patch.object(ibkr_client, "connect", mock.AsyncMock()), \
                mock.patch.object(ibkr_client, "ib", SimpleNamespace(positions=lambda: [Pos("OPT", -1), Pos("CFD", 50)])):
            self.assertEqual(run(ibkr_client.get_position("QQQ")).position, 50)
        with mock.patch.object(ibkr_client, "connect", mock.AsyncMock()), \
                mock.patch.object(ibkr_client, "ib", SimpleNamespace(positions=lambda: [Pos("OPT", -1)])):
            self.assertIsNone(run(ibkr_client.get_position("QQQ")))

    def test_option_fills_are_not_the_bots_fills(self):
        now = datetime.now(timezone.utc)

        def fill(sec_type, side, qty, price):
            return SimpleNamespace(
                contract=SimpleNamespace(symbol="QQQ", secType=sec_type), commissionReport=None,
                execution=SimpleNamespace(execId=f"{sec_type}-{side}", side=side, shares=qty, price=price, time=now))
        fills = [fill("STK", "BOT", 50, 612.4), fill("OPT", "SLD", 1, 3.84), fill("CFD", "SLD", 20, 615.0)]
        with mock.patch.object(ibkr_client, "ib", SimpleNamespace(fills=lambda: fills)):
            # the real method: setUp puts the fake client's version on the instance
            got = type(ibkr_client).fills_for(ibkr_client, "QQQ", now - timedelta(minutes=5))
        self.assertEqual([(f["side"], f["qty"]) for f in got], [("BOT", 50.0), ("SLD", 20.0)])


if __name__ == "__main__":
    unittest.main()
