"""Run with:  python -m unittest discover scripts   (needs neither MetaTrader5 nor Windows)."""

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock
from types import SimpleNamespace as NS

from guard_feed import FeedServer, GuardFeed, make_handler, snapshot


class FakeProc:
    def __init__(self, lines=(), code=None):
        self.stdout, self.code = iter(lines), code

    def poll(self):
        return self.code

    def kill(self):
        self.code = -9


clock = [0]


class FeedTests(unittest.TestCase):
    def test_never_starts_a_reader_for_a_terminal_that_is_not_running(self):
        spawned = []
        feed = GuardFeed(lambda: [], spawn=lambda p: spawned.append(p))
        self.assertEqual(feed.state(["/x/evil.exe"]), {"/x/evil.exe": None})
        self.assertEqual(spawned, [])

    def test_returns_latest_snapshot_and_reuses_the_reader(self):
        spawned = []

        def spawn(path):
            spawned.append(path)
            return FakeProc(["garbage\n", json.dumps({"login": 1, "server": "s"}) + "\n", json.dumps({"login": 2, "server": "s"}) + "\n"])

        feed = GuardFeed(lambda: ["/t"], spawn=spawn)
        feed.state(["/t"])
        time.sleep(0.1)
        got = feed.state(["/t"])["/t"]
        self.assertEqual(got["login"], 2)
        self.assertLess(got["age"], 5)
        self.assertEqual(spawned, ["/t"])

    def test_dead_reader_is_not_respawned_in_a_tight_loop(self):
        spawned = []
        feed = GuardFeed(lambda: ["/t"], spawn=lambda p: spawned.append(p) or FakeProc(code=1))
        for _ in range(3):
            self.assertIsNone(feed.state(["/t"])["/t"])
        self.assertEqual(len(spawned), 1)

    def test_reader_without_data_is_replaced(self):
        procs = []
        feed = GuardFeed(lambda: ["/t"], spawn=lambda p: procs.append(FakeProc()) or procs[-1])
        with mock.patch("guard_feed.time.monotonic", side_effect=lambda: clock[0]):
            for clock[0] in (100, 110, 119, 121):
                feed.state(["/t"])
        self.assertEqual([p.code for p in procs], [-9, None])


class ServerTests(unittest.TestCase):
    def test_http(self):
        feed = GuardFeed(lambda: ["/a b"], spawn=lambda p: FakeProc([json.dumps({"login": 1, "server": "s"}) + "\n"]))
        server = FeedServer(("127.0.0.1", 0), make_handler(feed))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        urllib.request.urlopen(f"{url}/guard/state?path=/a%20b").close()
        time.sleep(0.1)
        with urllib.request.urlopen(f"{url}/guard/state?path=/a%20b") as r:
            self.assertEqual(json.load(r)["terminals"]["/a b"]["login"], 1)
        with self.assertRaises(urllib.error.HTTPError):
            urllib.request.urlopen(f"{url}/deals")


class SnapshotTests(unittest.TestCase):
    def mt5(self, logins, deals=()):
        logins = iter(logins)
        return NS(
            DEAL_ENTRY_IN=0, DEAL_ENTRY_OUT=1, DEAL_ENTRY_INOUT=2, DEAL_TYPE_BUY=0, DEAL_TYPE_SELL=1,
            account_info=lambda: NS(login=next(logins), server="s", currency="USD", balance=20.0, trade_allowed=True),
            history_deals_get=lambda a, b: deals,
            history_orders_get=lambda a, b: (NS(ticket=50, sl=9.0, tp=0.0),),
            positions_get=lambda: (NS(ticket=7, volume=0.1),))

    def test_counts_all_costs_and_skips_deposits(self):
        deals = (NS(ticket=1, position_id=7, time=5, entry=1, type=1, order=50, symbol="XAUUSD", volume=0.01, price=3600.0, comment="", profit=-2.0, commission=-0.1, swap=-0.2, fee=-0.3),
                 NS(ticket=2, position_id=0, time=5, entry=0, type=2, order=0, symbol="", volume=0, price=0, comment="", profit=100.0, commission=0, swap=0, fee=0))
        got = snapshot(self.mt5([1, 1], deals))
        self.assertEqual(len(got["deals"]), 1)
        self.assertAlmostEqual(got["deals"][0]["net"], -2.6)
        self.assertEqual(got["positions"], {"7": 0.1})
        self.assertEqual((got["journal"][0]["entry"], got["journal"][0]["stopLoss"], got["journal"][0]["takeProfit"]),
                         ("DEAL_ENTRY_OUT", 9.0, None))

    def test_account_switched_while_reading(self):
        self.assertIsNone(snapshot(self.mt5([1, 2])))


if __name__ == "__main__":
    unittest.main()
