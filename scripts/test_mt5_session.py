"""Run with:  python -m unittest discover scripts   (needs neither MetaTrader5 nor Windows)."""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

import mt5_session
from mt5_session import AccountMismatchError, AccountSession

FROM = datetime(2026, 1, 1, tzinfo=timezone.utc)
TO = datetime(2027, 1, 1, tzinfo=timezone.utc)


def deal(ticket):
    return SimpleNamespace(ticket=ticket, time=1000 + ticket, symbol="NAS100", price=float(ticket))


class FakeMt5:
    """Terminal whose history lags `lag` reads behind an account switch."""

    def __init__(self, history, login, lag=0):
        self.history, self.login_, self.lag = history, login, lag
        self.shown, self.pending = login, 0
        self.logins = []
        self.on_read = None

    def switch(self, login):
        self.login_, self.pending = login, self.lag
        if not self.lag:
            self.shown = login

    def account_info(self):
        return SimpleNamespace(login=self.login_)

    def login(self, login, password, server):
        self.logins.append(login)
        self.switch(login)
        return True

    def last_error(self):
        return None

    def history_orders_get(self, *_):
        return ()

    def history_deals_get(self, *_):
        if self.shown != self.login_:
            if self.pending:
                self.pending -= 1
            else:
                self.shown = self.login_
        deals = tuple(self.history[self.shown])
        if self.on_read:
            self.on_read()
        return deals


class AccountSessionTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        clock = mock.patch.multiple(mt5_session.time, monotonic=lambda: self.now, sleep=self._sleep)
        clock.start()
        self.addCleanup(clock.stop)
        self.history = {1: [deal(11), deal(12)], 2: [deal(21)]}

    def _sleep(self, seconds):
        self.now += seconds

    def read(self, session, login):
        session.ensure(login, "pw", "srv")
        return [d.ticket for d in session.read_history(login, FROM, TO)[0]]

    def test_waits_for_history_of_new_account(self):
        session = AccountSession(FakeMt5(self.history, login=1, lag=3))
        self.assertEqual(self.read(session, 2), [21])

    def test_refuses_history_that_never_refreshes(self):
        session = AccountSession(FakeMt5(self.history, login=1, lag=10**6))
        with self.assertRaises(AccountMismatchError):
            self.read(session, 2)

    def test_refuses_when_user_switches_during_read(self):
        mt5 = FakeMt5(self.history, login=1)
        mt5.on_read = lambda: mt5.switch(2)
        with self.assertRaises(AccountMismatchError):
            self.read(AccountSession(mt5), 1)

    def test_waits_after_user_switched_in_terminal(self):
        mt5 = FakeMt5(self.history, login=1, lag=3)
        session = AccountSession(mt5)
        self.read(session, 1)
        mt5.switch(2)
        self.assertEqual(self.read(session, 2), [21])
        self.assertEqual(mt5.logins, [])

    def test_does_not_relogin_on_the_right_account(self):
        mt5 = FakeMt5(self.history, login=1)
        self.assertEqual(self.read(AccountSession(mt5), 1), [11, 12])
        self.assertEqual(mt5.logins, [])

    def test_switching_for_bars_does_not_block_own_history(self):
        mt5 = FakeMt5(self.history, login=1)
        session = AccountSession(mt5)
        self.read(session, 1)
        self.history[1].append(deal(13))
        session.ensure(2, "pw", "srv")   # chart bars only, no history read
        session.ensure(1, "pw", "srv")
        self.assertEqual(self.read(session, 1), [11, 12, 13])
        session.ensure(2, "pw", "srv")
        self.history[1].append(deal(14))
        mt5.switch(1)                    # user went back by hand
        self.assertEqual(self.read(session, 1), [11, 12, 13, 14])
        self.assertLess(self.now, 1)

    def test_account_without_trades(self):
        self.history[2] = []
        self.assertEqual(self.read(AccountSession(FakeMt5(self.history, login=1, lag=2)), 2), [])


if __name__ == "__main__":
    unittest.main()
