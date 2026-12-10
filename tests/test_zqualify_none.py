import asyncio
import os
import sys
import unittest

import importlib.util  # noqa: E402

# Named test_z...: loads after the tests that set up the settings paths.
# Loaded under its own name: other tests put a fake "ibkr_client" module in
# sys.modules, and importing the real one here first would break them.
_APP = os.path.join(os.path.dirname(__file__), "..", "app")
sys.path.insert(0, _APP)
_spec = importlib.util.spec_from_file_location("ibkr_client_real", os.path.join(_APP, "ibkr_client.py"))
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
IBKRClient = _mod.IBKRClient


def _run(coro):
    # own loop, never set as the current one: asyncio.run() would leave no
    # current loop behind, and later tests use asyncio.get_event_loop()
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class _IB:
    """ib_async answers [None] for a contract it cannot qualify (SOXL CFD, 07.12.2026)."""
    async def qualifyContractsAsync(self, *contracts):
        return [None for _ in contracts]


class QualifyNone(unittest.TestCase):
    def setUp(self):
        self.c = IBKRClient.__new__(IBKRClient)
        self.c.ib = _IB()

        async def connect():
            return None
        self.c.connect = connect

    def test_cfd_none_raises_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "no CFD for SOXL"):
            _run(self.c.qualify_cfd("SOXL", "USD"))

    def test_stock_none_raises_clear_error(self):
        with self.assertRaisesRegex(RuntimeError, "Could not qualify"):
            _run(self.c.qualify_stock("XXXX", "SMART", "USD"))


if __name__ == "__main__":
    unittest.main()
