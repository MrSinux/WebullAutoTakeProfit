#!/usr/bin/env python3
"""
Runs the real autotp program against a made-up Webull account, for the README pictures.

Nothing goes to Webull. A stand-in broker on this PC plays a short script of option buys, takes
the program's sells, cancels and closes itself, and a key press is played by the script. The
program runs in live mode against that stand-in, so the window looks like a real session, but
nothing leaves the PC. Its settings, token and logs live in a temporary folder that is deleted
at the end. Your own config.ini is never read.

    python tools/console_demo.py
    python tools/console_demo.py --clock 22:31:05 --speed 12 --record console.json

--clock and --speed only change the times shown in the window. --record also saves every
line, marked as typed or printed, for the picture in docs/.
"""

from __future__ import annotations

import argparse
import builtins
import json
import logging
import queue
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import autotp  # noqa: E402

EXPIRY = "2026-11-27"

# What happens, in seconds after the program starts.
SCRIPT = [
    (1.5, "fill", ("B1", "SPY", "728", 40, 40, "3.50")),       # 40 fill at 3.50: one take-profit, $10
    (3.0, "type", "tp 50% +10, 30% +20, 20% +40"),
    (4.5, "fill", ("B2", "SPY", "727", 25, 25, "3.40")),       # 25 fill: three take-profits, 13, 7 and 5
    (5.5, "last", ("728", "3.39")),                            # the 728 put drops
    (6.5, "type", "close 728p"),
    (8.0, "last", ("727", "3.49")),
    (8.5, "key", "F13"),                                       # a macro pad's F13: close the 727 put
    (10.0, "type", "status"),
    (11.0, "type", "quit"),
]


def option_order(key, underlying, strike, total, filled, avg, side="BUY", status=None, limit=None):
    return {
        "client_order_id": key if side == "SELL" else f"DEMO{key}", "order_id": f"W{key}", "symbol": underlying,
        "side": side, "status": status or ("FILLED" if filled == total else "PARTIAL_FILLED"),
        "order_type": "LIMIT", "instrument_type": "OPTION", "option_strategy": "SINGLE", "time_in_force": "DAY",
        "total_quantity": str(total), "filled_quantity": str(filled), "filled_price": avg, "limit_price": limit,
        "legs": [{"symbol": underlying, "side": side, "quantity": str(total), "option_type": "PUT",
                  "strike_price": strike, "option_expire_date": EXPIRY}],
    }


class DemoBroker:
    """Stands in for WebullBroker: same methods, made-up orders and positions, no network."""

    def __init__(self):
        self.lock = threading.Lock()
        # One buy that filled before the program started: it is left alone.
        self.orders = {"DEMOB0": option_order("B0", "SPY", "730", 20, 20, "2.95")}
        self.holdings = {}   # strike -> [contracts, last price]
        self.events: "queue.Queue[dict]" = queue.Queue()

    def fill(self, key, underlying, strike, total, filled, avg):
        order = option_order(key, underlying, strike, total, filled, avg)
        with self.lock:
            self.orders[order["client_order_id"]] = order
            self.holdings[strike] = [filled, avg]
        scene = "FINAL_FILLED" if filled == total else "FILLED"
        self.events.put({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": scene})

    def last(self, strike, price):
        with self.lock:
            self.holdings[strike][1] = price

    def accounts(self):
        return [{"account_id": "DEMO", "account_number": "DEMO", "account_type": "CASH"}]

    def open_orders(self, account_id, **kwargs):
        with self.lock:
            return [dict(o) for o in self.orders.values() if o["status"] in ("SUBMITTED", "PARTIAL_FILLED")]

    def orders_since(self, account_id, since, max_pages=10, **kwargs):
        with self.lock:
            return [dict(o) for o in self.orders.values()]

    def order_detail(self, account_id, client_order_id, **kwargs):
        with self.lock:
            found = self.orders.get(client_order_id)
            return dict(found) if found else None

    def place_sell_limit(self, account_id, order, qty, price, client_order_id, close_intent):
        with self.lock:
            q = autotp.fmt_qty(qty)
            if client_order_id.startswith("ATPX"):  # a close: it sells at the bid, 2 cents under the last price
                strike = str(int(D(order.strike)))
                bid = f"{D(self.holdings[strike][1]) - D('0.02'):.2f}"
                self.orders[client_order_id] = option_order(client_order_id, order.underlying, strike, q, q, bid,
                                                            side="SELL", status="FILLED", limit=f"{price:.2f}")
                del self.holdings[strike]
            else:  # a take-profit: it waits for its price
                self.orders[client_order_id] = option_order(
                    client_order_id, order.underlying, str(int(D(order.strike))), q, "0", None,
                    side="SELL", status="SUBMITTED", limit=f"{price:.2f}")
        return {"client_order_id": client_order_id, "order_id": "W" + client_order_id}

    def cancel_order(self, account_id, client_order_id, **kwargs):
        with self.lock:
            self.orders[client_order_id]["status"] = "CANCELLED"

    def positions(self, account_id, **kwargs):
        with self.lock:
            return [{"instrument_type": "OPTION", "symbol": "SPY", "quantity": str(n), "last_price": last,
                     "legs": [{"symbol": "SPY", "option_type": "PUT", "option_exercise_price": strike,
                               "option_expire_date": EXPIRY, "quantity": str(n)}]}
                    for strike, (n, last) in self.holdings.items()]

    def run_events(self, account_id, on_payload, log, on_connected=None):
        time.sleep(0.3)
        if on_connected is not None:
            on_connected()
        while True:
            on_payload(self.events.get())


class DemoKeys(autotp.Hotkeys):
    """The keys as they work on Windows, pressed by the script instead of a hand (and silent)."""

    current = None

    def start(self) -> bool:
        self.sounds = False
        self.active = dict(enumerate(self.bindings, start=1))
        DemoKeys.current = self
        return True

    def press_key(self, key: str) -> None:
        for command, bound in self.active.values():
            if bound == key:
                self.press(command, key)


class Recorder:
    """Writes to the real console and keeps each line, marked as typed or printed."""

    def __init__(self, out):
        self.out = out
        self.lines = []
        self._partial = ""
        self._lock = threading.Lock()
        self._start = time.monotonic()

    def _at(self):
        return round(time.monotonic() - self._start, 2)  # seconds after the start, for the GIF's pace

    def write(self, text):
        with self._lock:
            self.out.write(text)
            self._partial += text
            while "\n" in self._partial:
                line, self._partial = self._partial.split("\n", 1)
                self.lines.append({"kind": "out", "text": line, "at": self._at()})
        return len(text)

    def typed(self, text):
        with self._lock:
            self.out.write(text + "\n")
            self.lines.append({"kind": "in", "text": text, "at": self._at()})

    def flush(self):
        self.out.flush()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run autotp against a made-up account (no network).")
    parser.add_argument("--clock", help="time to show at the start, HH:MM:SS (display only)")
    parser.add_argument("--speed", type=float, default=1.0, help="shown seconds per real second (display only)")
    parser.add_argument("--record", help="also save the lines as JSON to this file")
    args = parser.parse_args(argv)

    tmp = Path(tempfile.mkdtemp(prefix="autotp-demo-"))
    config = (ROOT / "config.example.ini").read_text(encoding="utf-8")
    config = config.replace("app_key =", "app_key = demo").replace("app_secret =", "app_secret = demo")
    config = config.replace("mode = dry-run", "mode = live")  # live against the stand-in: nothing leaves this PC
    (tmp / "config.ini").write_text(config, encoding="utf-8")

    recorder = Recorder(sys.stdout)
    broker = DemoBroker()
    started = time.time()
    steps = sorted(SCRIPT, key=lambda step: step[0])

    def wait_until(at):
        time.sleep(max(0.0, started + at - time.time()))

    def market():
        for at, kind, data in steps:
            if kind in ("fill", "last", "key"):
                wait_until(at)
            if kind == "fill":
                broker.fill(*data)
            elif kind == "last":
                broker.last(*data)
            elif kind == "key" and DemoKeys.current is not None:
                DemoKeys.current.press_key(data)

    typed = iter([(at, data) for at, kind, data in steps if kind == "type"])

    def scripted_input(prompt=""):
        try:
            at, text = next(typed)
        except StopIteration:
            raise EOFError
        wait_until(at)
        recorder.typed(text)
        return text

    saved = (sys.stdout, autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours,
             autotp.Hotkeys)
    sys.stdout = recorder
    log = autotp.setup_logging(tmp / "logs", queued=False)  # lines in order, and --clock can reach them
    if args.clock:
        h, m, s = (int(part) for part in args.clock.split(":"))
        shown = datetime.now().replace(hour=h, minute=m, second=s, microsecond=0).timestamp()
        for handler in log.handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                handler.formatter.converter = lambda secs: time.localtime(shown + (secs - started) * args.speed)
    autotp.WebullBroker = lambda settings, base_dir: broker
    autotp.BASE_DIR = tmp
    builtins.input = scripted_input
    autotp.us_market_hours = lambda now=None: True
    autotp.Hotkeys = DemoKeys
    threading.Thread(target=market, name="demo-market", daemon=True).start()
    try:
        code = autotp.main(["--config", str(tmp / "config.ini")])
    finally:
        (sys.stdout, autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours,
         autotp.Hotkeys) = saved
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)
        shutil.rmtree(tmp, ignore_errors=True)
    if args.record:
        Path(args.record).write_text(json.dumps(recorder.lines, indent=1), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
