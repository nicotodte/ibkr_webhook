import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
os.environ.setdefault("WEBHOOK_SECRET", "test-secret")

import watchdog  # noqa: E402

MON_0900_NY = datetime(2026, 12, 7, 14, 0, tzinfo=timezone.utc)   # Monday 09:00 New York
SAT = datetime(2026, 12, 5, 21, 0, tzinfo=timezone.utc)


def m(minutes):
    return MON_0900_NY + timedelta(minutes=minutes)


class Window(unittest.TestCase):
    def test_weekdays_0900_to_1600_new_york(self):
        self.assertTrue(watchdog.in_watch_window(m(0)))
        self.assertFalse(watchdog.in_watch_window(m(-1)))
        self.assertTrue(watchdog.in_watch_window(m(7 * 60 - 1)))
        self.assertFalse(watchdog.in_watch_window(m(7 * 60)))
        self.assertFalse(watchdog.in_watch_window(SAT))


class Watch(unittest.TestCase):
    def test_back_again_is_quiet_by_default(self):
        w = watchdog.ConnectionWatch(5, 60)
        w.update(m(0), False)
        self.assertEqual(len(w.update(m(5), False)), 1)
        self.assertEqual(w.update(m(10), True), [])

    def test_warns_after_five_minutes_then_hourly_then_all_clear(self):
        w = watchdog.ConnectionWatch(5, 60, all_clear=True)
        self.assertEqual(w.update(m(0), False), [])
        self.assertEqual(w.update(m(4), False), [])
        (first,) = w.update(m(5), False)
        self.assertIn("NICHT verbunden", first)
        self.assertIn("https://srv1922478.hstgr.cloud/health", first)
        self.assertEqual(w.update(m(30), False), [])
        (again,) = w.update(m(65), False)
        self.assertIn("Immer noch", again)
        (ok,) = w.update(m(70), True)
        self.assertIn("wieder verbunden", ok)
        self.assertEqual(w.update(m(71), True), [])

    def test_short_blip_sends_nothing(self):
        w = watchdog.ConnectionWatch(5, 60)
        w.update(m(0), False)
        self.assertEqual(w.update(m(2), True), [])

    def test_weekend_is_quiet_but_monday_morning_warns_at_once(self):
        w = watchdog.ConnectionWatch(5, 60)
        self.assertEqual(w.update(SAT, False), [])
        self.assertEqual(w.update(SAT + timedelta(hours=30), False), [])
        (msg,) = w.update(m(0), False)
        self.assertIn("05.12. 22:00", msg)     # down since Saturday, Berlin time


class Notify(unittest.TestCase):
    def setUp(self):
        import notify
        from config import settings
        self.notify, self.settings = notify, settings
        self.tmp = os.path.join(tempfile.mkdtemp(), "chat.txt")
        self.p = [mock.patch.object(settings, "telegram_bot_token", "123:abc"),
                  mock.patch.object(settings, "telegram_chat_id", ""),
                  mock.patch.object(settings, "telegram_chat_file", self.tmp)]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def run_send(self, text="x"):
        return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(self.notify.send(text))

    def test_finds_the_chat_once_and_keeps_it(self):
        calls = []

        def fake(method, params):
            calls.append((method, params))
            if method == "getUpdates":
                return {"result": [{"message": {"chat": {"id": 111}}}, {"message": {"chat": {"id": 4242}}}]}
            return {"ok": True}

        with mock.patch.object(self.notify, "_call", fake):
            self.assertTrue(self.run_send("hallo"))
            self.assertTrue(self.run_send("nochmal"))
        self.assertEqual([c[0] for c in calls], ["getUpdates", "sendMessage", "sendMessage"])
        self.assertEqual(calls[1][1], {"chat_id": "4242", "text": "hallo"})
        self.assertEqual(open(self.tmp).read(), "4242")

    def test_no_chat_yet_sends_nothing(self):
        with mock.patch.object(self.notify, "_call", lambda m, p: {"result": []}):
            self.assertFalse(self.run_send())

    def test_errors_never_raise(self):
        def boom(method, params):
            raise OSError("network down")
        with mock.patch.object(self.notify, "_call", boom):
            self.assertFalse(self.run_send())

    def test_off_without_token(self):
        with mock.patch.object(self.settings, "telegram_bot_token", ""):
            self.assertFalse(self.run_send())


if __name__ == "__main__":
    unittest.main()
