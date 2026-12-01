#!/usr/bin/env python3
"""
Runs the real autotp program against a made-up Webull account, for the README pictures.

Nothing goes to Webull. A stand-in broker plays a short script of option buys, the program
runs in dry run (so it never asks to place anything), and its settings, token and logs live
in a temporary folder that is deleted at the end. Your own config.ini is never read.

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
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import autotp  # noqa: E402

EXPIRY = "2026-11-27"

# What happens, in seconds after the program starts.
SCRIPT = [
    (1.5, "fill", ("B1", "SPY", "728", 40, 40, "3.50")),       # 40 fill at 3.50
    (3.0, "type", "tp 20"),
    (4.5, "fill", ("B2", "SPY", "727", 40, 15, "3.40")),       # 15 of 40 fill at 3.40
    (5.5, "fill", ("B2", "SPY", "727", 40, 40, "3.425")),      # the other 25 at 3.44 (average now 3.425)
    (7.0, "fill", ("B3", "SPXW", "7300", 10, 10, "4.85")),     # index option: 10-cent steps from $3
    (8.5, "type", "status"),
    (9.5, "type", "quit"),
]


def option_buy(key, underlying, strike, total, filled, avg):
    return {
        "client_order_id": f"DEMO{key}", "order_id": f"DEMO{key}", "symbol": underlying, "side": "BUY",
        "status": "FILLED" if filled == total else "PARTIAL_FILLED", "order_type": "LIMIT",
        "instrument_type": "OPTION", "option_strategy": "SINGLE", "time_in_force": "DAY",
        "total_quantity": str(total), "filled_quantity": str(filled), "filled_price": avg,
        "legs": [{"symbol": underlying, "side": "BUY", "quantity": str(total), "option_type": "PUT",
                  "strike_price": strike, "option_expire_date": EXPIRY}],
    }


class DemoBroker:
    """Stands in for WebullBroker: same methods, made-up orders, no network."""

    def __init__(self):
        self.lock = threading.Lock()
        # One buy that filled before the program started: it is left alone.
        self.orders = {"DEMOB0": option_buy("B0", "SPY", "730", 20, 20, "2.95")}
        self.events: "queue.Queue[dict]" = queue.Queue()

    def fill(self, key, underlying, strike, total, filled, avg):
        order = option_buy(key, underlying, strike, total, filled, avg)
        with self.lock:
            self.orders[order["client_order_id"]] = order
        scene = "FINAL_FILLED" if filled == total else "FILLED"
        self.events.put({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": scene})

    def accounts(self):
        return [{"account_id": "DEMO", "account_number": "DEMO", "account_type": "CASH"}]

    def open_orders(self, account_id, **kwargs):
        with self.lock:
            return [dict(o) for o in self.orders.values() if o["status"] != "FILLED"]

    def orders_since(self, account_id, since, max_pages=10, **kwargs):
        with self.lock:
            return [dict(o) for o in self.orders.values()]

    def order_detail(self, account_id, client_order_id, **kwargs):
        with self.lock:
            found = self.orders.get(client_order_id)
            return dict(found) if found else None

    def place_sell_limit(self, *args, **kwargs):
        raise autotp.BrokerError("the demo runs in dry run and never places orders")

    def run_events(self, account_id, on_payload, log, on_connected=None):
        time.sleep(0.3)
        if on_connected is not None:
            on_connected()
        while True:
            on_payload(self.events.get())


class Recorder:
    """Writes to the real console and keeps each line, marked as typed or printed."""

    def __init__(self, out):
        self.out = out
        self.lines = []
        self._partial = ""
        self._lock = threading.Lock()

    def write(self, text):
        with self._lock:
            self.out.write(text)
            self._partial += text
            while "\n" in self._partial:
                line, self._partial = self._partial.split("\n", 1)
                self.lines.append({"kind": "out", "text": line})
        return len(text)

    def typed(self, text):
        with self._lock:
            self.out.write(text + "\n")
            self.lines.append({"kind": "in", "text": text})

    def flush(self):
        self.out.flush()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run autotp against a made-up account (dry run, no network).")
    parser.add_argument("--clock", help="time to show at the start, HH:MM:SS (display only)")
    parser.add_argument("--speed", type=float, default=1.0, help="shown seconds per real second (display only)")
    parser.add_argument("--record", help="also save the lines as JSON to this file")
    args = parser.parse_args(argv)

    tmp = Path(tempfile.mkdtemp(prefix="autotp-demo-"))
    config = (ROOT / "config.example.ini").read_text(encoding="utf-8")
    config = config.replace("app_key =", "app_key = demo").replace("app_secret =", "app_secret = demo")
    (tmp / "config.ini").write_text(config, encoding="utf-8")

    recorder = Recorder(sys.stdout)
    broker = DemoBroker()
    started = time.time()
    steps = sorted(SCRIPT, key=lambda step: step[0])

    def wait_until(at):
        time.sleep(max(0.0, started + at - time.time()))

    def market():
        for at, kind, data in steps:
            if kind == "fill":
                wait_until(at)
                broker.fill(*data)

    typed = iter([(at, data) for at, kind, data in steps if kind == "type"])

    def scripted_input(prompt=""):
        try:
            at, text = next(typed)
        except StopIteration:
            raise EOFError
        wait_until(at)
        recorder.typed(text)
        return text

    saved = (sys.stdout, autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours)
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
    threading.Thread(target=market, name="demo-market", daemon=True).start()
    try:
        code = autotp.main(["--config", str(tmp / "config.ini")])
    finally:
        sys.stdout, autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours = saved
        for handler in list(log.handlers):
            handler.close()
            log.removeHandler(handler)
        shutil.rmtree(tmp, ignore_errors=True)
    if args.record:
        Path(args.record).write_text(json.dumps(recorder.lines, indent=1), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
