"""
SL/TP tracker for the MT5 bridge.

MT5 history keeps SL/TP only on the *order* that opened/closed a position. When you open at
market and drag SL/TP onto the chart afterwards (typical for scalps), the history has nothing —
the levels exist only on the live position. So this module polls open positions about once a
second and remembers the SL/TP levels per position. fetch_deals() then uses them to fill the gaps.

Stored per "<login>:<position_id>":
    sl0 / tp0 — first non-zero level seen (the planned levels; used for RR and the chart)
    sl  / tp  — last non-zero level seen
    seen      — unix time the position was last observed (for pruning)
"""

import json
import os
import threading
import time

_PRUNE_AFTER_SEC = 90 * 86400


class SlTpTracker:
    def __init__(self, mt5, lock, try_init, path, interval=1.0):
        self._mt5 = mt5
        self._lock = lock          # the bridge's MT5 mutex — never touch MT5 without it
        self._try_init = try_init  # callable -> bool: make sure MT5 is initialized
        self._path = path
        self._interval = interval
        self._data = {}
        self._dirty = False
        self._data_lock = threading.Lock()
        self._stop = threading.Event()
        self._load()

    # ── public ────────────────────────────────────────────────────────────────

    def start(self):
        threading.Thread(target=self._run, name="sltp-tracker", daemon=True).start()

    def stop(self):
        self._stop.set()
        self._flush()

    def get(self, login, position_id):
        with self._data_lock:
            rec = self._data.get(f"{login}:{position_id}")
            return dict(rec) if rec else None

    # ── internals ─────────────────────────────────────────────────────────────

    def _load(self):
        try:
            with open(self._path, encoding="utf-8") as f:
                data = json.load(f)
            cutoff = time.time() - _PRUNE_AFTER_SEC
            self._data = {k: v for k, v in data.items() if v.get("seen", 0) >= cutoff}
        except (OSError, ValueError):
            self._data = {}

    def _flush(self):
        with self._data_lock:
            if not self._dirty:
                return
            snapshot = json.dumps(self._data)
            self._dirty = False
        tmp = self._path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(snapshot)
            os.replace(tmp, self._path)
        except OSError as e:
            print(f"sltp-tracker: cannot save {self._path}: {e}")

    def _run(self):
        backoff_until = 0.0
        while not self._stop.wait(self._interval):
            if time.time() < backoff_until:
                continue
            if not self._lock.acquire(blocking=False):
                continue  # a deals/bars request is using MT5 — skip this tick
            try:
                if not self._try_init():
                    backoff_until = time.time() + 30  # terminal not available, retry later
                    continue
                info = self._mt5.account_info()
                positions = self._mt5.positions_get()
                after = self._mt5.account_info()
            except Exception as e:
                print(f"sltp-tracker: {e}")
                continue
            finally:
                self._lock.release()

            if info is None or not positions:
                continue
            if after is None or after.login != info.login:
                continue  # account switched mid-read — can't tell whose positions these are
            self._record(info.login, positions)
            self._flush()

    def _record(self, login, positions):
        now = time.time()
        with self._data_lock:
            for p in positions:
                key = f"{login}:{p.identifier}"
                rec = self._data.get(key)
                if rec is None:
                    rec = {"sl0": 0.0, "tp0": 0.0, "sl": 0.0, "tp": 0.0, "seen": now}
                    self._data[key] = rec
                    self._dirty = True
                for field in ("sl", "tp"):
                    value = float(getattr(p, field) or 0.0)
                    if value and rec[field] != value:
                        rec[field] = value
                        self._dirty = True
                    if value and not rec[field + "0"]:
                        rec[field + "0"] = value
                        self._dirty = True
                rec["seen"] = now
