"""Tests for the auto take-profit. Run from the program folder:  python -m unittest discover -s tests -v"""

import logging
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from decimal import Decimal as D
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import autotp  # noqa: E402

LOG = logging.getLogger("autotp-tests")
LOG.addHandler(logging.NullHandler())
LOG.propagate = False


def option_order(order_id, side="BUY", filled="0", total="40", avg=None, status="SUBMITTED",
                 underlying="SPY", strike="728.0", expiry="2026-11-26", right="PUT", coid=None, legs=None):
    raw = {
        "client_order_id": coid or f"C{order_id}",
        "order_id": order_id,
        "symbol": underlying,
        "side": side,
        "status": status,
        "order_type": "LIMIT",
        "instrument_type": "OPTION",
        "time_in_force": "DAY",
        "total_quantity": total,
        "filled_quantity": filled,
        "filled_price": avg,
        "limit_price": "3.50",
        "option_strategy": "SINGLE",
        "legs": legs if legs is not None else [{
            "id": "L1", "symbol": underlying, "side": side, "quantity": total, "option_type": right,
            "option_category": "AMERICAN", "strike_price": strike, "option_contract_multiplier": "100",
            "option_expire_date": expiry,
        }],
    }
    return raw


def stock_order(order_id, side="BUY", filled="10", avg="100"):
    return {"client_order_id": f"C{order_id}", "order_id": order_id, "symbol": "AAPL", "side": side,
            "status": "FILLED", "instrument_type": "EQUITY", "total_quantity": filled,
            "filled_quantity": filled, "filled_price": avg}


def position(qty="25", last="3.40", strike="729", right="PUT", expiry="2026-11-26", underlying="SPY", legs=None):
    """An option position in the shape of Webull's positions list (made-up numbers)."""
    return {"position_id": f"P{strike}{right[0]}", "currency": "USD", "quantity": qty, "symbol": underlying,
            "option_strategy": "SINGLE", "instrument_type": "OPTION", "last_price": last, "cost_price": "3.30",
            "unrealized_profit_loss": "0", "legs": legs if legs is not None else [{
                "leg_id": "L1", "symbol": underlying, "quantity": qty, "option_type": right,
                "option_expire_date": expiry, "option_exercise_price": strike,
                "option_contract_multiplier": "100", "option_contract_deliverable": "100", "expiration_type": "PM"}]}


class FakeBroker:
    def __init__(self):
        self.open = []
        self.history = []
        self.details = {}
        self.placed = []
        self.errors = []          # exceptions to raise on the next place calls
        self.ghost_success = False  # raise an unclear error but still record the order (like a timeout)
        self.calls = []           # which Webull lists and look-ups were called, in order
        self.detail_errors = []   # exceptions to raise on the next order look-ups
        self.holdings = []        # positions; when set, a sell for more contracts than are free is refused
        self.cancelled = []       # client order IDs cancelled
        self.cancel_errors = []   # exceptions to raise on the next cancels
        self.refuse_ids = ()      # sells whose client order ID contains one of these are always refused
        self.fill_sells = False   # sells fill the moment they're placed

    def cancel_order(self, account_id, client_order_id, **kw):
        self.calls.append("cancel")
        if self.cancel_errors:
            raise self.cancel_errors.pop(0)
        self.cancelled.append(client_order_id)
        self.open = [o for o in self.open if o.get("client_order_id") != client_order_id]

    def positions(self, account_id, **kw):
        self.calls.append("positions")
        return [dict(p) for p in self.holdings]

    def _free(self, order):
        """Contracts of this position that no open sell is holding (None if positions aren't modelled)."""
        held = next((autotp.parse_position(p) for p in self.holdings
                     if autotp.same_contract(autotp.parse_position(p).contract, order)), None)
        if held is None:
            return None
        busy = sum(D(o["total_quantity"]) - D(o["filled_quantity"]) for o in self.open
                   if o.get("side") == "SELL" and autotp.same_contract(autotp.parse_order(o), order))
        return held.qty - busy

    def open_orders(self, account_id, **kw):
        self.calls.append("open")
        return [dict(o) for o in self.open]

    def orders_since(self, account_id, since, max_pages=10, **kw):
        self.calls.append("history")
        return [dict(o) for o in self.history]

    def order_detail(self, account_id, client_order_id, **kw):
        self.calls.append("detail")
        if self.detail_errors:
            raise self.detail_errors.pop(0)
        found = self.details.get(client_order_id)
        if found is None:
            for o in self.open + self.history:
                if o.get("client_order_id") == client_order_id:
                    found = o
        return dict(found) if found else None

    def place_sell_limit(self, account_id, order, qty, price, client_order_id, close_intent):
        self.calls.append("place")
        if self.errors:
            err = self.errors.pop(0)
            if self.ghost_success and not err.rejected:
                self.details[client_order_id] = {"client_order_id": client_order_id, "side": "SELL", "status": "SUBMITTED"}
            raise err
        if any(part in client_order_id for part in self.refuse_ids):
            raise autotp.BrokerError("order refused", 417)
        free = self._free(order)
        if free is not None and qty > free:
            raise autotp.BrokerError("insufficient position", 417, "INSUFFICIENT_POSITION")
        self.placed.append(SimpleNamespace(coid=client_order_id, qty=qty, price=price, label=order.label,
                                           close_intent=close_intent, underlying=order.underlying))
        q = autotp.fmt_qty(qty)
        sell = option_order("W" + client_order_id, side="SELL", total=q, filled=q if self.fill_sells else "0",
                            avg=f"{price:.2f}" if self.fill_sells else None,
                            status="FILLED" if self.fill_sells else "SUBMITTED", underlying=order.underlying,
                            strike=order.strike, expiry=order.expiry, right=order.right, coid=client_order_id)
        sell["limit_price"] = f"{price:.2f}"
        self.details[client_order_id] = sell
        if not self.fill_sells:
            self.open.append(sell)  # it rests at Webull until it fills or is cancelled
        return {"client_order_id": client_order_id, "order_id": "W" + client_order_id}


class Base(unittest.TestCase):
    CONFIG = (ROOT / "config.example.ini").read_text(encoding="utf-8")

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = self.dir / "config.ini"
        self.cfg.write_text(self.CONFIG.replace("mode = dry-run", "mode = live"), encoding="utf-8")
        self.store = autotp.SettingsStore(self.cfg)
        self.broker = FakeBroker()
        self.notifier = autotp.Notifier(self.store, LOG)
        self.engine = autotp.TakeProfitEngine(self.broker, self.store, "ACCT", False, self.notifier, LOG,
                                              sleep=lambda s: None)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def set(self, section, key, value):
        self.store.save_value(section, key, value)


class TestTakeProfit(Base):
    def test_full_fill_sells_ten_dollars_above(self):
        self.engine.baseline()
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual(len(self.broker.placed), 1)
        p = self.broker.placed[0]
        self.assertEqual((p.qty, p.price), (D("40"), D("3.60")))
        self.assertEqual(p.label, "SPY 26 Nov 728 PUT")

    def test_twenty_and_fifty_dollars(self):
        self.engine.baseline()
        self.set("take_profit", "dollars_per_contract", "20")
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.set("take_profit", "dollars_per_contract", "50")
        self.broker.history.append(option_order("B2", filled="10", avg="2.15", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([p.price for p in self.broker.placed], [D("3.70"), D("2.65")])

    def test_partial_fills_get_their_own_sells(self):
        self.engine.baseline()
        order = option_order("B1", filled="15", avg="3.50", status="PARTIAL_FILLED")
        self.broker.open.append(order)
        self.engine.poll_once()
        order.update(filled_quantity="40", filled_price="3.52", status="FILLED")
        self.broker.open.remove(order)
        self.broker.history.append(order)
        self.engine.poll_once()
        got = [(p.qty, p.price) for p in self.broker.placed]
        # second batch: (3.52*40 - 3.50*15) / 25 = 3.532, + 0.10 = 3.632, rounded up to 3.64
        self.assertEqual(got, [(D("15"), D("3.60")), (D("25"), D("3.64"))])
        self.assertNotEqual(self.broker.placed[0].coid, self.broker.placed[1].coid)

    def test_same_fill_seen_twice_sells_once(self):
        self.engine.baseline()
        order = option_order("B1", filled="40", avg="3.50", status="FILLED")
        self.broker.history.append(order)
        self.broker.details[order["client_order_id"]] = order
        self.engine.on_event({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": "FINAL_FILLED"})
        self.engine.poll_once()
        self.engine.poll_once()
        self.assertEqual(len(self.broker.placed), 1)

    def test_parallel_triggers_sell_once(self):
        self.engine.baseline()
        order = option_order("B1", filled="40", avg="3.50", status="FILLED")
        self.broker.history.append(order)
        self.broker.details[order["client_order_id"]] = order
        threads = [threading.Thread(target=self.engine.on_event,
                                    args=({"client_order_id": order["client_order_id"], "side": "BUY",
                                           "scene_type": "FINAL_FILLED"},)) for _ in range(8)]
        threads.append(threading.Thread(target=self.engine.poll_once))
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(self.broker.placed), 1)

    def test_fills_before_start_are_left_alone(self):
        self.broker.history.append(option_order("OLD", filled="40", avg="3.00", status="FILLED"))
        resting = option_order("REST", filled="10", avg="2.00", status="PARTIAL_FILLED")
        self.broker.open.append(resting)
        self.engine.baseline()
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])
        resting.update(filled_quantity="40", filled_price="2.05", status="FILLED")
        self.engine.poll_once()
        self.assertEqual(len(self.broker.placed), 1)
        p = self.broker.placed[0]
        # only the 30 that filled after start: (2.05*40 - 2.00*10) / 30 = 2.0667, + 0.10 -> 2.17
        self.assertEqual((p.qty, p.price), (D("30"), D("2.17")))

    def test_resting_order_that_fills_after_leaving_the_window(self):
        resting = option_order("REST", filled="0", status="SUBMITTED")
        self.broker.open.append(resting)
        self.engine.baseline()
        self.engine.poll_once()
        self.broker.open.remove(resting)  # filled; too old to show in the 15-minute history window
        self.broker.details[resting["client_order_id"]] = dict(resting, filled_quantity="40",
                                                                filled_price="3.10", status="FILLED")
        self.engine.poll_once()
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D("40"), D("3.20"))])

    def test_ignores_sells_stocks_and_spreads(self):
        self.engine.baseline()
        two_legs = [{"symbol": "SPY", "option_type": "PUT", "strike_price": "728", "option_expire_date": "2026-11-26"},
                    {"symbol": "SPY", "option_type": "PUT", "strike_price": "725", "option_expire_date": "2026-11-26"}]
        self.broker.history += [
            option_order("S1", side="SELL", filled="40", avg="3.60", status="FILLED"),
            stock_order("ST1"),
            option_order("SP1", filled="5", avg="1.00", status="FILLED", legs=two_legs),
        ]
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])

    def test_symbol_filter(self):
        self.set("take_profit", "symbols", "QQQ")
        self.engine.baseline()
        self.broker.history.append(option_order("B1", filled="5", avg="3.50", status="FILLED"))
        self.broker.history.append(option_order("B2", filled="5", avg="1.20", status="FILLED", underlying="QQQ"))
        self.engine.poll_once()
        self.assertEqual([p.underlying for p in self.broker.placed], ["QQQ"])

    def test_dry_run_places_nothing(self):
        self.set("take_profit", "mode", "dry-run")
        self.engine.baseline()
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])
        self.assertEqual(self.engine.dry_runs, 1)
        self.assertIn("3.60", self.engine.last_action)

    def test_pause_skips(self):
        self.engine.baseline()
        self.engine.paused = True
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.engine.paused = False
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])  # skipped while paused, not queued

    def test_rejection_retries_on_coarser_price_step(self):
        self.engine.baseline()
        self.broker.errors.append(autotp.BrokerError("price not a valid increment", 417))
        self.broker.history.append(option_order("B1", filled="3", avg="3.52", status="FILLED", underlying="NVDA",
                                                strike="190.0"))
        self.engine.poll_once()
        self.assertEqual([p.price for p in self.broker.placed], [D("3.70")])  # 3.65 refused, then 10-cent step

    def test_refused_spy_sell_keeps_its_price(self):
        self.engine.baseline()
        self.broker.errors.append(autotp.BrokerError("insufficient position", 417))
        self.broker.history.append(option_order("B1", filled="40", avg="3.52", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([p.price for p in self.broker.placed], [D("3.62")])  # SPY moves in 1 cent at every price

    def test_bracket_buy_keeps_its_own_exits(self):
        self.engine.baseline()
        bracket = option_order("B1", filled="40", avg="3.50", status="FILLED")
        bracket["combo_type"] = "OTOCO"
        self.broker.history.append(bracket)
        self.broker.history.append(option_order("B2", filled="10", avg="2.00", status="FILLED"))
        self.engine.poll_once()
        self.engine.poll_once()
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D("10"), D("2.10"))])
        self.assertEqual(self.engine.failed, 0)

    def test_grouped_bracket_from_history_is_recognised(self):
        page = [{"client_order_id": "G1", "combo_type": "OTO", "orders": [option_order("B1", filled="5", avg="1.00")]}]
        self.assertEqual(autotp.parse_order(autotp.flatten_orders(page)[0]).combo, "OTO")

    def test_missing_fill_price_in_dry_run_is_not_a_failure(self):
        self.set("take_profit", "mode", "dry-run")
        self.engine.baseline()
        self.broker.history.append(option_order("B1", filled="40", avg=None, status="FILLED"))
        self.engine.poll_once()
        self.assertEqual((self.engine.failed, self.engine.dry_runs), (0, 1))
        self.assertEqual(list(self.notifier.sent), [])

    def test_unclear_error_does_not_double_sell(self):
        self.engine.baseline()
        self.broker.ghost_success = True
        self.broker.errors.append(autotp.BrokerError("read timed out", None))
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])  # the first try did reach Webull, so no second sell
        self.assertEqual(self.engine.placed, 1)
        self.assertEqual(self.engine.failed, 0)

    def test_gives_up_loudly(self):
        self.engine.baseline()
        self.broker.errors += [autotp.BrokerError("insufficient position", 417) for _ in range(4)]
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.engine.poll_once()
        self.assertEqual(self.broker.placed, [])
        self.assertEqual(self.engine.failed, 1)
        self.assertTrue(any("COULD NOT" in m for m in self.notifier.sent))

    def test_documented_event_payload_for_a_stock_is_ignored(self):
        payload = {"account_id": "X", "order_id": "036LVUOVRA8BV0KHKN60000000",
                   "client_order_id": "6adeba36fc174acd92538e990c06274e", "order_status": "PARTIAL_FILLED",
                   "symbol": "AAPL", "qty": "3.0", "filled_price": "10.0", "filled_qty": "1.0", "side": "BUY",
                   "scene_type": "FILLED", "category": "US_STOCK", "order_type": "LIMIT"}
        self.broker.details[payload["client_order_id"]] = stock_order("036LVUOVRA8BV0KHKN60000000")
        self.engine.on_event(payload)
        self.engine.on_event('{"side": "SELL", "scene_type": "FINAL_FILLED", "client_order_id": "x"}')
        self.engine.on_event(b"not json")
        self.assertEqual(self.broker.placed, [])


class TestPrices(unittest.TestCase):
    def setUp(self):
        self.s = autotp.Settings(tp_dollars=D("10"))

    def t(self, fill, underlying, **kw):
        s = autotp.Settings(**dict(vars_of(self.s), **kw))
        return autotp.target_price(D(fill), s, underlying)

    def test_steps(self):
        self.assertEqual(self.t("3.50", "SPY"), D("3.60"))
        self.assertEqual(self.t("3.505", "SPY"), D("3.61"))        # rounds up
        self.assertEqual(self.t("3.52", "NVDA"), D("3.65"))        # 5-cent steps from $3
        self.assertEqual(self.t("2.47", "NVDA"), D("2.57"))        # 1-cent steps under $3
        self.assertEqual(self.t("2.93", "NVDA"), D("3.05"))        # crosses $3
        self.assertEqual(self.t("4.20", "SPXW"), D("4.30"))
        self.assertEqual(self.t("2.93", "SPXW"), D("3.10"))        # 5/10-cent index steps
        self.assertEqual(self.t("0.07", "SPY"), D("0.17"))

    def test_nearest_rounding(self):
        self.assertEqual(self.t("3.52", "NVDA", rounding="nearest"), D("3.60"))
        self.assertEqual(self.t("3.505", "SPY", rounding="nearest"), D("3.61"))

    def test_never_at_or_below_fill(self):
        self.assertGreater(self.t("3.52", "NVDA", tp_dollars=D("1"), rounding="nearest"), D("3.52"))

    def test_market_hours(self):
        from datetime import datetime, timezone
        utc = lambda *a: datetime(*a, tzinfo=timezone.utc)
        self.assertTrue(autotp.us_market_hours(utc(2026, 11, 25, 15, 0)))     # Wed 10:00 New York
        self.assertFalse(autotp.us_market_hours(utc(2026, 11, 25, 22, 0)))    # 17:00
        self.assertFalse(autotp.us_market_hours(utc(2026, 11, 28, 15, 0)))    # Saturday
        self.assertTrue(autotp.us_market_hours(utc(2026, 7, 15, 13, 35)))     # 9:35 summer time
        self.assertFalse(autotp.us_market_hours(utc(2026, 7, 15, 13, 20)))    # 9:20 summer time
        self.assertTrue(autotp.us_market_hours(utc(2026, 3, 9, 13, 30)))      # day after clocks change

    def test_parse_tp(self):
        self.assertEqual(autotp.parse_tp("$20"), D("20"))
        self.assertEqual(autotp.parse_tp(" 12.5 "), D("12.5"))
        for bad in ("abc", "0", "-5", "5000", "nan", ""):
            with self.assertRaises(ValueError):
                autotp.parse_tp(bad)
        self.assertEqual(autotp.fmt_dollars(D("20")), "20")
        self.assertEqual(autotp.fmt_dollars(D("12.50")), "12.5")


def vars_of(settings):
    return {f: getattr(settings, f) for f in settings.__dataclass_fields__}


class TestOrdersAndIds(unittest.TestCase):
    def test_shapes(self):
        history = {"data": [{"client_order_id": "A", "combo_type": "NORMAL",
                             "orders": [option_order("B1", filled="1", avg="1")]}], "pagination_key": None}
        detail = {"client_order_id": "A", "combo_type": "NORMAL", "orders": [option_order("B2")]}
        self.assertEqual([o["order_id"] for o in autotp.flatten_orders(history)], ["B1"])
        self.assertEqual([o["order_id"] for o in autotp.flatten_orders(detail)], ["B2"])
        self.assertEqual(len(autotp.flatten_orders([option_order("B3")])), 1)

    def test_real_webull_history_shape(self):
        # Same shape as Webull's order history for an app-placed 0DTE buy (made-up order).
        page = [{"client_order_id": "0A1B2C3D4E5F6G7H8J9K000000", "combo_type": "NORMAL", "orders": [{
            "symbol": "SPY", "side": "BUY", "status": "FILLED",
            "legs": [{"id": "0A1B2C3D4E5F6G7H8J9K000000", "quantity": "40.000000", "side": "BUY", "symbol": "SPY",
                      "option_type": "PUT", "option_expire_date": "2026-11-27", "strike_price": "728.000000",
                      "option_category": "AMERICAN", "option_contract_multiplier": "100.000000",
                      "option_contract_deliverable": "100.000000"}],
            "client_order_id": "0A1B2C3D4E5F6G7H8J9K000000", "order_type": "LIMIT", "instrument_type": "OPTION",
            "order_id": "0A1B2C3D4E5F6G7H8J9K000000", "support_trading_session": "CORE", "total_quantity": "40",
            "filled_quantity": "40", "place_time": "1795800000000", "option_strategy": "SINGLE",
            "place_time_at": "2026-11-27T15:20:00.000Z", "filled_time": "1795800004000",
            "filled_time_at": "2026-11-27T15:20:04.000Z", "filled_price": "3.500000", "time_in_force": "DAY",
            "limit_price": "3.500000"}]}]
        orders = [autotp.parse_order(o) for o in autotp.flatten_orders(page)]
        self.assertEqual(len(orders), 1)
        o = orders[0]
        self.assertEqual((o.side, o.underlying, o.strike, o.expiry, o.right), ("BUY", "SPY", "728.00", "2026-11-27", "PUT"))
        self.assertEqual((o.filled_qty, o.avg_price), (D("40"), D("3.500000")))
        self.assertEqual((o.label, o.combo), ("SPY 27 Nov 728 PUT", "NORMAL"))
        self.assertEqual(autotp.target_price(o.avg_price, autotp.Settings(), o.underlying), D("3.60"))

    def test_occ_symbol_without_legs(self):
        raw = {"order_id": "X", "symbol": "SPY261126P00728000", "side": "BUY", "filled_quantity": "2",
               "filled_price": "1.5", "instrument_type": "OPTION"}
        o = autotp.parse_order(raw)
        self.assertEqual((o.underlying, o.expiry, o.right, o.strike), ("SPY", "2026-11-26", "PUT", "728.00"))

    def test_ids(self):
        a = autotp.tp_client_order_id("0352U72LQI6DT0KF41GK000000", D("40"))
        self.assertEqual(a, autotp.tp_client_order_id("0352U72LQI6DT0KF41GK000000", D("40")))
        self.assertNotEqual(a, autotp.tp_client_order_id("0352U72LQI6DT0KF41GK000000", D("41")))
        for attempt in range(4):
            coid = autotp.tp_client_order_id("X" * 40, D("99999"), attempt)
            self.assertLessEqual(len(coid), 32)
            self.assertRegex(coid, r"^[A-Za-z0-9_-]+$")


class TestSettingsAndCommands(Base):
    def test_config_briefly_missing_keeps_settings(self):
        import os
        self.set("take_profit", "dollars_per_contract", "25")
        moved = self.cfg.with_name("config.saving")
        os.replace(self.cfg, moved)                      # an editor replacing the file
        self.assertFalse(self.store.maybe_reload())
        self.assertEqual(self.store.settings.tp_dollars, D("25"))
        os.replace(moved, self.cfg)
        self.cfg.write_text(self.cfg.read_text(encoding="utf-8").replace("dollars_per_contract = 25",
                                                                         "dollars_per_contract = 30"), encoding="utf-8")
        os.utime(self.cfg, (time.time() + 5, time.time() + 5))
        self.assertTrue(self.store.maybe_reload())
        self.assertEqual(self.store.settings.tp_dollars, D("30"))

    def test_half_saved_config_keeps_settings(self):
        import os
        self.set("take_profit", "dollars_per_contract", "25")
        self.cfg.write_text("[webull]\napp_key =\n", encoding="utf-8")   # cut off mid-save
        os.utime(self.cfg, (time.time() + 5, time.time() + 5))
        self.assertFalse(self.store.maybe_reload())
        self.assertEqual(self.store.settings.tp_dollars, D("25"))

    def test_save_value_keeps_comments(self):
        self.set("take_profit", "dollars_per_contract", "25")
        text = self.cfg.read_text(encoding="utf-8")
        self.assertIn("dollars_per_contract = 25\n", text)
        self.assertIn("; Dollars per contract above your fill.", text)
        self.assertEqual(self.store.settings.tp_dollars, D("25"))

    def test_inline_comment_survives(self):
        self.cfg.write_text(self.cfg.read_text().replace("dollars_per_contract = 10",
                                                         "dollars_per_contract = 10   ; my usual"), encoding="utf-8")
        self.store.reload(force=True)
        self.assertEqual(self.store.settings.tp_dollars, D("10"))
        self.set("take_profit", "dollars_per_contract", "50")
        self.assertIn("dollars_per_contract = 50   ; my usual", self.cfg.read_text())
        self.assertEqual(self.store.settings.tp_dollars, D("50"))

    def test_missing_key_is_added(self):
        self.cfg.write_text("[take_profit]\nmode = live\n", encoding="utf-8")
        self.store.reload(force=True)
        self.set("take_profit", "dollars_per_contract", "30")
        self.set("advanced", "poll_seconds", "2")
        self.assertEqual(self.store.settings.tp_dollars, D("30"))
        self.assertEqual(self.store.settings.poll_seconds, 2.0)

    def test_commands(self):
        console = autotp.Console(self.engine, self.store, threading.Event())
        self.assertIn("$20 a contract", console.handle("tp 20"))
        self.assertEqual(self.store.settings.tp_dollars, D("20"))
        self.assertIn("$50 a contract", console.handle("$50"))
        self.assertEqual(self.store.settings.tp_dollars, D("50"))
        self.assertIn("isn't a dollar amount", console.handle("tp abc"))
        self.assertEqual(self.store.settings.tp_dollars, D("50"))
        console.handle("dry")
        self.assertFalse(self.store.settings.live)
        console.handle("live")
        self.assertTrue(self.store.settings.live)
        console.handle("pause")
        self.assertTrue(self.engine.paused)
        console.handle("resume")
        self.assertFalse(self.engine.paused)
        self.assertIn("Take-profit: $50 a contract", console.handle("status"))
        stop = threading.Event()
        autotp.Console(self.engine, self.store, stop).handle("quit")
        self.assertTrue(stop.is_set())

    def test_tp_command_takes_levels_and_percents(self):
        console = autotp.Console(self.engine, self.store, threading.Event())
        reply = console.handle("tp 50% +10, 30% +20, 20% +40")
        self.assertIn("50% at +$10, 30% at +$20, 20% at +$40", reply)
        self.assertIn("levels = 50% +10, 30% +20, 20% +40\n", self.cfg.read_text(encoding="utf-8"))
        self.assertEqual(len(self.store.settings.tp_levels), 3)
        self.assertIn("add up to 80%", console.handle("tp 50% +10, 30% +20"))
        self.assertEqual(len(self.store.settings.tp_levels), 3)              # a mistake changes nothing
        self.assertIn("$15 a contract", console.handle("tp 15"))             # back to one dollar take-profit
        self.assertEqual((self.store.settings.tp_levels, self.store.settings.tp_dollars), ((), D(15)))
        self.assertIn("levels =\n", self.cfg.read_text(encoding="utf-8"))
        self.assertIn("5% above your fill", console.handle("5%"))
        self.assertIn("Take-profit is 5% above your fill", console.handle("tp"))
        self.assertIn("50% at +$10", console.handle("50% +10, 50% +20"))

    def test_levels_and_close_floor_in_config(self):
        text = self.cfg.read_text(encoding="utf-8")
        self.cfg.write_text(text.replace("levels =", "levels = 70% +10, 30% +5%")
                            .replace("close_floor_percent = 20", "close_floor_percent = 10"), encoding="utf-8")
        self.store.reload(force=True)
        s = self.store.settings
        self.assertEqual(([lv.percent for lv in s.tp_levels], s.close_floor), ([False, True], D(10)))
        for bad in ("levels = 70% +10", "close_floor_percent = 95"):
            key = bad.split(" =")[0]
            self.cfg.write_text(re.sub(rf"(?m)^{key} =.*$", bad, text), encoding="utf-8")
            with self.assertRaises(ValueError):
                self.store.reload(force=True)

    def test_status_shows_its_open_sells(self):
        self.engine.baseline()
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertIn("1 of its sells open now", self.engine.status_text())

    def test_window_keeps_working_after_an_error(self):
        import builtins
        import contextlib
        import io
        console = autotp.Console(self.engine, self.store, threading.Event())
        console.handle = lambda line: (_ for _ in ()).throw(RuntimeError("boom"))
        lines = iter(["status"])
        old = builtins.input
        builtins.input = lambda prompt="": next(lines)   # then StopIteration... ends like EOF below
        out = io.StringIO()
        try:
            builtins.input = lambda prompt="", _l=lines: next(_l, None) or (_ for _ in ()).throw(EOFError())
            with contextlib.redirect_stdout(out):
                console.run()
        finally:
            builtins.input = old
        self.assertIn("That didn't work (boom)", out.getvalue())

    def test_new_tp_applies_to_next_fill(self):
        self.engine.baseline()
        console = autotp.Console(self.engine, self.store, threading.Event())
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        console.handle("tp 50")
        self.broker.history.append(option_order("B2", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([p.price for p in self.broker.placed], [D("3.60"), D("4.00")])


class TestLevels(unittest.TestCase):
    """Several take-profits, and percent ones (version 1.3)."""

    THREE = "50% +10, 30% +20, 20% +40"

    def test_parse(self):
        one = autotp.parse_levels("10")
        self.assertEqual(one, (autotp.TpLevel(D(100), D(10)),))
        self.assertEqual(autotp.parse_levels("+$12.5")[0].amount, D("12.5"))
        self.assertEqual(autotp.parse_levels("5%"), (autotp.TpLevel(D(100), D(5), True),))
        three = autotp.parse_levels(self.THREE)
        self.assertEqual([(lv.share, lv.amount, lv.percent) for lv in three],
                         [(D(50), D(10), False), (D(30), D(20), False), (D(20), D(40), False)])
        two = autotp.parse_levels("50%+10; 50% at +5%")
        self.assertEqual([(lv.amount, lv.percent) for lv in two], [(D(10), False), (D(5), True)])
        self.assertEqual(autotp.parse_levels(""), ())

    def test_bad_levels_are_explained(self):
        cases = {"50% +10, 30% +20": "add up to 80%", "abc": "isn't a dollar amount",
                 "50% +10 50% +20": "commas", "150% +10": "between 0% and 100%",
                 "20% +1, 20% +2, 20% +3, 20% +4, 10% +5, 10% +6": "At most 5", "50% +0, 50% +10": "between $1",
                 "50% +10, 50% x": "share then its target"}
        for text, words in cases.items():
            with self.assertRaises(ValueError, msg=text) as caught:
                autotp.parse_levels(text)
            self.assertIn(words, str(caught.exception), text)

    def test_split_gives_spare_contracts_to_the_first_targets(self):
        three = autotp.parse_levels(self.THREE)
        self.assertEqual(autotp.split_qty(D(25), three), [D(13), D(7), D(5)])
        self.assertEqual(autotp.split_qty(D(2), three), [D(2), D(0), D(0)])
        self.assertEqual(autotp.split_qty(D(10), autotp.parse_levels("33% +10, 33% +20, 34% +30")),
                         [D(4), D(3), D(3)])
        self.assertEqual(autotp.split_qty(D(1), autotp.parse_levels("50% +10, 50% +20")), [D(1), D(0)])

    def test_partial_fills_end_up_split_like_the_whole_buy(self):
        three = autotp.parse_levels(self.THREE)
        entry = autotp.LedgerEntry()
        for _ in range(25):                       # 25 fills of one contract each
            entry.split(D(1), three)
        self.assertEqual(entry.per_level, [D(13), D(7), D(5)])
        entry = autotp.LedgerEntry()
        self.assertEqual(entry.split(D(10), three), [D(5), D(3), D(2)])
        self.assertEqual(entry.split(D(15), three), [D(8), D(4), D(3)])     # 13/7/5 in all
        self.assertEqual(entry.split(D(4), autotp.parse_levels("50% +5, 50% +6")), [D(2), D(2)])  # levels changed

    def test_percent_targets(self):
        s = autotp.Settings()
        five = autotp.TpLevel(D(100), D(5), True)
        self.assertEqual(autotp.target_price(D("3.50"), s, "SPY", level=five), D("3.68"))     # 3.675 rounded up
        ten = autotp.TpLevel(D(100), D(10), True)
        self.assertEqual(autotp.target_price(D("3.52"), s, "NVDA", level=ten), D("3.90"))     # 3.872, 5-cent steps
        self.assertEqual(autotp.target_price(D("0.05"), s, "SPY", level=five), D("0.06"))     # always above the fill

    def test_describe(self):
        self.assertEqual(autotp.describe_tp(autotp.Settings()), "$10 a contract ($0.10 above your fill)")
        pct = autotp.Settings(tp_levels=autotp.parse_levels("5%"))
        self.assertEqual(autotp.describe_tp(pct), "5% above your fill")
        multi = autotp.Settings(tp_levels=autotp.parse_levels("50% +10, 50% +5%"))
        self.assertEqual(autotp.describe_tp(multi), "50% at +$10, 50% at +5% (spare contracts go to the first)")
        self.assertEqual(autotp.levels_spec(multi.tp_levels), "50% +10, 50% +5%")

    def test_ids(self):
        key = "0352U72LQI6DT0KF41GK000000"
        self.assertEqual(autotp.tp_client_order_id(key, D(40)), autotp.tp_client_order_id(key, D(40), 0, 0))
        ids = {autotp.tp_client_order_id(key, D(40), 0, n) for n in range(4)}
        self.assertEqual(len(ids), 4)
        longest = autotp.tp_client_order_id("X" * 40, D("99999"), 3, 5)
        self.assertLessEqual(len(longest), 32)
        order = autotp.parse_order(option_order("B1", filled="1", avg="1"))
        close = autotp.close_client_order_id(order, D(99999), 3)
        self.assertTrue(close.startswith("ATPX"))
        self.assertLessEqual(len(close), 32)
        for coid in (longest, close):
            self.assertRegex(coid, r"^[A-Za-z0-9_-]+$")

    def test_contract_matcher(self):
        put = autotp.parse_order(option_order("B1", strike="729.0", right="PUT"))
        call = autotp.parse_order(option_order("B2", strike="731.0", right="CALL"))
        half = autotp.parse_order(option_order("B3", strike="729.5", right="CALL"))
        m = autotp.contract_matcher("729p")
        self.assertTrue(m(put) and not m(call))
        self.assertTrue(autotp.contract_matcher("731 call")(call))
        self.assertTrue(autotp.contract_matcher("SPY 729.5c")(half))
        self.assertFalse(autotp.contract_matcher("qqq 729p")(put))
        self.assertTrue(autotp.contract_matcher("SPY261126P00729000")(put))
        self.assertIsNone(autotp.contract_matcher("all"))
        self.assertIsNone(autotp.contract_matcher(""))
        with self.assertRaises(ValueError):
            autotp.contract_matcher("the put")

    def test_positions(self):
        h = autotp.parse_position(position())
        self.assertEqual((h.qty, h.last, h.contract.label), (D(25), D("3.40"), "SPY 26 Nov 729 PUT"))
        self.assertEqual(h.contract.strike, "729.00")
        occ_only = position(legs=[{"leg_id": "L1", "symbol": "SPY261126C00731500", "quantity": "3"}])
        h = autotp.parse_position(occ_only)
        self.assertEqual((h.contract.underlying, h.contract.right, h.contract.strike, h.contract.expiry),
                         ("SPY", "CALL", "731.50", "2026-11-26"))
        self.assertIsNone(autotp.parse_position(position(qty="-2")))           # short: never "closed" by a sell
        self.assertIsNone(autotp.parse_position(dict(position(), instrument_type="EQUITY")))
        two = position()
        two["legs"] = two["legs"] * 2
        self.assertIsNone(autotp.parse_position(two))                           # spreads are left alone

    def test_close_price(self):
        s = autotp.Settings()
        self.assertEqual(autotp.close_price(D("3.40"), s, "SPY"), D("2.72"))
        self.assertEqual(autotp.close_price(D("4.07"), s, "NVDA"), D("3.25"))    # 3.256, down to a 5-cent step
        self.assertEqual(autotp.close_price(D("0.03"), s, "SPY"), D("0.02"))
        self.assertEqual(autotp.close_price(D("0.01"), s, "SPY"), D("0.01"))     # never below one step
        self.assertEqual(autotp.close_price(D("3.40"), autotp.Settings(close_floor=D(10)), "SPY"), D("3.06"))


class TestSeveralTakeProfits(Base):
    def setUp(self):
        super().setUp()
        self.set("take_profit", "levels", TestLevels.THREE)
        self.engine.baseline()

    def test_one_fill_gets_three_sells(self):
        self.broker.history.append(option_order("B1", filled="25", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        got = [(p.qty, p.price) for p in self.broker.placed]
        self.assertEqual(got, [(D(13), D("3.60")), (D(7), D("3.70")), (D(5), D("3.90"))])
        self.assertEqual([p.coid[-2:] for p in self.broker.placed], ["L1", "L2", "L3"])
        self.assertIn("(3 of 3)", self.engine.last_action)

    def test_partial_fills(self):
        order = option_order("B1", filled="10", avg="3.50", status="PARTIAL_FILLED", total="25")
        self.broker.open.append(order)
        self.engine.poll_once()
        order.update(filled_quantity="25", filled_price="3.52", status="FILLED")
        self.engine.poll_once()
        got = [(p.qty, p.price) for p in self.broker.placed]
        # the other 15 averaged (3.52*25 - 3.50*10) / 15 = 3.5333
        self.assertEqual(got, [(D(5), D("3.60")), (D(3), D("3.70")), (D(2), D("3.90")),
                               (D(8), D("3.64")), (D(4), D("3.74")), (D(3), D("3.94"))])
        self.assertEqual(len({p.coid for p in self.broker.placed}), 6)

    def test_small_fill_skips_empty_targets(self):
        self.broker.history.append(option_order("B1", filled="2", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D(2), D("3.60"))])

    def test_one_target_failing_leaves_the_others(self):
        self.broker.refuse_ids = ("L2",)
        self.broker.history.append(option_order("B1", filled="25", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([p.coid[-2:] for p in self.broker.placed], ["L1", "L3"])
        self.assertEqual((self.engine.placed, self.engine.failed), (2, 1))
        self.assertTrue(any("COULD NOT place the take-profit for 7 x SPY 26 Nov 728 PUT (2 of 3)" in m
                            for m in self.notifier.sent))

    def test_dry_run(self):
        self.set("take_profit", "mode", "dry-run")
        self.broker.history.append(option_order("B1", filled="25", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual((self.broker.placed, self.engine.dry_runs), ([], 3))

    def test_percent_take_profit(self):
        self.set("take_profit", "levels", "5%")
        self.broker.history.append(option_order("B1", filled="40", avg="3.50", status="FILLED"))
        self.engine.poll_once()
        p = self.broker.placed[0]
        self.assertEqual((p.qty, p.price), (D(40), D("3.68")))
        self.assertEqual(p.coid, autotp.tp_client_order_id("B1", D(40)))  # one take-profit keeps the old IDs


class TestCancelAndClose(Base):
    def setUp(self):
        super().setUp()
        self.engine.CLOSE_FILL_WAIT = 0
        self.console = autotp.Console(self.engine, self.store, threading.Event())
        self.engine.baseline()

    def fill(self, order_id="B1", qty="25", strike="729.0", right="PUT", avg="3.30"):
        self.broker.history.append(option_order(order_id, filled=qty, total=qty, avg=avg, status="FILLED",
                                                strike=strike, right=right))
        self.engine.poll_once()

    def test_cancel_cancels_only_its_own_sells(self):
        self.fill()
        mine = self.broker.placed[0].coid
        self.broker.open.append(option_order("APP1", side="SELL", total="5", strike="729.0", coid="APPSELL1"))
        self.engine.poll_once()
        reply = self.console.handle("cancel")
        self.assertEqual(self.broker.cancelled, [mine])
        self.assertIn("Cancelled 1 sell(s): 25 x SPY 26 Nov 729 PUT @ 3.40", reply)
        self.assertEqual(self.engine.open_sells, {})
        self.assertIn("No open sells", self.console.handle("cancel"))

    def test_cancel_one_contract(self):
        self.fill("B1", strike="729.0", right="PUT")
        self.fill("B2", strike="731.0", right="CALL")
        self.console.handle("cancel 731c")
        self.assertEqual(self.broker.cancelled, [self.broker.placed[1].coid])
        self.assertEqual(len(self.engine.open_sells), 1)

    def test_cancel_in_dry_run_cancels_nothing(self):
        self.fill()
        self.set("take_profit", "mode", "dry-run")
        self.assertIn("DRY RUN: would cancel 1 sell(s)", self.console.handle("cancel"))
        self.assertEqual(self.broker.cancelled, [])

    def test_cancel_problem_is_reported(self):
        self.fill()
        self.broker.cancel_errors.append(autotp.BrokerError("order not found", 417))
        reply = self.console.handle("cancel")
        self.assertIn("COULD NOT cancel the sell for 25 x SPY 26 Nov 729 PUT", reply)
        self.assertTrue(any("COULD NOT cancel" in m for m in self.notifier.sent))

    def test_close_cancels_then_sells_at_the_best_bid(self):
        self.fill()
        self.broker.holdings = [position(qty="25", last="3.40")]
        self.broker.fill_sells = True
        self.broker.calls.clear()
        reply = self.console.handle("close")
        self.assertEqual(self.broker.calls[:4], ["positions", "cancel", "positions", "place"])
        close = self.broker.placed[-1]
        self.assertEqual((close.qty, close.price), (D(25), D("2.72")))   # 20% under 3.40: fills at the best bid
        self.assertTrue(close.coid.startswith("ATPX"))
        self.assertIn("CLOSED 25 x SPY 26 Nov 729 PUT: cancelled 1 sell(s), then sold @ 2.72.", reply)
        self.assertEqual(self.engine.open_sells, {})        # the take-profit cancelled, the close filled

    def test_close_sells_what_is_left_after_the_cancel(self):
        self.fill()
        self.broker.holdings = [position(qty="25")]
        cancel = self.broker.cancel_order

        def take_profit_filled_in_part(account_id, coid, **kw):
            cancel(account_id, coid, **kw)
            self.broker.holdings = [position(qty="15")]   # 10 sold at the take-profit just before the cancel

        self.broker.cancel_order = take_profit_filled_in_part
        self.console.handle("close 729p")
        self.assertEqual(self.broker.placed[-1].qty, D(15))

    def test_close_tries_again_while_webull_frees_the_contracts(self):
        self.broker.holdings = [position(qty="25")]
        self.broker.errors.append(autotp.BrokerError("insufficient position", 417))
        reply = self.console.handle("close")
        self.assertEqual(len(self.broker.placed), 1)
        self.assertIn("CLOSING 25 x SPY 26 Nov 729 PUT: the sell is in at the best bid, down to 2.72", reply)

    def test_close_gives_up_loudly(self):
        self.broker.holdings = [position(qty="25")]
        self.broker.errors += [autotp.BrokerError("insufficient position", 417) for _ in range(4)]
        reply = self.console.handle("close")
        self.assertEqual(self.broker.placed, [])
        self.assertIn("COULD NOT close SPY 26 Nov 729 PUT: insufficient position. Close it in Webull", reply)

    def test_unclear_error_does_not_close_twice(self):
        self.broker.holdings = [position(qty="25")]
        self.broker.ghost_success = True
        self.broker.errors.append(autotp.BrokerError("read timed out", None))
        reply = self.console.handle("close")
        self.assertEqual(self.broker.placed, [])          # the first try got through, so no second sell
        self.assertIn("CLOSING 25 x SPY", reply)
        self.assertEqual(len(self.engine.open_sells), 1)

    def test_two_positions_need_a_choice(self):
        self.broker.holdings = [position(strike="729", right="PUT"), position(strike="731", right="CALL", qty="4")]
        reply = self.console.handle("close")
        self.assertIn("close 729p", reply)
        self.assertIn("close 731c", reply)
        self.assertEqual((self.broker.placed, self.broker.cancelled), ([], []))
        self.console.handle("close all")
        self.assertEqual(sorted(p.qty for p in self.broker.placed), [D(4), D(25)])

    def test_close_in_dry_run(self):
        self.fill()
        self.set("take_profit", "mode", "dry-run")
        self.broker.holdings = [position(qty="25", last="3.40")]
        reply = self.console.handle("close")
        self.assertIn("DRY RUN: would cancel 1 sell(s) and sell 25 x SPY 26 Nov 729 PUT at the best bid (limit 2.72)",
                      reply)
        self.assertEqual((len(self.broker.placed), self.broker.cancelled), (1, []))

    def test_nothing_to_close(self):
        self.assertEqual(self.console.handle("close"), "No option position to close.")
        self.broker.holdings = [position()]
        self.assertIn("for that contract", self.console.handle("close 731c"))
        self.assertIn("Which contract?", self.console.handle("close the put"))

    def test_a_close_that_hasnt_filled_can_be_cancelled(self):
        self.broker.holdings = [position(qty="25")]
        self.console.handle("close")
        coid = self.broker.placed[-1].coid
        self.assertIn("Cancelled 1 sell(s)", self.console.handle("cancel"))
        self.assertEqual(self.broker.cancelled, [coid])

    def test_webull_not_answering(self):
        self.broker.positions = lambda account_id, **kw: (_ for _ in ()).throw(autotp.BrokerError("timed out"))
        self.assertIn("COULD NOT close: Webull didn't answer", self.console.handle("close"))


class TestKeys(Base):
    """Keys that run a command from any window, for a macro pad (version 1.3)."""

    def test_parse_key(self):
        self.assertEqual(autotp.parse_hotkey("F13"), (0, 0x7C))
        self.assertEqual(autotp.parse_hotkey("ctrl+alt+shift+c"), (0x7, 0x43))
        self.assertEqual(autotp.parse_hotkey("Ctrl + Alt + Numpad 1"), (0x3, 0x61))
        self.assertEqual(autotp.parse_hotkey("Pause"), (0, 0x13))
        for bad, words in {"C": "away from your typing", "Shift+C": "away from your typing", "F25": "isn't a key",
                           "Hyper+F13": "isn't Ctrl, Alt", "": "isn't a key"}.items():
            with self.assertRaises(ValueError, msg=bad) as caught:
                autotp.parse_hotkey(bad)
            self.assertIn(words, str(caught.exception), bad)

    def test_keys_in_config(self):
        self.assertEqual(self.store.settings.hotkeys, (("close", "F13"), ("cancel", "F14")))
        self.cfg.write_text(self.cfg.read_text(encoding="utf-8").replace("[hotkeys]", "[nothing]"), encoding="utf-8")
        self.store.reload(force=True)
        self.assertEqual(self.store.settings.hotkeys, (("close", "F13"), ("cancel", "F14")))  # no section: the usual two
        self.assertEqual(autotp.parse_hotkeys([("close", ""), ("cancel", "")]), ())          # blank: no keys
        self.assertEqual(autotp.parse_hotkeys([("close all", "F15, Ctrl+Alt+Shift+X"), ("tp 20", "F16")]),
                         (("close all", "F15"), ("close all", "Ctrl+Alt+Shift+X"), ("tp 20", "F16")))
        for items, words in (([("live", "F16")], "type it in the window"), ([("sell", "F13")], "isn't a command"),
                             ([("close", "F13"), ("cancel", "f13")], "both close and cancel")):
            with self.assertRaises(ValueError) as caught:
                autotp.parse_hotkeys(items)
            self.assertIn(words, str(caught.exception))

    def keys(self, run=None):
        console = autotp.Console(self.engine, self.store, threading.Event())
        return autotp.Hotkeys(run or console.handle, self.store.settings.hotkeys, LOG, sounds=False)

    def test_press_closes_the_position(self):
        self.engine.CLOSE_FILL_WAIT = 0
        self.engine.baseline()
        self.broker.holdings = [position(qty="25", last="3.40")]
        import contextlib
        import io
        out = io.StringIO()
        keys = self.keys()
        keys.busy.acquire()                     # as a press does, before it runs the command
        with contextlib.redirect_stdout(out):
            keys._run("close", "F13")
        self.assertFalse(keys.busy.locked())
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D(25), D("2.72"))])
        self.assertIn("CLOSING 25 x SPY 26 Nov 729 PUT", out.getvalue())

    def test_a_second_press_while_busy_is_ignored(self):
        ran, release = [], threading.Event()

        def slow(command):
            ran.append(command)
            release.wait(5)
            return ""

        keys = self.keys(slow)
        keys.press("close", "F13")
        keys.press("close", "F13")                  # a double press...
        release.set()
        for _ in range(100):
            if not keys.busy.locked():
                break
            time.sleep(0.01)
        self.assertEqual(ran, ["close"])            # ...closes once
        keys.press("cancel", "F14")
        for _ in range(100):
            if len(ran) == 2 and not keys.busy.locked():
                break
            time.sleep(0.01)
        self.assertEqual(ran, ["close", "cancel"])

    @unittest.skipUnless(sys.platform == "win32", "Windows only")
    def test_windows_key_message_runs_the_command(self):
        ran = threading.Event()
        keys = autotp.Hotkeys(lambda command: ran.set() or "", [("close", "F13")], LOG, sounds=False,
                              register=lambda n, mods, code: True)
        self.assertTrue(keys.start())
        keys._user32.PostThreadMessageW(keys.thread_id, autotp.WM_HOTKEY, 1, 0)   # what a press of F13 sends
        self.assertTrue(ran.wait(5))
        keys.stop()


class TestWholeProgram(unittest.TestCase):
    """Runs main() end to end against a fake Webull: start, fill, type commands, quit."""

    def test_makes_config_from_example(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "config.example.ini").write_text(Base.CONFIG, encoding="utf-8")
            old = autotp.BASE_DIR
            autotp.BASE_DIR = tmp
            try:
                code = autotp.main(["--config", str(tmp / "config.ini")])
            finally:
                autotp.BASE_DIR = old
            self.assertEqual(code, 2)
            self.assertEqual((tmp / "config.ini").read_text(encoding="utf-8"), Base.CONFIG)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_main_loop(self):
        import builtins
        import time as _time
        tmp = Path(tempfile.mkdtemp())
        try:
            cfg = tmp / "config.ini"
            cfg.write_text(Base.CONFIG.replace("app_key =", "app_key = k").replace("app_secret =", "app_secret = s")
                           .replace("poll_seconds = 1", "poll_seconds = 0.5"), encoding="utf-8")
            fake = FakeBroker()
            fake.history.append(option_order("OLD", filled="5", avg="1.00", status="FILLED"))
            polls = {"n": 0}
            real_open = fake.open_orders

            def open_orders(account_id, **kw):
                polls["n"] += 1
                if polls["n"] == 3:  # a new fill shows up after startup
                    fake.history.append(option_order("NEW", filled="40", avg="3.50", status="FILLED"))
                return real_open(account_id, **kw)

            fake.open_orders = open_orders
            fake.accounts = lambda: [{"account_id": "A1", "account_number": "CMY1", "account_type": "CASH"}]
            fake.run_events = lambda *a, **k: None
            replies = iter(["status", "tp 20", None, "quit"])

            def fake_input(prompt=""):
                value = next(replies)
                if value is None:
                    _time.sleep(2.0)
                    return "status"
                return value

            old = (autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours)
            autotp.WebullBroker = lambda settings, base_dir: fake
            autotp.BASE_DIR = tmp
            builtins.input = fake_input
            autotp.us_market_hours = lambda now=None: True
            try:
                code = autotp.main(["--config", str(cfg), "--live"])
            finally:
                autotp.WebullBroker, autotp.BASE_DIR, builtins.input, autotp.us_market_hours = old
            self.assertEqual(code, 0)
            self.assertEqual([(p.qty, p.price) for p in fake.placed], [(D("40"), D("3.70"))])  # tp 20 applied
            self.assertIn("mode = live", cfg.read_text())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class TestSdkRequests(unittest.TestCase):
    """Builds the real Webull SDK requests (no network) to check what would be sent."""

    def setUp(self):
        try:
            from webull.trade.trade.v3.order_operation_v3 import OrderOperationV3
            from webull.trade.trade.v2.account_info_v2 import AccountV2
        except ImportError:
            self.skipTest("webull SDK not installed")
        self.sent = []
        sent = self.sent

        class Stub:
            def get_response(self, request):
                sent.append(request)
                return SimpleNamespace(status_code=200, json=lambda: {"client_order_id": "x", "order_id": "y"})

        stub = Stub()
        tc = SimpleNamespace(order_v3=OrderOperationV3(stub), account_v2=AccountV2(stub))
        self.broker = autotp.WebullBroker(autotp.Settings(), ROOT, trade_client=tc)

    def test_place_sell_limit_request(self):
        order = autotp.parse_order(option_order("B1", filled="40", avg="3.50"))
        self.broker.place_sell_limit("ACCT", order, D("40"), D("3.60"), "ATPABC", close_intent=False)
        req = self.sent[-1]
        self.assertEqual(req.get_action_name(), "/trading/orders/place")
        body = req.get_body_params()
        self.assertEqual(body["account_id"], "ACCT")
        new = body["new_orders"][0]
        self.assertEqual((new["side"], new["order_type"], new["limit_price"], new["quantity"]),
                         ("SELL", "LIMIT", "3.60", "40"))
        self.assertEqual((new["instrument_type"], new["option_strategy"], new["time_in_force"]),
                         ("OPTION", "SINGLE", "DAY"))
        self.assertEqual(new["position_intent"], "SELL_TO_CLOSE")  # Webull requires it, cash accounts too
        leg = new["legs"][0]
        self.assertEqual((leg["symbol"], leg["strike_price"], leg["option_expire_date"], leg["option_type"]),
                         ("SPY", "728.00", "2026-11-26", "PUT"))
        self.assertEqual(req.get_headers().get("category"), "US_OPTION")

    def test_cancel_and_positions_requests(self):
        self.broker.cancel_order("ACCT", "ATPX2612011530001A2B3C4D0")
        req = self.sent[-1]
        self.assertEqual(req.get_action_name(), "/trading/orders/cancel")
        self.assertEqual(req.get_body_params(), {"account_id": "ACCT", "client_order_id": "ATPX2612011530001A2B3C4D0"})
        self.assertEqual(self.broker.positions("ACCT"), [])
        req = self.sent[-1]
        self.assertEqual(req.get_action_name(), "/trading/assets/positions/list")
        self.assertEqual(req.get_query_params(), {"account_id": "ACCT"})

    def test_margin_adds_sell_to_close(self):
        order = autotp.parse_order(option_order("B1", filled="1", avg="1.00"))
        self.broker.place_sell_limit("ACCT", order, D("1"), D("1.10"), "ATPABC", close_intent=True)
        self.assertEqual(self.sent[-1].get_body_params()["new_orders"][0]["position_intent"], "SELL_TO_CLOSE")


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class TestRateLimits(Base):
    """Webull allows 2 order-list or order look-up calls in any 2 seconds; fill alerts go first."""

    def limit(self):
        clock = FakeClock()
        return autotp.RateLimit(2, 2.0, clock=clock, sleep=clock.sleep), clock

    def test_two_calls_then_waits_for_the_window(self):
        limit, clock = self.limit()
        self.assertTrue(limit.take(wait=0))
        clock.now += 1.0
        self.assertTrue(limit.take(wait=0))
        self.assertFalse(limit.take(wait=0))      # a third inside the window would get "too many requests"
        clock.now += 1.3                         # the first call is now 2.3s old
        self.assertTrue(limit.take(wait=0))

    def test_waiting_call_sleeps_until_there_is_room(self):
        limit, clock = self.limit()
        start = clock.now
        for _ in range(3):
            self.assertTrue(limit.take(wait=5.0))
        self.assertAlmostEqual(clock.now - start, 2.25)

    def test_background_check_leaves_a_call_free_for_fill_alerts(self):
        limit, clock = self.limit()
        self.assertTrue(limit.take(wait=0, reserve=1))
        self.assertFalse(limit.take(wait=0, reserve=1))  # the backup check holds back...
        self.assertTrue(limit.take(wait=0))              # ...so a fill alert still gets straight in

    def test_too_many_requests_widens_the_gap(self):
        limit, clock = self.limit()
        limit.slow_down()
        limit.take(wait=0)
        limit.take(wait=0)
        clock.now += 2.3
        self.assertFalse(limit.take(wait=0))
        clock.now += 0.3
        self.assertTrue(limit.take(wait=0))

    def test_too_many_requests_is_busy_not_rejected(self):
        err = autotp.BrokerError("Too many requests", 429, "TOO_MANY_REQUESTS")
        self.assertTrue(err.busy)
        self.assertFalse(err.rejected)
        self.assertTrue(autotp.BrokerError("bad price", 400, "INVALID_PRICE").rejected)

    def test_busy_retries_the_same_price(self):
        self.engine.baseline()
        self.broker.errors.append(autotp.BrokerError("Too many requests", 429, "TOO_MANY_REQUESTS"))
        self.broker.history.append(option_order("B1", filled="40", avg="3.52", status="FILLED"))
        self.engine.poll_once()
        self.assertEqual([p.price for p in self.broker.placed], [D("3.62")])  # not moved to the 3.70 step
        self.assertEqual(self.broker.calls.count("detail"), 0)               # nothing to double-check

    def test_backup_check_takes_turns(self):
        self.engine.baseline()
        self.broker.calls.clear()
        for _ in range(4):
            self.engine.poll_due()
        self.assertEqual(self.broker.calls, ["open", "history", "open", "history"])

    def test_closed_order_is_looked_up_if_recent_orders_miss_it(self):
        self.engine.baseline()
        self.engine.CLOSED_GRACE = 0.0
        order = option_order("B1", filled="15", avg="3.50", status="PARTIAL_FILLED")
        self.broker.open.append(order)
        self.engine.poll_due()                      # open orders: 15 filled so far
        done = dict(order, filled_quantity="40", filled_price="3.50", status="FILLED")
        self.broker.open.clear()
        self.broker.details[order["client_order_id"]] = done
        self.engine.poll_due()                      # recent orders miss it, so it's looked up
        self.engine.poll_due()                      # open orders: gone
        self.engine.poll_due()
        self.assertEqual([p.qty for p in self.broker.placed], [D("15"), D("25")])

    def test_fill_alert_survives_a_busy_moment(self):
        self.engine.baseline()
        order = option_order("B1", filled="40", avg="3.50", status="FILLED")
        self.broker.details[order["client_order_id"]] = order
        self.broker.detail_errors.append(autotp.BrokerError("Too many requests", 429, "TOO_MANY_REQUESTS"))
        self.engine.on_event({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": "FINAL_FILLED"})
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D("40"), D("3.60"))])

    def test_two_fill_alerts_at_once_are_handled_side_by_side(self):
        from concurrent.futures import ThreadPoolExecutor
        self.engine.baseline()
        self.engine.executor = ThreadPoolExecutor(max_workers=2)
        for n in ("B1", "B2"):
            order = option_order(n, filled="40", avg="3.50", status="FILLED")
            self.broker.details[order["client_order_id"]] = order
            self.engine.on_event({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": "FILLED"})
        self.engine.executor.shutdown(wait=True)
        self.assertEqual(len(self.broker.placed), 2)

    def test_fill_alert_waits_for_the_order_record_to_catch_up(self):
        self.engine.baseline()
        order = option_order("B1", filled="40", avg="3.50", status="FILLED")
        answers = [option_order("B1", filled="0", status="SUBMITTED"), order]
        self.broker.order_detail = lambda account_id, coid, **kw: dict(answers.pop(0))
        self.engine.on_event({"client_order_id": order["client_order_id"], "side": "BUY", "scene_type": "FINAL_FILLED"})
        self.assertEqual([(p.qty, p.price) for p in self.broker.placed], [(D("40"), D("3.60"))])


class TestSdkRateLimits(unittest.TestCase):
    """The real broker wrapper holds calls back itself instead of letting Webull refuse them."""

    def setUp(self):
        self.calls = []
        calls = self.calls

        class OrderV3:
            def list_order_open(self, account_id, pagination_key=None):
                calls.append("open")
                return SimpleNamespace(json=lambda: {"data": []})

            def get_order_detail(self, account_id, client_order_id):
                calls.append("detail")
                return SimpleNamespace(json=lambda: {"client_order_id": client_order_id})

        self.broker = autotp.WebullBroker(autotp.Settings(), ROOT, trade_client=SimpleNamespace(order_v3=OrderV3()))

    def test_third_quick_call_is_held_back(self):
        self.broker.open_orders("ACCT", wait=0)
        self.broker.open_orders("ACCT", wait=0)
        with self.assertRaises(autotp.RateLimited):
            self.broker.open_orders("ACCT", wait=0)
        self.assertEqual(self.calls, ["open", "open"])

    def test_background_look_up_leaves_room_for_a_fill_alert(self):
        self.broker.order_detail("ACCT", "A", wait=0, reserve=1)
        with self.assertRaises(autotp.RateLimited):
            self.broker.order_detail("ACCT", "B", wait=0, reserve=1)
        self.broker.order_detail("ACCT", "C", wait=0)
        self.assertEqual(self.calls, ["detail", "detail"])


if __name__ == "__main__":
    unittest.main()
