"""
MT5 Bridge — local HTTP server that connects to MetaTrader 5 and returns deal history.

Requirements:
    pip install MetaTrader5 flask

Usage:
    1. Open MetaTrader 5 terminal (any account — the bridge will log in with the credentials you pass).
    2. Run this script once:   python scripts/mt5_bridge.py
    3. Go to TradeJ → Import → MT5 Sync, select your account, enter investor password, click Sync.

Listens on http://0.0.0.0:8765 — accessible from any network interface (TradeJ backend).
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import threading
import time
import ctypes

try:
    import pystray
    from PIL import Image, ImageDraw
except ImportError:
    pystray = None

try:
    import MetaTrader5 as mt5
except ImportError:
    print("ERROR: MetaTrader5 package not found.")
    print("Install it with:  pip install MetaTrader5")
    sys.exit(1)

from guard_feed import GuardFeed
from mt5_session import AccountSession
from sltp_tracker import SlTpTracker

HOST = "0.0.0.0"
PORT = 8765

# Mutex so concurrent requests don't interfere with MT5 login state.
_mt5_lock = threading.Lock()

_initialized = False

# Ties history reads to the requested account (see mt5_session.py).
_session = AccountSession(mt5)


def _running_terminal_paths() -> list[str]:
    """Full paths of running MT5 terminals. Checked without touching MT5, so it never launches it."""
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name='terminal64.exe' OR Name='terminal.exe'\" "
             "| ForEach-Object { $_.ExecutablePath }"],
            capture_output=True, text=True, timeout=15, creationflags=0x08000000).stdout  # CREATE_NO_WINDOW
    except Exception:
        return []
    return [p.strip() for p in out.splitlines() if p.strip()]


def _terminal_running() -> bool:
    return bool(_running_terminal_paths())


def _init_running_terminal() -> bool:
    """mt5.initialize() attached to a terminal that is already running — never a freshly launched one.

    initialize() without `path` uses the default install, which launches a second terminal when several
    MT5 installs exist and the default one is closed. So pass the exact exe of a running terminal
    (MT5_PATH env var picks one if several run).
    """
    paths = _running_terminal_paths()
    if not paths:
        return False
    want = os.environ.get("MT5_PATH", "").lower()
    path = next((p for p in paths if want and p.lower() == want), paths[0])
    # A terminal that is still starting doesn't answer. The default timeout of 60 s blocks the bridge too long.
    return mt5.initialize(path=path, timeout=5000)


# Live account data for the trade guard (see guard_feed.py).
_guard_feed = GuardFeed(_running_terminal_paths)


def _try_init() -> bool:
    """For the background SL/TP tracker only (caller must hold _mt5_lock).

    Attaches to MT5 only when the terminal is already running — mt5.initialize() launches the
    terminal if it is closed, and a background poller must never do that. Returns False if unavailable.
    """
    global _initialized
    if _initialized and mt5.terminal_info() is None:
        mt5.shutdown()
        _initialized = False
    if not _initialized:
        if not _init_running_terminal():
            return False
        _initialized = True
    return True


# Remembers SL/TP of live positions — MT5 history loses them when they're set after entry.
_sltp = SlTpTracker(mt5, _mt5_lock, _try_init,
                    os.path.join(os.path.dirname(os.path.abspath(__file__)), "mt5_sltp_cache.json"))


def _ensure_session(login: int, password: str, server: str) -> None:
    """Initialize the MT5 connection once and reuse it for the life of the process.

    Calling mt5.initialize()/mt5.shutdown() on every request pops the MT5 terminal
    window to the foreground each time — so we connect once and only re-login when
    the caller asks for a different account than the one we're currently on. If the
    terminal is already logged into the correct account (e.g. with the real/write
    password), we reuse that session so we don't downgrade it to investor-only access.
    """
    global _initialized
    if _initialized and mt5.terminal_info() is None:
        # IPC link died — e.g. the MT5 terminal was closed and reopened. Reconnect.
        mt5.shutdown()
        _initialized = False

    if not _initialized:
        # mt5.initialize() would launch a closed terminal. The bridge must only work while the user
        # is running MT5 themselves — if it is closed, do nothing.
        if not _terminal_running():
            raise ConnectionError("MT5 terminal is not running. Start MetaTrader 5 first.")
        if not _init_running_terminal():
            raise RuntimeError(f"mt5.initialize() failed: {mt5.last_error()}")
        _initialized = True

    _session.ensure(login, password, server)


def _parse_dt(s: str) -> datetime:
    """Parse ISO 8601 datetime string (may or may not include Z/offset)."""
    s = s.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        # Fall back: treat as UTC naive
        return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _deal_entry_str(entry_code: int) -> str:
    if entry_code == mt5.DEAL_ENTRY_IN:
        return "DEAL_ENTRY_IN"
    if entry_code == mt5.DEAL_ENTRY_OUT:
        return "DEAL_ENTRY_OUT"
    if entry_code == mt5.DEAL_ENTRY_INOUT:
        return "DEAL_ENTRY_INOUT"
    return "DEAL_ENTRY_OTHER"


def _deal_type_str(type_code: int) -> str:
    if type_code == mt5.DEAL_TYPE_BUY:
        return "DEAL_TYPE_BUY"
    if type_code == mt5.DEAL_TYPE_SELL:
        return "DEAL_TYPE_SELL"
    return "DEAL_TYPE_OTHER"


def fetch_deals(login: int, password: str, server: str,
                date_from: datetime, date_to: datetime) -> list[dict]:
    """Connect to MT5 with the given credentials and return deals in the requested range."""
    with _mt5_lock:
        _ensure_session(login, password, server)

        # Ensure UTC-aware datetimes for the API call
        from_utc = date_from.astimezone(timezone.utc)
        to_utc   = date_to.astimezone(timezone.utc)

        deals, orders = _session.read_history(login, from_utc, to_utc)

        # Deals themselves carry no sl/tp — only the order that generated them does.
        # Build a ticket -> (sl, tp) lookup from orders in the same window.
        sl_tp_by_order = {o.ticket: (o.sl, o.tp) for o in orders}

        result = []
        for d in deals:
            sl, tp = sl_tp_by_order.get(d.order, (0.0, 0.0))
            if not sl or not tp:
                # Levels set after entry never reach the order history — use what the tracker saw live.
                seen = _sltp.get(login, d.position_id)
                if seen:
                    sl = sl or seen["sl0"]
                    tp = tp or seen["tp0"]
            result.append({
                "id":         str(d.ticket),
                "positionId": str(d.position_id),
                "type":       _deal_type_str(d.type),
                "entry":      _deal_entry_str(d.entry),
                "symbol":     d.symbol,
                "time":       datetime.utcfromtimestamp(d.time).strftime("%Y-%m-%dT%H:%M:%SZ"),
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


_TIMEFRAMES = {
    "M1":  "TIMEFRAME_M1",
    "M5":  "TIMEFRAME_M5",
    "M15": "TIMEFRAME_M15",
    "M30": "TIMEFRAME_M30",
    "H1":  "TIMEFRAME_H1",
    "H4":  "TIMEFRAME_H4",
    "D1":  "TIMEFRAME_D1",
}


def fetch_bars(login: int, password: str, server: str, symbol: str, timeframe: str,
               date_from: datetime, date_to: datetime) -> list[dict]:
    """Connect to MT5 and return OHLC bars for a symbol/timeframe/range."""
    tf_name = _TIMEFRAMES.get(timeframe.upper())
    if tf_name is None:
        raise ValueError(f"Unknown timeframe '{timeframe}'. Use one of: {', '.join(_TIMEFRAMES)}")
    tf_const = getattr(mt5, tf_name)

    with _mt5_lock:
        _ensure_session(login, password, server)

        from_utc = date_from.astimezone(timezone.utc)
        to_utc   = date_to.astimezone(timezone.utc)

        rates = mt5.copy_rates_range(symbol, tf_const, from_utc, to_utc)
        if rates is None or len(rates) == 0:
            time.sleep(1.5)
            rates = mt5.copy_rates_range(symbol, tf_const, from_utc, to_utc)
        if rates is None:
            return []

        return [
            {
                "time":   int(r["time"]),
                "open":   float(r["open"]),
                "high":   float(r["high"]),
                "low":    float(r["low"]),
                "close":  float(r["close"]),
                "volume": float(r["tick_volume"]),
            }
            for r in rates
        ]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quieter logging; never log the account password
        if self.path.startswith("/guard/state"):
            return  # polled every second
        line = re.sub(r"(password=)[^&\s]*", r"\1***", fmt % args)
        print(f"  {self.address_string()} {line}")

    def send_json(self, code: int, data):
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/guard/state":
            # Balances and trades without a password, so only for this PC.
            if self.client_address[0] != "127.0.0.1":
                self.send_json(403, {"error": "Local requests only"})
                return
            self.send_json(200, {"terminals": _guard_feed.state(parse_qs(parsed.query).get("path", []))})
            return
        if parsed.path not in ("/deals", "/bars"):
            self.send_json(404, {"error": "Not found. Use GET /deals or GET /bars"})
            return

        qs = parse_qs(parsed.query)

        def require(name: str) -> str:
            vals = qs.get(name)
            if not vals or not vals[0]:
                raise ValueError(f"Missing required query param: {name}")
            return vals[0]

        try:
            login    = int(require("login"))
            password = require("password")
            server   = require("server")
            date_from = _parse_dt(require("from"))
            date_to   = _parse_dt(require("to"))
            if parsed.path == "/bars":
                symbol    = require("symbol")
                timeframe = require("timeframe")
        except (ValueError, KeyError) as e:
            self.send_json(400, {"error": str(e)})
            return

        try:
            if parsed.path == "/deals":
                data = fetch_deals(login, password, server, date_from, date_to)
            else:
                data = fetch_bars(login, password, server, symbol, timeframe, date_from, date_to)
            self.send_json(200, data)
        except PermissionError as e:
            self.send_json(401, {"error": str(e)})
        except ConnectionError as e:
            self.send_json(503, {"error": str(e)})
        except ValueError as e:
            self.send_json(400, {"error": str(e)})
        except Exception as e:
            print(f"ERROR: {e}")
            self.send_json(500, {"error": str(e)})


class BridgeServer(ThreadingHTTPServer):
    """Threaded, so the guard gets an answer while a journal sync is running (MT5 calls hold _mt5_lock)."""
    allow_reuse_address = False  # on Windows it would let a second bridge share the port with a hung one


def _make_tray_icon():
    """Create a simple green circle icon for the tray."""
    img = Image.new("RGB", (64, 64), color=(30, 30, 30))
    draw = ImageDraw.Draw(img)
    draw.ellipse((8, 8, 56, 56), fill=(0, 180, 80))
    return img


if __name__ == "__main__":
    # Hide the console window on Windows
    ctypes.windll.user32.ShowWindow(ctypes.windll.kernel32.GetConsoleWindow(), 0)

    server = BridgeServer((HOST, PORT), Handler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    _sltp.start()

    if pystray is None:
        # No tray support — just block until Ctrl+C
        try:
            server_thread.join()
        except KeyboardInterrupt:
            server.shutdown()
        finally:
            _sltp.stop()
            _guard_feed.stop()
            if _initialized:
                mt5.shutdown()
    else:
        def on_stop(icon, item):
            icon.stop()
            server.shutdown()
            _sltp.stop()
            _guard_feed.stop()
            if _initialized:
                mt5.shutdown()

        icon = pystray.Icon(
            "MT5 Bridge",
            _make_tray_icon(),
            "MT5 Bridge :8765",
            menu=pystray.Menu(
                pystray.MenuItem("MT5 Bridge — port 8765", None, enabled=False),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("Stop", on_stop),
            ),
        )
        icon.run()  # blocks until Stop is chosen
