"""
Live account feed for the MT5 trade guard (OrderManagerMT5/trade_guard).

The guard runs as SYSTEM and can't talk to a terminal in the user's session, so it asks this feed, which
the bridge starts. It is a process of its own because MetaTrader5.initialize() holds the GIL: when a terminal
doesn't answer, the whole bridge stands still for over a minute, and the guard must not be blind that long.

  python guard_feed.py --serve          GET http://127.0.0.1:8769/guard/state?path=<terminal64.exe>&path=...
  python guard_feed.py --read <path>    reader of one terminal, started by --serve, one JSON line per second

Each terminal has its own reader, since the MetaTrader5 package holds one terminal per process. A reader only
reads, it never logs in or trades.
"""

import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from mt5_deals import DealCache, deals_to_json

PORT = 8769
_CREATE_NO_WINDOW = 0x08000000
_RESPAWN_SEC = 5.0
_SETTLE_SEC = 20.0  # right after an account switch the history may still be the previous account's
_STUCK_SEC = 20.0  # initialize() may wait over a minute for a terminal that is still starting


def running_terminal_paths() -> list[str]:
    """Full paths of running MT5 terminals. Checked without touching MT5, so it never launches it."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='terminal64.exe' OR Name='terminal.exe'\" "
             "| ForEach-Object { $_.ExecutablePath }"],
            capture_output=True, text=True, timeout=15, creationflags=_CREATE_NO_WINDOW).stdout
    except Exception:
        return []
    return [p.strip() for p in out.splitlines() if p.strip()]


def snapshot(mt5):
    """Account, recent deals and open positions as one dict, or None if they can't be tied together."""
    info = mt5.account_info()
    if info is None or not info.login:
        return {"login": None}
    now = datetime.now(timezone.utc)
    period = now - timedelta(days=2), now + timedelta(days=2)
    deals = mt5.history_deals_get(*period)
    orders = mt5.history_orders_get(*period)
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
        "journal": deals_to_json(mt5, deals, orders or ()),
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
    def __init__(self, running_paths, spawn=None, cache=None):
        self._running_paths = running_paths  # callable -> paths of the running terminals
        self._spawn = spawn or self._spawn_reader
        self._cache = cache or DealCache()
        self._cache_lock = threading.Lock()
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
                if reader and reader["proc"].poll() is None and time.monotonic() - reader["at"] > _STUCK_SEC:
                    reader["proc"].kill()
                    reader = None
                if reader is None or (reader["proc"].poll() is not None
                                      and time.monotonic() - reader["started"] >= _RESPAWN_SEC):
                    if allowed is None:
                        # Never start a reader for a closed terminal or an arbitrary exe: it would launch it.
                        allowed = {os.path.normcase(p) for p in self._running_paths()}
                    if key not in allowed:
                        self._readers.pop(key, None)
                        result[path] = None
                        continue
                    now = time.monotonic()
                    reader = {"proc": self._spawn(path), "started": now, "data": None, "at": now}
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
        return subprocess.Popen([sys.executable, os.path.abspath(__file__), "--read", path], text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                creationflags=_CREATE_NO_WINDOW)

    def _pump(self, reader):
        account, since = None, 0.0
        for line in reader["proc"].stdout:
            try:
                data = json.loads(line)
            except ValueError:
                continue  # an error message of the reader
            now = time.monotonic()
            journal = data.pop("journal", None)
            reader["at"] = now
            reader["data"] = data
            if data["login"] is None:
                continue
            if account != (data["login"], data["server"]):
                account, since = (data["login"], data["server"]), now
            if now - since >= _SETTLE_SEC:
                with self._cache_lock:
                    self._cache.store(*account, journal)


class FeedServer(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows it would let a second copy share the port


def make_handler(feed):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_GET(self):
            url = urlparse(self.path)
            found = url.path == "/guard/state"
            data = {"terminals": feed.state(parse_qs(url.query).get("path", []))} if found else {"error": "Not found"}
            body = json.dumps(data).encode("utf-8")
            self.send_response(200 if found else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def _serve():
    feed = GuardFeed(running_terminal_paths)
    server = FeedServer(("127.0.0.1", PORT), make_handler(feed))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        sys.stdin.read()  # returns when the bridge is gone
    finally:
        feed.stop()


def start_server():
    """Start the feed from the bridge. It ends together with the bridge, but not when the bridge hangs."""
    # No inherited output: a surviving process would keep the bridge's log file open, and then
    # mt5_bridge_prod.bat could not start a new bridge.
    return subprocess.Popen([sys.executable, os.path.abspath(__file__), "--serve"],
                            stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=_CREATE_NO_WINDOW)


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        _serve()
    elif len(sys.argv) == 3 and sys.argv[1] == "--read":
        _read_forever(sys.argv[2])
