"""
Account-safe access to MT5 history, shared by mt5_bridge.py and mt5_bridge_prod.py.

The MT5 terminal holds one account at a time and deals carry no account number, so nothing in the
API says whose deals history_deals_get() returned. Two things can hand us another account's deals:

  * right after an account switch the terminal may still serve the previous account's history;
  * the user may switch accounts in the terminal while we are reading.

Either way the deals would be saved under the wrong account in TradeJ. So the login is checked
before and after every read, and the first read after a switch must not contain any deal the
terminal returned before it. If that can't be established we raise instead of returning deals.
"""

import time
from datetime import datetime, timedelta, timezone

_LOGIN_TIMEOUT_SEC = 10
_HISTORY_TIMEOUT_SEC = 20
_POLL_SEC = 1.0
_EMPTY_RETRY_SEC = 1.5
_SNAPSHOT_DAYS = 400  # covers the longest range TradeJ asks for (a manual sync: 365 days)


class AccountMismatchError(RuntimeError):
    """The terminal's history could not be tied to the requested account."""


def _keys(deals) -> set:
    # Tickets are unique per trade server only, so add enough to tell servers apart.
    return {(d.ticket, d.time, d.symbol, d.price) for d in deals or ()}


class AccountSession:
    """All methods must be called while holding the bridge's MT5 lock."""

    def __init__(self, mt5):
        self._mt5 = mt5
        self._verified = {}         # login -> deals of its last accepted read
        self._last_login = None     # account of the last read
        self._before = (None, set())  # (login, deals) in the terminal just before our last switch

    def current_login(self):
        info = self._mt5.account_info()
        return info.login if info else None

    def ensure(self, login: int, password: str, server: str) -> None:
        """Make sure the terminal is on `login`, re-logging in only when it is on another account."""
        current = self.current_login()
        if current == login:
            return

        if current is not None:
            now = datetime.now(timezone.utc)
            before = self._mt5.history_deals_get(now - timedelta(days=_SNAPSHOT_DAYS), now + timedelta(days=14))
            self._before = (current, _keys(before))

        if not self._mt5.login(login, password=password, server=server):
            raise PermissionError(f"mt5.login() failed: {self._mt5.last_error()}")

        deadline = time.monotonic() + _LOGIN_TIMEOUT_SEC
        while self.current_login() != login:
            if time.monotonic() >= deadline:
                raise AccountMismatchError(f"MT5 did not switch to account {login}.")
            time.sleep(_POLL_SEC)

    def read_history(self, login: int, date_from: datetime, date_to: datetime):
        """Return (deals, orders) that are known to belong to `login`."""
        stale = set()
        if self._last_login != login:
            # Also covers a switch the user made in the terminal, where ensure() had nothing to do.
            stale |= self._verified.get(self._last_login, set())
        before_login, before_deals = self._before
        if before_login != login:
            stale |= before_deals
        stale -= self._verified.get(login, set())

        deadline = time.monotonic() + _HISTORY_TIMEOUT_SEC
        retried_empty = False
        while True:
            self._require(login)
            deals = self._mt5.history_deals_get(date_from, date_to)
            orders = self._mt5.history_orders_get(date_from, date_to)
            self._require(login)

            if not deals and not retried_empty:
                # MT5 may need a moment to load history after initialize/login.
                retried_empty = True
                time.sleep(_EMPTY_RETRY_SEC)
                continue

            keys = _keys(deals)
            leftover = keys & stale
            if not leftover or time.monotonic() >= deadline:
                break
            time.sleep(_POLL_SEC)

        # Forget the old account even on failure: if the "before" picture was itself wrong, the next
        # sync starts clean instead of being refused forever. TradeJ still rejects known positions.
        self._before = (None, set())
        self._last_login = login
        if leftover:
            raise AccountMismatchError(
                f"MT5 still returns the previous account's history after switching to {login}. "
                "Nothing was imported; it will be retried on the next sync.")
        self._verified[login] = keys
        return deals or (), orders or ()

    def _require(self, login: int) -> None:
        current = self.current_login()
        if current != login:
            raise AccountMismatchError(
                f"MT5 switched to account {current} while reading history of {login}. "
                "Nothing was imported; it will be retried on the next sync.")
