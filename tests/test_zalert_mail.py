"""Named to load after the other tests: the settings are created once, by the first
module that imports them, and those set the journal and state paths."""
import asyncio
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.setdefault("WEBHOOK_SECRET", "test-secret")

import alert_mail  # noqa: E402
from config import settings  # noqa: E402


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


HOLD = "ETHA  HOLD  W 1  R: 0.44  SL: 34.43  QTY: 227  Level 34.58 @ 34.87  | Typ ETF MK 2.1B DV 423M  [Handy]"
K0_NVDA = "NVDA  K=0  Tag @ 138.81  | Typ Aktie MK 3.4T DV 30.1B"
K0_QQQ = "QQQ  K=0  Tag @ 512.30  | Typ ETF MK - DV 36.9B"
K0_EU = "IUSZ  K=0  Tag @ 12.17  | Typ ETF MK - DV 1M"
TP_SMALL = "BDRY  TP  K=100 (Tag) nach K=0 Tag (13.68) @ 14.24  | Typ ETF MK - DV 0M"


class Parse(unittest.TestCase):
    def test_hold_with_tail_and_handy(self):
        p = alert_mail.parse(HOLD)
        self.assertEqual((p["symbol"], p["cat"], p["handy"], p["etf"]), ("ETHA", "hold", True, True))
        self.assertEqual((p["mk"], p["dv"]), (2.1e9, 423e6))
        self.assertTrue(p["text"].endswith("@ 34.87"))
        self.assertNotIn("Typ", p["text"])

    def test_kinds(self):
        self.assertEqual(alert_mail.category("X  EMA 55 M beruehrt (1) @ 2  ->  10k kaufen"), "ema")
        self.assertEqual(alert_mail.category("X  ACHTUNG  W 0.9 beruehrt (1) @ 2"), "ach")
        self.assertEqual(alert_mail.category("X  DOJI GRUEN  W 0.618 @ 2  R: 1"), "dojig")
        self.assertEqual(alert_mail.category("X  DOJI ORANGE  ohne Level @ 2"), "doji")
        self.assertEqual(alert_mail.category(TP_SMALL), "tp")
        self.assertEqual(alert_mail.category("BTCUSD  ABVERKAUF-UMKEHR 1m @ 43305  SL: 42032  (Fall -5.85 % in 15 Min)"), "flush")

    def test_doji_details_do_not_change_the_kind(self):
        # real text 07.12.: "  EMA 1m fallend" in the details made orange Dojis "ema" (mailed)
        crwd = ("CRWD  DOJI ORANGE  ohne Level @ 212.76  R: 2.46  ||  Level Ohne Level  Tief 210.40  |  "
                "Supertrend 15m ab seit 30 | 1h ab | 1m ab  |  EMA 1m fallend | 15m fallend |  HOLD  K=0  ")
        self.assertEqual(alert_mail.category(crwd), "doji")
        self.assertEqual(alert_mail.category("FTNT  DOJI GELB  D 0.618 @ 167.34  ||  EMA 1m fallend"), "doji")
        self.assertEqual(alert_mail.category("X  DOJI GRUEN  M 0.618 @ 2  ||  EMA 1m fallend"), "dojig")
        self.assertEqual(alert_mail.category("X  HOLD  M 0.618 @ 2"), "hold")
        self.assertEqual(alert_mail.category("X  K=0  W @ 2"), "k0")
        self.assertEqual(alert_mail.category("just text"), "other")

    def test_capitulation_on_every_timeframe_is_flush(self):
        for tf in ("5m", "10m", "15m", "30m"):
            self.assertEqual(alert_mail.category(f"SMCI  ABVERKAUF-UMKEHR {tf} @ 21.65  SL: 21.0"), "flush")

    def test_capitulation_with_doji_is_flush(self):
        t = "BTCUSD  ABVERKAUF-UMKEHR 1m (Tief bestaetigt) + DOJI ORANGE @ 43305  SL: 42032"
        self.assertEqual(alert_mail.category(t), "flush")

    def test_doji_details_are_cut(self):
        p = alert_mail.parse("BX  DOJI GRUEN  M 0.618 @ 121.36  R: 0.24  ||  Level M 0.618 ...  | Typ Aktie MK 150B DV 900M  [Handy]")
        self.assertEqual(p["text"], "BX  DOJI GRUEN  M 0.618 @ 121.36  R: 0.24")
        self.assertEqual(p["mk"], 150e9)


class DigestOrder(unittest.TestCase):
    def test_etfs_first_then_biggest(self):
        items = [alert_mail.parse(t) for t in (TP_SMALL, K0_NVDA, K0_EU, K0_QQQ)]
        order = [i["symbol"] for i in sorted(items, key=alert_mail.sort_key)]
        self.assertEqual(order, ["QQQ", "IUSZ", "BDRY", "NVDA"])
        subject, body = alert_mail.digest_text(items)
        self.assertTrue(subject.startswith("K=0/TP: 4 Werte - QQQ"))
        self.assertLess(body.index("QQQ"), body.index("NVDA"))
        self.assertIn("TP K=100", body)

    def test_burst_becomes_one_mail_nothing_lost(self):
        sent = []

        async def fake_digest(items):
            sent.append([i["symbol"] for i in items])

        async def scenario():
            d = alert_mail.Digest()
            with mock.patch.object(alert_mail, "send_digest", fake_digest), \
                    mock.patch.object(settings, "alert_digest_seconds", 0.05):
                d.add(alert_mail.parse(K0_NVDA))
                d.add(alert_mail.parse(K0_QQQ))
                await asyncio.sleep(0.1)
                d.add(alert_mail.parse(K0_EU))          # straggler -> second mail
                await asyncio.sleep(0.1)
        run(scenario())
        self.assertEqual(sent, [["NVDA", "QQQ"], ["IUSZ"]])


class Routing(unittest.TestCase):
    def test_handy_to_telegram_and_mail_for_hold(self):
        tg, mails = [], []

        async def fake_tg(text):
            tg.append(text)
            return True

        async def fake_mail(subject, body):
            mails.append(subject)
            return True
        with mock.patch.object(alert_mail.notify, "send", fake_tg), mock.patch.object(alert_mail, "send_mail", fake_mail):
            run(alert_mail.handle_text(HOLD))
            run(alert_mail.handle_text("SPY  ACHTUNG  W 0.9 beruehrt (600) @ 600.1  | Typ ETF MK - DV 30B"))  # no [Handy]
        self.assertEqual(len(tg), 1)
        self.assertIn("ETHA  HOLD", tg[0])
        self.assertEqual(len(mails), 1)

    def test_capitulation_signal_goes_to_telegram_and_mail(self):
        tg, mails = [], []

        async def fake_tg(text):
            tg.append(text)
            return True

        async def fake_mail(subject, body):
            mails.append(subject)
            return True
        text = "BTCUSD  ABVERKAUF-UMKEHR 1m @ 42574.71  SL: 42299.71  (Fall -5.65 % in 60 Min, Docht 40 %)  | Typ Aktie MK - DV 30B  [Handy]"
        with mock.patch.object(alert_mail.notify, "send", fake_tg), mock.patch.object(alert_mail, "send_mail", fake_mail):
            run(alert_mail.handle_text(text))
        self.assertEqual(len(tg), 1)
        self.assertEqual(len(mails), 1)
        self.assertIn("ABVERKAUF-UMKEHR", mails[0])

    def test_green_doji_result_note(self):
        tg = []

        async def fake_tg(text):
            tg.append(text)
            return True
        with mock.patch.object(alert_mail.notify, "send", fake_tg), \
                mock.patch.object(alert_mail, "send_mail", mock.AsyncMock(return_value=False)):
            run(alert_mail.doji_result("BX", "green", {"status": "rejected", "reason": "price_ran_away"}))
            run(alert_mail.doji_result("MU", "orange", {"status": "submitted"}))
        self.assertEqual(tg, ["BX gruener Doji: NICHT gekauft - price_ran_away"])

    def test_mail_off_without_credentials(self):
        with mock.patch.object(settings, "mail_user", ""), mock.patch.object(settings, "mail_password", ""):
            self.assertFalse(run(alert_mail.send_mail("x", "y")))


class Server(unittest.TestCase):
    def test_gmail_gets_googles_server_and_app_password_without_spaces(self):
        with mock.patch.object(settings, "mail_user", " me@gmail.com "), \
                mock.patch.object(settings, "mail_password", "abcd efgh ijkl mnop"), \
                mock.patch.object(settings, "mail_host", "mail.gmx.net"):
            self.assertEqual(alert_mail._host(), "smtp.gmail.com")
            self.assertEqual(alert_mail._password(), "abcdefghijklmnop")
            self.assertEqual(alert_mail.diagnose()["password_length"], 16)

    def test_gmx_unchanged(self):
        with mock.patch.object(settings, "mail_user", "me@gmx.de"), mock.patch.object(settings, "mail_password", "pa ss"):
            self.assertEqual((alert_mail._host(), alert_mail._password()), ("mail.gmx.net", "pa ss"))


if __name__ == "__main__":
    unittest.main()
