"""
Deals in the form TradeJ imports, and a copy of the recent ones on disk.

The trade guard closes MT5 when a limit is reached, before the journal could sync. The guard feed already reads
the deals every second, so it saves them here, and the bridge answers from the copy while MT5 is closed.
"""

import json
import os
import time
from datetime import datetime, timezone

CACHE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mt5_deals_cache.json")
_KEEP_SEC = 14 * 86400


def deals_to_json(mt5, deals, orders) -> list[dict]:
    entries = {mt5.DEAL_ENTRY_IN: "DEAL_ENTRY_IN", mt5.DEAL_ENTRY_OUT: "DEAL_ENTRY_OUT",
               mt5.DEAL_ENTRY_INOUT: "DEAL_ENTRY_INOUT"}
    types = {mt5.DEAL_TYPE_BUY: "DEAL_TYPE_BUY", mt5.DEAL_TYPE_SELL: "DEAL_TYPE_SELL"}
    # Deals themselves carry no sl/tp, only the order that generated them does.
    sl_tp_by_order = {o.ticket: (o.sl, o.tp) for o in orders}
    result = []
    for d in deals:
        sl, tp = sl_tp_by_order.get(d.order, (0.0, 0.0))
        result.append({
            "id":         str(d.ticket),
            "positionId": str(d.position_id),
            "type":       types.get(d.type, "DEAL_TYPE_OTHER"),
            "entry":      entries.get(d.entry, "DEAL_ENTRY_OTHER"),
            "symbol":     d.symbol,
            "time":       datetime.fromtimestamp(d.time, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "volume":     float(d.volume),
            "price":      float(d.price),
            "profit":     float(d.profit),
            "commission": float(d.commission),
            "swap":       float(d.swap),
            "comment":    d.comment,
            "stopLoss":   float(sl) if sl else None,
            "takeProfit": float(tp) if tp else None,
        })
    return result


def _identity(deal):
    # Tickets are unique per trade server only, so add enough to tell servers apart.
    return deal["id"], deal["time"], deal["symbol"], deal["price"]


class DealCache:
    """{"<login>@<server>": {deal id: deal}}. Written by the guard feed, read by the bridge."""

    def __init__(self, path=CACHE_FILE):
        self._path = path
        self._data = None

    def _load(self):
        for _ in range(10):
            try:
                with open(self._path, encoding="utf-8") as f:
                    return json.load(f)
            except (FileNotFoundError, ValueError):
                break
            except OSError:  # Windows refuses access while the feed replaces the file
                time.sleep(0.05)
        return {}

    def store(self, login, server, deals):
        if self._data is None:
            self._data = self._load()
        key = f"{login}@{server}"
        # Right after an account switch the terminal may still show the deals of the previous account.
        foreign = {_identity(d) for k, saved in self._data.items() if k != key for d in saved.values()}
        old = self._data.get(key, {})
        cutoff = _iso(time.time() - _KEEP_SEC)
        new = {i: d for i, d in old.items() if d["time"] >= cutoff}
        new.update({d["id"]: d for d in deals if _identity(d) not in foreign})
        if new == old:
            return
        self._data[key] = new
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._data, f)
            os.replace(tmp, self._path)
        except OSError:
            self._data = None  # the bridge is reading the file, try again on the next snapshot

    def read(self, login, server, date_from, date_to):
        """Saved deals of the account in the range, or None if there is no copy of this account."""
        saved = self._load().get(f"{login}@{server}")
        if saved is None:
            return None
        start, end = _iso(date_from.timestamp()), _iso(date_to.timestamp())
        return sorted((d for d in saved.values() if start <= d["time"] <= end), key=lambda d: d["time"])


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
