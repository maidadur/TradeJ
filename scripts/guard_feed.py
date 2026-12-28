"""
Live account feed for the MT5 trade guard (OrderManagerMT5/trade_guard).

The guard runs as SYSTEM and can't talk to a terminal in the user's session, so it asks the bridge.
Each terminal gets its own reader process: the MetaTrader5 package holds one terminal per process, and
the bridge's own connection is busy with journal syncs. A reader only reads, it never logs in or trades.

Reader process:  python guard_feed.py --read <path to terminal64.exe>   (one JSON line per second)
"""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

_CREATE_NO_WINDOW = 0x08000000
_RESPAWN_SEC = 5.0


def snapshot(mt5):
    """Account, recent deals and open positions as one dict, or None if they can't be tied together."""
    info = mt5.account_info()
    if info is None or not info.login:
        return {"login": None}
    now = datetime.now(timezone.utc)
    deals = mt5.history_deals_get(now - timedelta(days=2), now + timedelta(days=2))
    positions = mt5.positions_get()
    after = mt5.account_info()
    if deals is None or positions is None or after is None or after.login != info.login:
        return None
    return {
        "login": info.login,
        "server": info.server,
        "currency": info.currency,
        "balance": info.balance,
        "trade_allowed": bool(info.trade_allowed),  # False when logged in with the investor password
        "deals": [
            {
                "ticket": d.ticket,
                "position": d.position_id,
                "time": d.time,  # server wall-clock time written as if it were UTC
                "opens": d.entry == mt5.DEAL_ENTRY_IN,
                "net": d.profit + d.commission + d.swap + d.fee,
            }
            for d in deals if d.type in (mt5.DEAL_TYPE_BUY, mt5.DEAL_TYPE_SELL)
        ],
        "positions": {str(p.ticket): p.volume for p in positions},
    }


def _read_forever(path):
    import MetaTrader5 as mt5

    # initialize() launches a closed terminal, so call it once and exit when the terminal goes away.
    if not mt5.initialize(path=path, timeout=10000):
        print(f"guard-feed: initialize failed: {mt5.last_error()}", file=sys.stderr)
        return
    try:
        while mt5.terminal_info() is not None:
            data = snapshot(mt5)
            if data is not None:
                print(json.dumps(data), flush=True)
            time.sleep(1)
    except OSError:
        pass  # the bridge is gone
    finally:
        mt5.shutdown()


class GuardFeed:
    def __init__(self, running_paths, spawn=None):
        self._running_paths = running_paths  # callable -> paths of the running terminals
        self._spawn = spawn or self._spawn_reader
        self._lock = threading.Lock()
        self._readers = {}  # normalized path -> {"proc", "started", "data", "at"}

    def state(self, paths):
        """Latest snapshot of each terminal, with its age in seconds; None while there is none."""
        with self._lock:
            result = {}
            allowed = None
            for path in paths:
                key = os.path.normcase(path)
                reader = self._readers.get(key)
                if reader is None or (reader["proc"].poll() is not None
                                      and time.monotonic() - reader["started"] >= _RESPAWN_SEC):
                    if allowed is None:
                        # Never start a reader for a closed terminal or an arbitrary exe: it would launch it.
                        allowed = {os.path.normcase(p) for p in self._running_paths()}
                    if key not in allowed:
                        self._readers.pop(key, None)
                        result[path] = None
                        continue
                    reader = {"proc": self._spawn(path), "started": time.monotonic(), "data": None, "at": 0.0}
                    self._readers[key] = reader
                    threading.Thread(target=self._pump, args=(reader,), daemon=True).start()
                data = reader["data"]
                result[path] = {**data, "age": time.monotonic() - reader["at"]} if data else None
            return result

    def stop(self):
        with self._lock:
            for reader in self._readers.values():
                if reader["proc"].poll() is None:
                    reader["proc"].kill()
            self._readers.clear()

    @staticmethod
    def _spawn_reader(path):
        # stderr goes through the pipe too: a reader that inherits it keeps the bridge's log file open after
        # the bridge is gone, and then mt5_bridge_prod.bat can't start a new one.
        return subprocess.Popen([sys.executable, os.path.abspath(__file__), "--read", path], text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=_CREATE_NO_WINDOW)

    @staticmethod
    def _pump(reader):
        for line in reader["proc"].stdout:
            try:
                data = json.loads(line)
            except ValueError:
                print(line.rstrip(), flush=True)
                continue
            reader["at"] = time.monotonic()
            reader["data"] = data


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--read":
        _read_forever(sys.argv[2])
