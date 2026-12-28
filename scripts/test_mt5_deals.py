"""Run with:  python -m unittest discover scripts   (needs neither MetaTrader5 nor Windows)."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest import mock

import guard_feed
from mt5_deals import DealCache


def deal(ticket, age_days=0.0):
    at = datetime.now(timezone.utc) - timedelta(days=age_days)
    return {"id": str(ticket), "time": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "symbol": "XAUUSD", "price": 1.0}


class DealCacheTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.cache = DealCache(os.path.join(folder.name, "cache.json"))
        self.now = datetime.now(timezone.utc)

    def ids(self, login, days=7):
        found = self.cache.read(login, "srv", self.now - timedelta(days=days), self.now + timedelta(days=1))
        return None if found is None else [d["id"] for d in found]

    def test_unknown_account_has_no_copy(self):
        self.assertIsNone(self.ids(1))

    def test_accounts_are_kept_apart_even_if_mt5_mixes_them_up(self):
        self.cache.store(1, "srv", [deal(10)])
        self.cache.store(2, "srv", [*self.cache.read(1, "srv", self.now - timedelta(1), self.now + timedelta(1)), deal(20)])
        self.assertEqual((self.ids(1), self.ids(2)), (["10"], ["20"]))

    def test_older_deals_stay_until_they_expire(self):
        self.cache.store(1, "srv", [deal(1, 20), deal(2, 3)])
        self.cache.store(1, "srv", [deal(3)])
        self.assertEqual(self.ids(1, 30), ["2", "3"])
        self.assertEqual(self.ids(1, 1), ["3"])

    def test_read_waits_for_the_file_to_be_replaced(self):
        self.cache.store(1, "srv", [deal(1)])
        attempts, real = [], open

        def busy_open(*args, **kwargs):
            attempts.append(1)
            if len(attempts) < 3:
                raise PermissionError
            return real(*args, **kwargs)

        with mock.patch("builtins.open", busy_open):
            self.assertEqual(self.ids(1), ["1"])

    def test_feed_saves_only_after_the_account_has_settled(self):
        clock, stored = [0.0], []

        def lines():
            for clock[0], login in ((0, 1), (10, 1), (21, 1), (22, 2), (30, 2), (43, 2)):
                yield json.dumps({"login": login, "server": "srv", "journal": [clock[0]]})

        feed = guard_feed.GuardFeed(lambda: [], cache=NS(store=lambda *a: stored.append(a)))
        reader = {"proc": NS(stdout=lines())}
        with mock.patch("guard_feed.time.monotonic", side_effect=lambda: clock[0]):
            feed._pump(reader)
        self.assertEqual(stored, [(1, "srv", [21]), (2, "srv", [43])])
        self.assertNotIn("journal", reader["data"])


if __name__ == "__main__":
    unittest.main()
