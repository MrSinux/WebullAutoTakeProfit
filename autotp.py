#!/usr/bin/env python3
"""
Webull auto take-profit.

Watches your Webull Malaysia account. Each time an option BUY fills, it places a
SELL limit for the contracts that just filled, at your fill price plus your
take-profit. The take-profit is set in dollars per contract (10 means $0.10
above your fill: buy at 3.50, sell at 3.60) or in percent of the fill (5%), and
the contracts can be split across several take-profits (50% +10, 50% +20).

    python autotp.py            run with the settings in config.ini
    python autotp.py --check    connect, show your account, then exit
    python autotp.py --tp 20    set $20 a contract (saved to config.ini), then run

While it runs, type:  tp 20 | cancel | close | status | pause | resume | live | dry | help | quit
"""

from __future__ import annotations

import argparse
import configparser
import hashlib
import json
import logging
import logging.handlers
import queue
import re
import shutil
import sys
import threading
import time
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

VERSION = "1.3.1"
BASE_DIR = Path(__file__).resolve().parent
D = Decimal
CENT = D("0.01")
MAX_LEVELS = 5
FILE_ONLY = {"file_only": True}   # log extra: the log file only (the reply already shows in the window)

HELP = """Commands:
  tp 20      take-profit of $20 a contract ($0.20 above your fill). Any amount works.
  tp 5%      take-profit of 5% above your fill price.
  tp 50% +10, 30% +20, 20% +40
             several take-profits: each share of the contracts gets its own target ($ or %).
             The shares add up to 100%; spare contracts go to the first targets.
  cancel     cancel every open sell it placed (cancel 729p: just that contract)
  close      cancel those sells and sell the position now, at the best bid
             (close 729p: just that contract; close all: every option you hold)
  status     what it's doing, what it has placed since it started, and its keys
  pause      stop placing take-profits (fills are skipped, not queued)
  resume     start placing them again
  live       place real sell orders
  dry        dry run: only show what it would place
  quit       stop the program (sells already placed stay open in Webull)"""


# --------------------------------------------------------------------------
# Settings (config.ini)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    app_key: str = ""
    app_secret: str = ""
    account_id: str = ""
    environment: str = "production"
    tp_dollars: Decimal = D("10")
    mode: str = "dry-run"
    symbols: frozenset = frozenset()
    rounding: str = "up"
    poll_seconds: float = 1.0
    use_events: bool = True
    penny_all_prices: frozenset = frozenset({"SPY", "QQQ", "IWM"})
    coarse_ticks: frozenset = frozenset({"SPX", "SPXW", "NDX", "NDXP", "RUT", "RUTW", "VIX", "VIXW"})
    discord_webhook: str = ""
    allow_margin: bool = False
    tp_levels: tuple = ()             # several take-profits or a percent one; empty = tp_dollars alone
    close_floor: Decimal = D("20")    # close sells' limit: this percent below the last price
    hotkeys: tuple = (("close", "F13"), ("cancel", "F14"))   # (command, key): keys that work from any window
    key_sounds: bool = True

    @property
    def live(self) -> bool:
        return self.mode == "live"


@dataclass(frozen=True)
class TpLevel:
    """One take-profit: a share of the contracts and its target."""
    share: Decimal          # percent of the contracts (all levels add up to 100)
    amount: Decimal         # dollars a contract, or a percent of the fill price
    percent: bool = False

    def offset(self, fill: Decimal) -> Decimal:
        """How far above the fill this target is, per share."""
        return fill * self.amount / 100 if self.percent else self.amount / 100

    def spec(self) -> str:
        return f"+{fmt_dollars(self.amount)}%" if self.percent else f"+{fmt_dollars(self.amount)}"

    def words(self) -> str:
        return f"+{fmt_dollars(self.amount)}%" if self.percent else f"+${fmt_dollars(self.amount)}"


def parse_tp(text) -> Decimal:
    """Take-profit in dollars per contract, e.g. '20', '$20', '12.5'."""
    cleaned = str(text).strip().lstrip("+").lstrip("$").replace(",", "")
    try:
        value = D(cleaned)
    except InvalidOperation:
        raise ValueError(f"'{text}' isn't a dollar amount. Type it like: tp 20")
    if not value.is_finite() or value < 1 or value > 1000:
        raise ValueError("Take-profit must be between $1 and $1,000 a contract.")
    return value


def parse_target(text) -> Tuple[Decimal, bool]:
    """One target: '+10', '10', '$10' (dollars a contract) or '+5%', '5%' (percent of the fill)."""
    t = str(text).strip()
    if not t.endswith("%"):
        return parse_tp(t), False
    try:
        value = D(t[:-1].strip().lstrip("+"))
    except InvalidOperation:
        raise ValueError(f"'{text}' isn't a percent. Type it like: tp 5%")
    if not value.is_finite() or value <= 0 or value > 1000:
        raise ValueError("A percent take-profit must be above 0% and at most 1000%.")
    return value, True


TARGET_RE = re.compile(r"^\+?\$?\d+(?:\.\d+)?%?$")                          # +10, $10, 10, +5%, 5%
LEVEL_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*%\s*(?:@|at)?\s*(\S.*)$", re.IGNORECASE)   # 50% +10, 50% at +5%


def parse_levels(text: str) -> Tuple[TpLevel, ...]:
    """'10', '5%', or several like '50% +10, 30% +20, 20% +40' (shares must add up to 100%)."""
    raw = (text or "").strip()
    if not raw:
        return ()
    parts = [p.strip() for p in re.split(r"[,;]", raw) if p.strip()]
    if len(parts) > MAX_LEVELS:
        raise ValueError(f"At most {MAX_LEVELS} take-profits.")
    if len(parts) == 1 and TARGET_RE.match(parts[0].replace(" ", "")):
        amount, percent = parse_target(parts[0].replace(" ", ""))
        return (TpLevel(D(100), amount, percent),)
    if len(parts) == 1 and "%" not in parts[0]:
        raise ValueError(f"'{parts[0]}' isn't a dollar amount or a percent. "
                         f"Type it like: tp 20, tp 5%, or tp 50% +10, 50% +20")
    levels = []
    for part in parts:
        m = LEVEL_RE.match(part)
        target = m.group(2).replace(" ", "") if m else ""
        if not m or not TARGET_RE.match(target):
            raise ValueError(f"'{part}' should be a share then its target, like: 50% +10 "
                             f"(with commas between take-profits).")
        share = D(m.group(1))
        if share <= 0 or share > 100:
            raise ValueError(f"'{m.group(1)}%' isn't a share between 0% and 100%.")
        amount, percent = parse_target(target)
        levels.append(TpLevel(share, amount, percent))
    total = sum(level.share for level in levels)
    if total != 100:
        raise ValueError(f"The shares add up to {fmt_dollars(total)}%. They need to make 100%, so every contract "
                         f"gets a take-profit.")
    return tuple(levels)


def levels_spec(levels: Tuple[TpLevel, ...]) -> str:
    """How levels are written in config.ini."""
    if len(levels) == 1:
        return levels[0].spec().lstrip("+")
    return ", ".join(f"{fmt_dollars(lv.share)}% {lv.spec()}" for lv in levels)


def effective_levels(s: Settings) -> Tuple[TpLevel, ...]:
    return s.tp_levels or (TpLevel(D(100), s.tp_dollars),)


def describe_tp(s: Settings) -> str:
    levels = effective_levels(s)
    if len(levels) == 1:
        lv = levels[0]
        if lv.percent:
            return f"{fmt_dollars(lv.amount)}% above your fill"
        return f"${fmt_dollars(lv.amount)} a contract (${lv.amount / 100:.2f} above your fill)"
    parts = [f"{fmt_dollars(lv.share)}% at {lv.words()}" for lv in levels]
    return ", ".join(parts) + " (spare contracts go to the first)"


def split_qty(qty: Decimal, levels: Tuple[TpLevel, ...]) -> List[Decimal]:
    """Contracts for each level. Each gets its share rounded down; the spare ones go to the first
    levels, so more is sold at the nearest targets."""
    n = int(qty)
    counts = [int(n * lv.share // 100) for lv in levels]
    spare = n - sum(counts)
    for i in range(spare):
        counts[i % len(counts)] += 1
    return [D(c) for c in counts]


def split_more(done: List[Decimal], batch: Decimal, levels: Tuple[TpLevel, ...]) -> List[Decimal]:
    """Contracts for each level from a further fill of the same buy, so that over all its fills the
    buy is split the way split_qty would split the whole of it. `done` is what each level has so far."""
    want = split_qty(sum(done, D(0)) + batch, levels)
    counts, left = [], batch
    for w, d in zip(want, done):
        take = min(max(w - d, D(0)), left)
        counts.append(take)
        left -= take
    if left > 0:  # only if the levels already went past their share
        counts[0] += left
    return counts


def fmt_dollars(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text


def normalize_mode(text: str) -> str:
    t = (text or "").strip().lower().replace("_", "-").replace(" ", "-")
    if t in ("live", "on", "real"):
        return "live"
    if t in ("dry-run", "dry", "dryrun", "test", "off", "paper", ""):
        return "dry-run"
    raise ValueError(f"mode must be 'live' or 'dry-run', not '{text}'")


def _symbols(text: str) -> frozenset:
    return frozenset(s.strip().upper() for s in re.split(r"[,\s]+", text or "") if s.strip())


def _bool(text: str, default: bool) -> bool:
    t = (text or "").strip().lower()
    if not t:
        return default
    return t in ("1", "true", "yes", "on", "y")


# Keys that work from any window (Windows' RegisterHotKey): modifiers and key codes.
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
KEY_MODS = {"CTRL": MOD_CONTROL, "CONTROL": MOD_CONTROL, "ALT": MOD_ALT, "SHIFT": MOD_SHIFT, "WIN": MOD_WIN}
KEY_CODES = {f"F{n}": 0x6F + n for n in range(1, 25)}
KEY_CODES.update({chr(c): c for c in range(ord("A"), ord("Z") + 1)})
KEY_CODES.update({str(n): 0x30 + n for n in range(10)})
KEY_CODES.update({f"NUM{n}": 0x60 + n for n in range(10)})
KEY_CODES.update({"PAUSE": 0x13, "SCROLLLOCK": 0x91, "INSERT": 0x2D, "DELETE": 0x2E, "HOME": 0x24, "END": 0x23,
                  "PAGEUP": 0x21, "PAGEDOWN": 0x22, "SPACE": 0x20, "LEFT": 0x25, "UP": 0x26, "RIGHT": 0x27,
                  "DOWN": 0x28})
KEYS_ON_THEIR_OWN = {f"F{n}" for n in range(1, 25)} | {"PAUSE", "SCROLLLOCK"}   # fine without Ctrl or Alt
KEY_COMMANDS = {"close", "cancel", "tp", "takeprofit", "take-profit", "status", "pause", "resume", "dry", "dry-run",
                "dryrun", "help", "quit", "exit", "stop"}


def parse_hotkey(text: str) -> Tuple[int, int]:
    """'F13' or 'Ctrl+Alt+Shift+C' -> (modifiers, Windows key code)."""
    parts = [p.strip().upper().replace(" ", "") for p in str(text).split("+")]
    key = parts[-1].replace("NUMPAD", "NUM")
    mods = 0
    for p in parts[:-1]:
        if p not in KEY_MODS:
            raise ValueError(f"'{p.title()}' in '{text}' isn't Ctrl, Alt, Shift or Win.")
        mods |= KEY_MODS[p]
    if key not in KEY_CODES:
        raise ValueError(f"'{text}' isn't a key it knows. Use F13 to F24, or a combo like Ctrl+Alt+Shift+C.")
    if not mods & (MOD_CONTROL | MOD_ALT | MOD_WIN) and key not in KEYS_ON_THEIR_OWN:
        raise ValueError(f"'{text}' would take that key away from your typing in every program. "
                         f"Use F13 to F24, or add Ctrl or Alt, like Ctrl+Alt+Shift+C.")
    return mods, KEY_CODES[key]


def parse_hotkeys(items) -> tuple:
    """The [hotkeys] section: 'command = key' lines, two keys for one command separated by a comma."""
    out, used = [], {}
    for command, value in items:
        command = " ".join(command.split()).lower()
        first = command.split(" ")[0]
        if first == "live":
            raise ValueError("live can't be on a key: type it in the window, so going live is always deliberate.")
        if first not in KEY_COMMANDS and not re.match(r"[+$]*\d", first):
            raise ValueError(f"'{command}' in [hotkeys] isn't a command (close, cancel, tp 20, pause...).")
        for key in (k.strip() for k in (value or "").split(",")):
            if not key:
                continue
            combo = parse_hotkey(key)
            if combo in used:
                raise ValueError(f"{key} is set for both {used[combo]} and {command}.")
            used[combo] = command
            out.append((command, key))
    return tuple(out)


class SettingsStore:
    """Reads config.ini, notices edits while running, and writes single values back."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._mtime: Optional[float] = None
        self._lock = threading.RLock()
        self.settings = Settings()
        self.reload(force=True)

    def reload(self, force: bool = False) -> bool:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            if not force:
                return False  # an editor may be replacing the file: keep the settings, look again next time
            raise SystemExit(f"Can't find {self.path}. Put config.ini next to autotp.py.")
        if not force and mtime == self._mtime:
            return False
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"), interpolation=None)
        cp.read(self.path, encoding="utf-8")
        if not force and not cp.has_section("take_profit"):
            return False  # half-saved: keep the current settings until the editor finishes

        def g(section: str, key: str, default: str = "") -> str:
            return cp.get(section, key, fallback=default).strip()

        environment = (g("webull", "environment", "production") or "production").lower()
        if environment not in ("production", "test"):
            raise ValueError("environment must be 'production' or 'test'")
        rounding = (g("take_profit", "rounding", "up") or "up").lower()
        if rounding not in ("up", "nearest"):
            raise ValueError("rounding must be 'up' or 'nearest'")
        poll_text = g("advanced", "poll_seconds", "1") or "1"
        try:
            poll = max(0.5, float(poll_text))
        except ValueError:
            raise ValueError(f"poll_seconds must be a number, not '{poll_text}'")
        floor_text = g("advanced", "close_floor_percent", "20") or "20"
        try:
            close_floor = D(floor_text)
        except InvalidOperation:
            raise ValueError(f"close_floor_percent must be a number, not '{floor_text}'")
        if not close_floor.is_finite() or not 1 <= close_floor <= 90:
            raise ValueError("close_floor_percent must be between 1 and 90")
        defaults = Settings()
        hotkeys = parse_hotkeys(cp.items("hotkeys")) if cp.has_section("hotkeys") else defaults.hotkeys
        new = Settings(
            app_key=g("webull", "app_key"),
            app_secret=g("webull", "app_secret"),
            account_id=g("webull", "account_id"),
            environment=environment,
            tp_dollars=parse_tp(g("take_profit", "dollars_per_contract", "10") or "10"),
            mode=normalize_mode(g("take_profit", "mode", "dry-run")),
            symbols=_symbols(g("take_profit", "symbols")),
            rounding=rounding,
            poll_seconds=poll,
            use_events=_bool(g("advanced", "use_events"), True),
            penny_all_prices=_symbols(g("advanced", "penny_all_prices", ",".join(sorted(defaults.penny_all_prices)))),
            coarse_ticks=_symbols(g("advanced", "coarse_ticks", ",".join(sorted(defaults.coarse_ticks)))),
            discord_webhook=g("advanced", "discord_webhook"),
            allow_margin=_bool(g("advanced", "allow_margin"), False),
            tp_levels=parse_levels(g("take_profit", "levels")),
            close_floor=close_floor,
            hotkeys=hotkeys,
            key_sounds=_bool(g("advanced", "key_sounds"), True),
        )
        with self._lock:
            self.settings = new
            self._mtime = mtime
        return True

    def maybe_reload(self) -> bool:
        return self.reload(force=False)

    def save_value(self, section: str, key: str, value: str) -> None:
        """Change one `key = value` line in place, keeping every comment."""
        self.save_values(section, {key: value})

    def save_values(self, section: str, values: Dict[str, str]) -> None:
        """Change several lines of one section in a single write, so nothing sees half the change."""
        with self._lock:
            text = self.path.read_text(encoding="utf-8")
            for key, value in values.items():
                text = self._set_line(text, section, key, value)
            self.path.write_text(text, encoding="utf-8")
            self.reload(force=True)

    @staticmethod
    def _set_line(text: str, section: str, key: str, value: str) -> str:
        lines = text.splitlines(keepends=True)
        current = None
        section_end = None
        # key, old value, then any spaces and inline comment (kept), then the line ending (kept)
        pattern = re.compile(r"^(\s*" + re.escape(key) + r"\s*=)[ \t]*?([^;#\r\n]*?)([ \t]*(?:[;#].*)?)(\r?\n)?$")
        for i, line in enumerate(lines):
            header = re.match(r"^\s*\[([^\]]+)\]", line)
            if header:
                if current == section and section_end is None:
                    section_end = i
                current = header.group(1).strip().lower()
                continue
            if current == section:
                m = pattern.match(line)
                if m:
                    lines[i] = f"{m.group(1)}{' ' + value if value else ''}{m.group(3) or ''}{m.group(4) or ''}"
                    break
        else:
            newline = "\r\n" if "\r\n" in text else "\n"
            entry = f"{key} = {value}".rstrip() + newline
            if current == section and section_end is None:
                if lines and not lines[-1].endswith(("\n", "\r")):
                    lines[-1] += newline
                lines.append(entry)
            elif section_end is not None:
                lines.insert(section_end, entry)
            else:
                if lines and not lines[-1].endswith(("\n", "\r")):
                    lines[-1] += newline
                lines.append(f"{newline}[{section}]{newline}{entry}")
        return "".join(lines)


# --------------------------------------------------------------------------
# Prices
# --------------------------------------------------------------------------

def tick_size(underlying: str, price: Decimal, s: Settings, coarse: bool = False) -> Decimal:
    """Smallest price step for an option on `underlying` at `price`."""
    u = (underlying or "").upper()
    if coarse or u in s.coarse_ticks:
        return D("0.05") if price < 3 else D("0.10")
    if u in s.penny_all_prices:
        return CENT
    return CENT if price < 3 else D("0.05")


def round_to_tick(price: Decimal, tick: Decimal, how: str) -> Decimal:
    steps = (price / tick).to_integral_value(rounding=ROUND_CEILING if how == "up" else ROUND_HALF_UP)
    return (steps * tick).quantize(CENT)


def target_price(fill: Decimal, s: Settings, underlying: str, coarse: bool = False,
                 level: Optional[TpLevel] = None) -> Decimal:
    """Fill price + take-profit, on a valid price step, never at or below the fill."""
    level = level or TpLevel(D(100), s.tp_dollars)
    raw = fill + level.offset(fill)
    tick = tick_size(underlying, raw, s, coarse)
    target = round_to_tick(raw, tick, s.rounding)
    final_tick = tick_size(underlying, target, s, coarse)
    if final_tick != tick:  # crossed the $3 line, where the step size changes
        target = round_to_tick(target, final_tick, "up")
    if target <= fill:
        target = round_to_tick(fill + final_tick, final_tick, "up")
    return target


def close_price(last: Decimal, s: Settings, underlying: str) -> Decimal:
    """Limit for a close: close_floor percent below the last price, rounded down to a valid step.
    A sell limit below the bid sells at the best bid straight away; the limit only stops it
    selling far lower if the price is collapsing."""
    raw = last * (100 - s.close_floor) / 100
    tick = tick_size(underlying, raw, s)
    steps = (raw / tick).to_integral_value(rounding=ROUND_FLOOR)
    return max(tick, (steps * tick).quantize(CENT))


def fmt_price(p: Optional[Decimal]) -> str:
    return "?" if p is None else f"{p:.2f}"


def fmt_qty(q: Decimal) -> str:
    return str(int(q)) if q == q.to_integral_value() else format(q.normalize(), "f")


# --------------------------------------------------------------------------
# Orders
# --------------------------------------------------------------------------

OCC_RE = re.compile(r"^([A-Z]{1,6})(\d{2})(\d{2})(\d{2})([CP])(\d{8})$")


def option_root(symbol: str) -> str:
    """The underlying of an option symbol: 'SPY', 'SPY261201P00729000' and 'SPY   261201P00729000' give 'SPY'."""
    s = (symbol or "").upper().replace(" ", "")
    m = OCC_RE.match(s) or re.match(r"^([A-Z]{1,6})\d{6}[CP]\d", s)
    return m.group(1) if m else s


@dataclass
class OptionOrder:
    key: str
    client_order_id: str
    order_id: str
    side: str
    status: str
    underlying: str
    strike: str
    expiry: str          # YYYY-MM-DD
    right: str           # CALL or PUT
    total_qty: Decimal
    filled_qty: Decimal
    avg_price: Optional[Decimal]
    limit_price: Optional[Decimal]
    combo: str = ""      # Webull's combo_type: NORMAL, or OTO / OTOCO for a buy with its own exits attached

    @property
    def label(self) -> str:
        try:
            exp = datetime.strptime(self.expiry, "%Y-%m-%d").strftime("%d %b")
        except (TypeError, ValueError):
            exp = self.expiry or "?"
        strike = self.strike
        if "." in strike:
            strike = strike.rstrip("0").rstrip(".")
        return f"{self.underlying} {exp} {strike} {self.right}"


def _dec(value) -> Optional[Decimal]:
    if value in (None, ""):
        return None
    try:
        out = D(str(value))
    except InvalidOperation:
        return None
    return out if out.is_finite() else None


def flatten_orders(payload) -> List[dict]:
    """Pull order dicts out of any Webull order response shape."""
    out: List[dict] = []

    def walk(node):
        if isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            if isinstance(node.get("orders"), list):
                for order in node["orders"]:
                    if isinstance(order, dict):
                        if "combo_type" in node and "combo_type" not in order:
                            order = dict(order, combo_type=node["combo_type"])
                        out.append(order)
            elif "data" in node:
                walk(node["data"])
            elif "side" in node and ("order_id" in node or "client_order_id" in node):
                out.append(node)

    walk(payload)
    return out


def parse_order(raw) -> Optional[OptionOrder]:
    """A single-leg option order, or None for anything else (stocks, spreads, junk)."""
    if not isinstance(raw, dict) or not raw:
        return None
    instrument = str(raw.get("instrument_type") or "").upper()
    if instrument in ("EQUITY", "STOCK", "ETF"):
        return None
    legs = raw.get("legs") or []
    if not isinstance(legs, list):
        legs = []
    underlying = strike = expiry = right = ""
    if legs:
        if len(legs) != 1 or not isinstance(legs[0], dict):
            return None
        leg = legs[0]
        if str(leg.get("instrument_type") or "OPTION").upper() != "OPTION":
            return None
        right = str(leg.get("option_type") or "").upper()
        strike = str(leg.get("strike_price") or "")
        expiry = str(leg.get("option_expire_date") or "")
        underlying = option_root(str(leg.get("symbol") or raw.get("symbol") or ""))
    else:
        m = OCC_RE.match(str(raw.get("symbol") or "").upper())
        if not m:
            return None
        underlying = m.group(1)
        expiry = f"20{m.group(2)}-{m.group(3)}-{m.group(4)}"
        right = "CALL" if m.group(5) == "C" else "PUT"
        strike = format((D(m.group(6)) / 1000).normalize(), "f")
    occ = OCC_RE.match(underlying)
    if occ:
        underlying = occ.group(1)
    strike_value = _dec(strike)
    if right not in ("CALL", "PUT") or strike_value is None or strike_value <= 0 or not expiry or not underlying:
        return None
    # Webull sends strikes like "728.000000"; send them back like its examples ("728.00").
    strike = f"{strike_value:.2f}" if strike_value == strike_value.quantize(CENT) else format(strike_value.normalize(), "f")
    if instrument not in ("", "OPTION"):
        return None
    filled = _dec(raw.get("filled_quantity")) or D(0)
    total = _dec(raw.get("total_quantity")) or filled
    avg = _dec(raw.get("filled_price"))
    if avg is not None and avg <= 0:
        avg = None
    client_order_id = str(raw.get("client_order_id") or "")
    order_id = str(raw.get("order_id") or "")
    key = order_id or client_order_id
    if not key:
        return None
    return OptionOrder(
        key=key,
        client_order_id=client_order_id,
        order_id=order_id,
        side=str(raw.get("side") or "").upper(),
        status=str(raw.get("status") or raw.get("order_status") or "").upper(),
        underlying=underlying,
        strike=strike,
        expiry=expiry,
        right=right,
        total_qty=total,
        filled_qty=filled,
        avg_price=avg,
        limit_price=_dec(raw.get("limit_price")),
        combo=str(raw.get("combo_type") or "").upper(),
    )


def tp_client_order_id(buy_key: str, filled_qty: Decimal, attempt: int = 0, level: int = 0) -> str:
    """Same buy + same filled amount (+ same take-profit level) always gives the same ID, so Webull
    can't get it twice. Level 0 is a single take-profit, which keeps the IDs it always had."""
    digest = hashlib.sha1(buy_key.encode("utf-8")).hexdigest()[:18].upper()
    base = f"ATP{digest}Q{int(filled_qty)}" + (f"L{level}" if level else "")
    return base if attempt == 0 else f"{base}R{attempt}"


def close_client_order_id(contract: "OptionOrder", qty: Decimal, attempt: int = 0,
                          now: Optional[datetime] = None) -> str:
    """A close sell's ID. It starts with ATP too, so `cancel` can cancel a close that hasn't filled."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%y%m%d%H%M%S")
    digest = hashlib.sha1(f"{contract.label}|{qty}".encode("utf-8")).hexdigest()[:8].upper()
    return f"ATPX{stamp}{digest}{attempt}"


def same_contract(a: "OptionOrder", b: "OptionOrder") -> bool:
    return (a.underlying == b.underlying and a.right == b.right and a.expiry == b.expiry
            and _dec(a.strike) == _dec(b.strike))


def contract_matcher(arg: str) -> Optional[Callable[["OptionOrder"], bool]]:
    """'729p', '729 put', 'spy 729.5c' or an OCC symbol (SPY261130P00729000). '' or 'all' = everything."""
    a = (arg or "").strip().upper()
    if a in ("", "ALL"):
        return None
    occ = OCC_RE.match(a.replace(" ", ""))
    if occ:
        underlying, right = occ.group(1), "CALL" if occ.group(5) == "C" else "PUT"
        expiry = f"20{occ.group(2)}-{occ.group(3)}-{occ.group(4)}"
        strike = D(occ.group(6)) / 1000
        return lambda o: (o.underlying == underlying and o.right == right and o.expiry == expiry
                          and _dec(o.strike) == strike)
    m = re.fullmatch(r"(?:([A-Z]{1,6})\s+)?\$?(\d+(?:\.\d+)?)\s*(C|P|CALL|PUT)S?", a)
    if not m:
        raise ValueError(f"Which contract? Type it like 729p or 731 call (or 'all'), not '{arg.strip()}'.")
    underlying = m.group(1)
    strike = D(m.group(2))
    right = "CALL" if m.group(3).startswith("C") else "PUT"
    return lambda o: ((not underlying or o.underlying == underlying) and o.right == right
                      and _dec(o.strike) == strike)


@dataclass
class Holding:
    """An option position (from Webull's positions list)."""
    contract: "OptionOrder"
    qty: Decimal
    last: Optional[Decimal]


def parse_position(raw) -> Optional[Holding]:
    """A long single-leg option position, or None for anything else."""
    if not isinstance(raw, dict) or str(raw.get("instrument_type") or "").upper() != "OPTION":
        return None
    legs = raw.get("legs") or []
    if not isinstance(legs, list) or len(legs) != 1 or not isinstance(legs[0], dict):
        return None
    leg = legs[0]
    right = str(leg.get("option_type") or "").upper()
    strike = _dec(leg.get("option_exercise_price") or leg.get("strike_price"))
    expiry = str(leg.get("option_expire_date") or "")
    symbol = str(leg.get("symbol") or raw.get("symbol") or "").upper().replace(" ", "")
    occ = OCC_RE.match(symbol)
    if occ and not (right and strike and expiry):  # the option's details from its symbol code
        right = right or ("CALL" if occ.group(5) == "C" else "PUT")
        strike = strike or D(occ.group(6)) / 1000
        expiry = expiry or f"20{occ.group(2)}-{occ.group(3)}-{occ.group(4)}"
    underlying = option_root(symbol)
    # The top-level quantity is the whole position; the leg's is only what no order is holding.
    qty = _dec(raw.get("quantity") if raw.get("quantity") not in (None, "") else leg.get("quantity"))
    if right not in ("CALL", "PUT") or strike is None or strike <= 0 or not expiry or not underlying \
            or qty is None or qty <= 0:
        return None
    strike_text = f"{strike:.2f}" if strike == strike.quantize(CENT) else format(strike.normalize(), "f")
    contract = OptionOrder(key=f"POS{raw.get('position_id') or ''}", client_order_id="", order_id="", side="SELL",
                           status="", underlying=underlying, strike=strike_text, expiry=expiry, right=right,
                           total_qty=qty, filled_qty=D(0), avg_price=None, limit_price=None)
    last = _dec(raw.get("last_price"))
    return Holding(contract, qty, last if last is not None and last > 0 else None)


# --------------------------------------------------------------------------
# Webull connection
# --------------------------------------------------------------------------

class BrokerError(Exception):
    def __init__(self, message: str, http_status: Optional[int] = None, code: Optional[str] = None):
        super().__init__(message)
        self.http_status = http_status
        self.code = code

    @property
    def busy(self) -> bool:
        """Webull's rate limit ("too many requests"): nothing happened, so try again in a moment."""
        return self.http_status == 429 or str(self.code or "").upper() == "TOO_MANY_REQUESTS"

    @property
    def rejected(self) -> bool:
        """Webull answered and said no (so the order definitely wasn't placed)."""
        return self.http_status is not None and 400 <= self.http_status < 500 and not self.busy


class RateLimited(BrokerError):
    """Held back on this side to stay inside Webull's rate limit. Nothing was sent."""

    def __init__(self, what: str):
        super().__init__(f"{what}: waiting for Webull's rate limit", 429, "LOCAL_LIMIT")


class RateLimit:
    """At most `calls` requests in any `per` seconds to one Webull endpoint, plus a safety margin.
    Background checks can leave `reserve` requests free, so a live fill never waits behind them."""

    def __init__(self, calls: int, per: float, margin: float = 0.25,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.calls, self.per, self.margin = calls, per, margin
        self.clock, self.sleep = clock, sleep
        self.stamps: deque = deque()
        self.lock = threading.Lock()

    def _room_in(self, now: float, reserve: int) -> float:
        """Seconds until a request may go (0 = now)."""
        window = self.per + self.margin
        while self.stamps and now - self.stamps[0] >= window:
            self.stamps.popleft()
        allowed = max(1, self.calls - reserve)
        if len(self.stamps) < allowed:
            return 0.0
        return self.stamps[len(self.stamps) - allowed] + window - now

    def take(self, wait: float = 5.0, reserve: int = 0) -> bool:
        """Claim one request, waiting up to `wait` seconds for room. False if there's none by then."""
        deadline = self.clock() + wait
        while True:
            with self.lock:
                now = self.clock()
                pause = self._room_in(now, reserve)
                if pause <= 0:
                    self.stamps.append(now)
                    return True
            if now + pause > deadline:
                return False
            self.sleep(pause)

    def slow_down(self) -> None:
        """Webull said "too many requests" anyway: leave more room from now on."""
        with self.lock:
            self.margin = min(self.margin + 0.25, 2.0)


def make_events_client(app_key: str, app_secret: str, host: str):
    """Webull's live order-update stream, minus the SDK's connection printouts."""
    from webull.trade.trade_events_client import TradeEventsClient
    cls = TradeEventsClient
    try:
        import grpc
        import webull.trade.events.events_pb2 as pb
        import webull.trade.events.events_pb2_grpc as pb_grpc
        from webull.core.auth.algorithm import sha_hmac256_new
        from webull.trade.events.signature_composer import calc_signature

        class QuietEventsClient(TradeEventsClient):
            def _build_request(self, app_key, app_secret, accounts):
                request = pb.SubscribeRequest(subscribeType=7, timestamp=int(time.time() * 1000), accounts=accounts)
                _signature, metadata = calc_signature(app_key, app_secret, request, sha_hmac256_new)
                return request, metadata

            def do_subscribe(self, accounts):
                target = f"{self._host}:{self._port}"
                with grpc.secure_channel(target, grpc.ssl_channel_credentials()) as channel:
                    self._stream_processing(pb_grpc.EventServiceStub(channel), accounts)

        cls = QuietEventsClient
    except Exception:
        pass
    return cls(app_key, app_secret, region_id="my", host=host)


class WebullBroker:
    """Thin wrapper over Webull's official SDK (webull-openapi-python-sdk)."""

    HOSTS = {
        "production": ("api.webull.com.my", "events-api.webull.com.my"),
        "test": ("my-api.uat.webullbroker.com", "my-events-api.uat.webullbroker.com"),
    }

    # Webull's published limits for the order look-ups: each allows 2 calls in any 2 seconds.
    # Cancels and the positions list have no published limit: these are kept modest.
    LIMITS = {"open": (2, 2.0), "history": (2, 2.0), "detail": (2, 2.0), "cancel": (3, 1.0), "positions": (2, 2.0)}

    def __init__(self, settings: Settings, base_dir: Path, trade_client=None):
        self.settings = settings
        self.limits = {name: RateLimit(calls, per) for name, (calls, per) in self.LIMITS.items()}
        api_host, self.events_host = self.HOSTS[settings.environment]
        if trade_client is not None:  # tests
            self.tc = trade_client
            return
        from webull.core.client import ApiClient
        from webull.trade.trade_client import TradeClient

        api = ApiClient(settings.app_key, settings.app_secret, "my", timeout=10, connect_timeout=5)
        api.add_endpoint("my", api_host)
        token_dir = base_dir / "token"
        token_dir.mkdir(parents=True, exist_ok=True)
        api.set_token_dir(str(token_dir))
        logs = base_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        api.set_stream_logger(log_level=logging.CRITICAL, stream=sys.stderr)
        api.set_file_logger(path=str(logs / "webull_sdk.log"), log_level=logging.INFO)
        self.tc = TradeClient(api)  # creates or reuses the approved connection token

    @staticmethod
    def _call(fn: Callable, *args, **kwargs):
        try:
            response = fn(*args, **kwargs)
        except Exception as err:  # SDK raises ServerException / ClientException
            message = getattr(err, "error_msg", None) or getattr(err, "message", None) or str(err)
            raise BrokerError(str(message), getattr(err, "http_status", None), getattr(err, "error_code", None)) from err
        try:
            return response.json()
        except Exception:
            return None

    def accounts(self) -> List[dict]:
        data = self._call(self.tc.account_v2.get_account_list)
        if isinstance(data, dict):
            data = data.get("data") or data.get("accounts") or []
        return [a for a in (data or []) if isinstance(a, dict)]

    def _limited(self, name: str, fn: Callable, *args, wait: float = 5.0, reserve: int = 0):
        """One call to a rate-limited endpoint. Waits up to `wait` seconds for room under the limit."""
        limit = self.limits[name]
        if not limit.take(wait, reserve):
            raise RateLimited(name)
        try:
            return self._call(fn, *args)
        except BrokerError as err:
            if err.busy:
                limit.slow_down()
            raise

    def _paged(self, name: str, call: Callable, max_pages: int, wait: float = 5.0) -> List[dict]:
        out: List[dict] = []
        key = None
        for page in range(max_pages):
            data = self._limited(name, call, key, wait=wait if page == 0 else max(wait, 3.0))
            out.extend(flatten_orders(data))
            key = data.get("pagination_key") if isinstance(data, dict) else None
            if not key:
                break
        return out

    def open_orders(self, account_id: str, wait: float = 5.0) -> List[dict]:
        return self._paged("open", lambda key: self.tc.order_v3.list_order_open(account_id, pagination_key=key),
                           10, wait)

    def orders_since(self, account_id: str, since: datetime, max_pages: int = 10, wait: float = 5.0) -> List[dict]:
        start = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.") + f"{since.microsecond // 1000:03d}Z"
        return self._paged(
            "history",
            lambda key: self.tc.order_v3.list_order_history(account_id, start_time=start, pagination_key=key),
            max_pages, wait,
        )

    def order_detail(self, account_id: str, client_order_id: str, wait: float = 5.0,
                     reserve: int = 0) -> Optional[dict]:
        data = self._limited("detail", self.tc.order_v3.get_order_detail, account_id, client_order_id,
                             wait=wait, reserve=reserve)
        orders = flatten_orders(data)
        return orders[0] if orders else None

    def cancel_order(self, account_id: str, client_order_id: str, wait: float = 5.0) -> None:
        """Webull can only cancel orders that were placed through the API."""
        self._limited("cancel", self.tc.order_v3.cancel_order, account_id, client_order_id, wait=wait)

    def positions(self, account_id: str, wait: float = 5.0) -> List[dict]:
        data = self._limited("positions", self.tc.account_v2.get_account_position, account_id, wait=wait)
        if isinstance(data, dict):
            data = data.get("data") or data.get("positions") or data.get("holdings") or []
        return [p for p in (data or []) if isinstance(p, dict)]

    def place_sell_limit(self, account_id: str, order: OptionOrder, qty: Decimal, price: Decimal,
                         client_order_id: str, close_intent: bool) -> dict:
        quantity = fmt_qty(qty)
        new_order = {
            "client_order_id": client_order_id,
            "combo_type": "NORMAL",
            "order_type": "LIMIT",
            "limit_price": f"{price:.2f}",
            "quantity": quantity,
            "option_strategy": "SINGLE",
            "side": "SELL",
            "time_in_force": "DAY",
            "entrust_type": "QTY",
            "position_intent": "SELL_TO_CLOSE",  # Webull requires it on every option sell, cash accounts too
            "instrument_type": "OPTION",
            "market": "US",
            "symbol": order.underlying,
            "legs": [{
                "side": "SELL",
                "quantity": quantity,
                "symbol": order.underlying,
                "strike_price": order.strike,
                "option_expire_date": order.expiry,
                "instrument_type": "OPTION",
                "option_type": order.right,
                "market": "US",
            }],
        }
        return self._call(self.tc.order_v3.place_order, account_id, [new_order]) or {}

    def run_events(self, account_id: str, on_payload: Callable, log: logging.Logger,
                   on_connected: Optional[Callable[[], None]] = None) -> None:
        client = make_events_client(self.settings.app_key, self.settings.app_secret, self.events_host)
        client.on_events_message = lambda _event_type, _sub_type, payload, _raw: on_payload(payload)
        client.on_log = lambda _level, message: log.debug("fill alerts: %s", message)
        if on_connected is not None:
            client.on_connect = lambda _client, _payload, _raw: on_connected()
        client.do_subscribe([account_id])  # blocks; reconnects by itself


# --------------------------------------------------------------------------
# Alerts (optional Discord webhook)
# --------------------------------------------------------------------------

class Notifier:
    def __init__(self, store: SettingsStore, log: logging.Logger):
        self.store = store
        self.log = log
        self.sent: "deque[str]" = deque(maxlen=100)
        self._queue: "queue.Queue[str]" = queue.Queue()
        threading.Thread(target=self._run, name="discord", daemon=True).start()

    def send(self, text: str) -> None:
        self.sent.append(text)
        if self.store.settings.discord_webhook:
            self._queue.put(text)

    def _run(self) -> None:
        while True:
            text = self._queue.get()
            url = self.store.settings.discord_webhook
            if not url:
                continue
            try:
                body = json.dumps({"content": text[:1900]}).encode("utf-8")
                req = urllib.request.Request(url, data=body, headers={
                    "Content-Type": "application/json", "User-Agent": f"WebullAutoTakeProfit/{VERSION}"})
                urllib.request.urlopen(req, timeout=10).read()
            except Exception as err:
                self.log.debug("Discord message failed: %s", err)


# --------------------------------------------------------------------------
# The take-profit engine
# --------------------------------------------------------------------------

@dataclass
class LedgerEntry:
    covered: Decimal = D(0)              # contracts of this buy that already have a sell (or are skipped)
    avg: Optional[Decimal] = None        # Webull's average fill price when `covered` was last updated
    label: str = ""
    seen: float = field(default_factory=time.time)
    plan: str = ""                                          # the take-profit levels its fills were split over
    per_level: List[Decimal] = field(default_factory=list)  # contracts given to each of those levels so far

    def split(self, batch: Decimal, levels: Tuple[TpLevel, ...]) -> List[Decimal]:
        """This batch's contracts for each level. Over a buy's partial fills the levels end up with the
        split the whole buy would have had; if the levels were changed in between, the batch is split
        on its own."""
        plan = levels_spec(levels)
        if plan == self.plan and len(self.per_level) == len(levels):
            counts = split_more(self.per_level, batch, levels)
            self.per_level = [a + b for a, b in zip(self.per_level, counts)]
        else:
            counts = split_qty(batch, levels)
            self.plan, self.per_level = plan, list(counts)
        return counts


class TakeProfitEngine:
    LOOKBACK_MINUTES = 15
    RETRY_DELAYS = (0.0, 0.4, 1.0, 2.0)
    EVENT_RETRY = (0.0, 0.3, 0.7)   # a fill alert's order look-up: Webull's record can lag the alert a moment
    CLOSED_GRACE = 2.5              # seconds for recent orders to show a closed order before looking it up
    OWN_EXITS = ("OTO", "OTOCO")    # bracket orders: the buy brings its own take-profit or stop-loss
    CLOSE_RETRY = (0.0, 0.5, 0.5, 1.0)   # a close's tries: Webull can take a moment to free cancelled sells
    CLOSE_FILL_WAIT = 3.0           # seconds a close waits to report its fill

    def __init__(self, broker, store: SettingsStore, account_id: str, close_intent: bool,
                 notifier: Notifier, log: logging.Logger, sleep: Callable[[float], None] = time.sleep):
        self.broker = broker
        self.store = store
        self.account_id = account_id
        self.close_intent = close_intent
        self.notifier = notifier
        self.log = log
        self.sleep = sleep
        self.lock = threading.RLock()
        self.ledger: Dict[str, LedgerEntry] = {}
        self.working: Dict[str, OptionOrder] = {}
        self.open_sells: Dict[str, OptionOrder] = {}   # its own open sells, so cancel and close don't wait
        self._sell_times: Dict[str, float] = {}          # when it placed each one
        self.command_lock = threading.Lock()             # one cancel or close at a time
        self.keys_text = ""                              # keys that work from any window, for status
        self.gone: Dict[str, Tuple[OptionOrder, float]] = {}   # left the open list, not yet in recent orders
        self._turn = False
        self.executor = None  # main() sets a thread pool, so two fills at once don't queue behind each other
        self.paused = False
        self.started = datetime.now(timezone.utc)
        self.placed = 0
        self.failed = 0
        self.dry_runs = 0
        self.last_action = ""
        self.events_state = "off"

    @property
    def s(self) -> Settings:
        return self.store.settings

    # -- startup -----------------------------------------------------------

    def baseline(self, lookback_hours: int = 24) -> Tuple[int, int]:
        """Everything already filled before startup is left alone."""
        everything = [o for o in map(parse_order, self.broker.open_orders(self.account_id)) if o]
        self._remember_sells(everything)
        opens = [o for o in everything if o.side == "BUY"]
        since = self.started - timedelta(hours=lookback_hours)
        history = [o for o in map(parse_order, self.broker.orders_since(self.account_id, since, max_pages=30))
                   if o and o.side == "BUY"]
        with self.lock:
            for o in history + opens:
                entry = self.ledger.get(o.key)
                if entry is None or o.filled_qty > entry.covered:
                    self.ledger[o.key] = LedgerEntry(o.filled_qty, o.avg_price, o.label)
            for o in opens:
                self.working[o.key] = o
        return len(self.ledger), len(opens)

    # -- core ----------------------------------------------------------------

    @staticmethod
    def _batch_price(entry: LedgerEntry, order: OptionOrder) -> Optional[Decimal]:
        """Average price of just the contracts that filled since we last looked."""
        if order.avg_price is None:
            return None
        if entry.covered > 0 and entry.avg is not None:
            batch_qty = order.filled_qty - entry.covered
            batch = (order.avg_price * order.filled_qty - entry.avg * entry.covered) / batch_qty
            if batch <= 0 or batch > order.avg_price * 3:
                return order.avg_price
            return batch
        return order.avg_price

    def process(self, order: Optional[OptionOrder], source: str = "") -> Optional[str]:
        """Called for every sighting of an order. Places a sell for any newly filled contracts."""
        if order is None or order.side != "BUY":
            return None
        s = self.s
        levels = effective_levels(s)
        with self.lock:
            entry = self.ledger.get(order.key)
            if entry is None:
                entry = LedgerEntry(label=order.label)
                self.ledger[order.key] = entry
            entry.seen = time.time()
            if order.filled_qty <= entry.covered:
                return None
            batch_qty = order.filled_qty - entry.covered
            fill = self._batch_price(entry, order)
            counts = entry.split(batch_qty, levels) if len(levels) > 1 else [batch_qty]
            entry.covered, entry.avg = order.filled_qty, order.avg_price  # claimed: no other trigger can double it
            paused = self.paused

        what = f"{fmt_qty(batch_qty)} x {order.label}"
        if s.symbols and order.underlying not in s.symbols:
            self.log.info("Skipped %s (not in your symbols list)", what)
            return "skipped"
        if order.combo in self.OWN_EXITS:
            self.log.info("Skipped %s (a bracket order: it has its own exits)", what)
            return "skipped"
        if paused:
            bought = f" bought @ {fmt_price(fill)}" if fill is not None else ""
            self.log.info("Paused: no take-profit for %s%s", what, bought)
            return "paused"
        if fill is None:
            if not s.live:
                self.dry_runs += 1
                self.last_action = f"DRY RUN {what}: Webull didn't report a fill price"
                self.log.info("DRY RUN: %s filled, but Webull didn't report a fill price", what)
                return "dry-run"
            self._fail(what, "Webull didn't report a fill price", order, batch_qty, None)
            return "failed"

        if len(levels) == 1:
            return self._sell(order, batch_qty, fill, levels[0], 0, "")
        results = []
        for number, (level, qty) in enumerate(zip(levels, counts), start=1):
            if qty > 0:  # a small fill can leave the last levels with nothing
                results.append(self._sell(order, qty, fill, level, number, f" ({number} of {len(levels)})"))
        if "failed" in results:
            return "failed"
        return "dry-run" if results and all(r == "dry-run" for r in results) else "placed"

    def _sell(self, order: OptionOrder, qty: Decimal, fill: Decimal, level: TpLevel, number: int, tag: str) -> str:
        """One take-profit sell: the whole batch, or one level's share of it (number > 0)."""
        s = self.s
        what = f"{fmt_qty(qty)} x {order.label}"
        target = target_price(fill, s, order.underlying, level=level)
        summary = f"{what} bought @ {fmt_price(fill)} -> sell @ {fmt_price(target)}{tag}"
        if not s.live:
            self.dry_runs += 1
            self.last_action = f"DRY RUN {summary}"
            self.log.info("DRY RUN, would place: SELL %s", summary)
            return "dry-run"

        ok, price, info = self._place_with_retry(order, qty, fill, target, number, level)
        if ok:
            with self.lock:
                self.placed += 1
            if info.startswith("ATP"):
                self._track_sell(info, order, qty, price)
            summary = f"{what} bought @ {fmt_price(fill)} -> sell @ {fmt_price(price)}{tag}"
            self.last_action = f"{summary} ({datetime.now().strftime('%H:%M:%S')})"
            self.log.info("PLACED: SELL %s", summary)
            self.notifier.send(f"Take-profit placed: SELL {summary}")
            return "placed"
        self._fail(what + tag, info, order, qty, target)
        return "failed"

    def _fail(self, what: str, reason: str, order: OptionOrder, qty: Decimal, target: Optional[Decimal]) -> None:
        with self.lock:
            self.failed += 1
        at = f" at {fmt_price(target)}" if target is not None else ""
        message = f"COULD NOT place the take-profit for {what}{at}: {reason}. Place it yourself."
        self.last_action = message
        self.log.error(message)
        self.notifier.send(f"WARNING: {message}")

    def _exists(self, order: OptionOrder, attempts: int, level: int = 0) -> Optional[str]:
        """After an unclear error, check whether an earlier try actually reached Webull. Returns its ID."""
        for i in range(attempts):
            coid = tp_client_order_id(order.key, order.filled_qty, i, level)
            try:
                found = self.broker.order_detail(self.account_id, coid)
            except BrokerError:
                continue
            if found and str(found.get("status") or "").upper() not in ("FAILED", ""):
                return coid
        return None

    def _place_with_retry(self, order: OptionOrder, qty: Decimal, fill: Decimal, target: Decimal,
                          number: int = 0, level: Optional[TpLevel] = None) -> Tuple[bool, Decimal, str]:
        if order.underlying in self.s.penny_all_prices:
            coarse = target  # 1-cent steps at every price, so a refusal isn't about the step
        else:
            coarse = target_price(fill, self.s, order.underlying, coarse=True, level=level)
        price = target
        reason = "unknown error"
        uncertain = False
        for attempt, delay in enumerate(self.RETRY_DELAYS):
            if delay:
                self.sleep(delay)
            if uncertain:
                found = self._exists(order, attempt, number)
                if found:
                    return True, price, found
            coid = tp_client_order_id(order.key, order.filled_qty, attempt, number)
            try:
                self.broker.place_sell_limit(self.account_id, order, qty, price, coid, self.close_intent)
                return True, price, coid
            except BrokerError as err:
                reason = str(err) or "rejected"
                # An unclear error (no answer) may still have placed it; a refusal or "too many
                # requests" placed nothing. Once unclear, every later try checks first.
                uncertain = uncertain or not (err.rejected or err.busy)
                self.log.warning("Webull didn't take the sell for %s x %s @ %s (try %d): %s",
                                 fmt_qty(qty), order.label, fmt_price(price), attempt + 1, reason)
                if err.rejected and price != coarse:
                    price = coarse  # maybe this contract moves in 5 or 10 cent steps
        if uncertain:
            found = self._exists(order, len(self.RETRY_DELAYS), number)
            if found:
                return True, price, found
        return False, price, reason

    def on_event(self, payload) -> None:
        """Live order update from Webull: look up the order and act straight away."""
        try:
            if isinstance(payload, (bytes, bytearray)):
                payload = payload.decode("utf-8")
            if isinstance(payload, str):
                payload = json.loads(payload)
            if not isinstance(payload, dict):
                return
            side = str(payload.get("side") or "").upper()
            scene = str(payload.get("scene_type") or "").upper()
            if side and side != "BUY":
                return
            if scene and scene not in ("FILLED", "FINAL_FILLED"):
                return
            coid = payload.get("client_order_id")
            if not coid:
                return
            self.events_state = "on"
            if self.executor is not None:
                self.executor.submit(self._handle_fill, str(coid))  # fills are handled side by side
            else:
                self._handle_fill(str(coid))
        except Exception as err:
            self.log.debug("fill alert not handled: %s", err)

    def _handle_fill(self, coid: str) -> None:
        """Look up the order behind a fill alert and place its take-profit straight away."""
        try:
            last = len(self.EVENT_RETRY) - 1
            for attempt, pause in enumerate(self.EVENT_RETRY):
                if pause:
                    self.sleep(pause)
                try:
                    # A fill alert goes first: it may use every order look-up the rate limit allows.
                    order = parse_order(self.broker.order_detail(self.account_id, coid, wait=2.0))
                except BrokerError as err:
                    self.log.debug("fill alert look-up failed (try %d): %s", attempt + 1, err)
                    continue
                if attempt < last and (order is None or order.filled_qty <= 0):
                    continue  # Webull's order record can lag its fill alert by a moment
                self.process(order, "event")
                return
        except Exception as err:
            self.log.debug("fill alert not handled: %s", err)

    def poll_once(self) -> None:
        """Full backup check: open orders, orders from the last 15 minutes, and orders that just closed."""
        self._check_open()
        self._check_recent()
        self._check_closed()
        self._prune()

    def poll_due(self) -> None:
        """One step of the backup check, as the main loop runs it. Open orders and recent orders take
        turns, so each list is fetched every other step: inside Webull's limit of 2 calls in 2 seconds,
        and the order look-ups stay free for live fill alerts. Raises RateLimited if a list has to wait."""
        self._turn = not self._turn
        if self._turn:
            self._check_open(wait=0)
        else:
            self._check_recent(wait=0)
        self._check_closed(wait=0, after=self.CLOSED_GRACE)
        self._prune()

    def _remember_sells(self, orders: List[OptionOrder]) -> None:
        """Its own sells still working at Webull, from the latest open-orders list. A sell placed in
        the last few seconds is kept even if this list was fetched just before it went in."""
        now = time.monotonic()
        with self.lock:
            fresh = {k: o for k, o in self.open_sells.items() if now - self._sell_times.get(k, 0) < 5}
            listed = {o.client_order_id: o for o in orders
                      if o.side == "SELL" and o.client_order_id.startswith("ATP") and o.filled_qty < o.total_qty}
            self.open_sells = {**fresh, **listed}

    def _check_open(self, wait: float = 5.0) -> None:
        everything = [o for o in map(parse_order, self.broker.open_orders(self.account_id, wait=wait)) if o]
        self._remember_sells(everything)
        opens = [o for o in everything if o.side == "BUY"]
        open_keys = {o.key for o in opens}
        for o in opens:
            self.working[o.key] = o
            self.process(o, "open")
        now = time.monotonic()
        for key in [k for k in self.working if k not in open_keys]:
            self.gone[key] = (self.working.pop(key), now)

    def _check_recent(self, wait: float = 5.0) -> None:
        since = datetime.now(timezone.utc) - timedelta(minutes=self.LOOKBACK_MINUTES)
        for o in map(parse_order, self.broker.orders_since(self.account_id, since, wait=wait)):
            if o and o.side == "BUY":
                self.gone.pop(o.key, None)  # recent orders show how it ended: no look-up needed
                self.process(o, "recent")

    def _check_closed(self, wait: float = 5.0, after: float = 0.0) -> None:
        """Orders that left the open list without showing up in recent orders: look each one up.
        These look-ups leave one call free under the limit for a live fill alert."""
        now = time.monotonic()
        for key, (order, since) in list(self.gone.items()):
            if not order.client_order_id:
                self.gone.pop(key, None)
                continue
            if now - since < after:
                continue
            detail = self.broker.order_detail(self.account_id, order.client_order_id, wait=wait, reserve=1)
            self.gone.pop(key, None)
            self.process(parse_order(detail), "closed")

    def _prune(self, max_age: float = 3 * 24 * 3600) -> None:
        cutoff = time.time() - max_age
        with self.lock:
            for key in [k for k, e in self.ledger.items() if e.seen < cutoff and k not in self.working]:
                del self.ledger[key]

    # -- cancel and close (only when you type them) ---------------------------

    def cancel_sells(self, arg: str = "") -> str:
        """Cancel its own open sells: all of them, or one contract's. Your own sells from the app are
        left alone (Webull can only cancel orders placed through the API)."""
        match = contract_matcher(arg)
        with self.lock:
            sells = [o for o in self.open_sells.values() if match is None or match(o)]
        which = "" if match is None else " for that contract"
        if not sells:
            return f"No open sells from Auto TP{which} to cancel."
        listed = ", ".join(f"{fmt_qty(o.total_qty - o.filled_qty)} x {o.label} @ {fmt_price(o.limit_price)}"
                           for o in sells)
        if not self.s.live:
            return f"DRY RUN: would cancel {len(sells)} sell(s): {listed}."
        done, problems = self._cancel(sells)
        lines = []
        if done:
            lines.append(f"Cancelled {len(done)} sell(s): " + ", ".join(
                f"{fmt_qty(o.total_qty - o.filled_qty)} x {o.label} @ {fmt_price(o.limit_price)}" for o in done) + ".")
        lines += problems
        message = "\n".join(lines)
        self.log.info("cancel: %s", message.replace("\n", " "), extra=FILE_ONLY)  # the reply shows it in the window
        self.notifier.send(message)
        return message

    def _cancel(self, sells: List[OptionOrder]) -> Tuple[List[OptionOrder], List[str]]:
        done, problems = [], []
        for o in sells:
            try:
                self.broker.cancel_order(self.account_id, o.client_order_id, wait=2.0)
                done.append(o)
            except BrokerError as err:
                problems.append(f"COULD NOT cancel the sell for {fmt_qty(o.total_qty - o.filled_qty)} x {o.label} "
                                f"@ {fmt_price(o.limit_price)} ({err}). It may have filled already; check Webull.")
            with self.lock:
                self.open_sells.pop(o.client_order_id, None)
        return done, problems

    def close_positions(self, arg: str = "") -> str:
        """Cancel its sells on a position and sell the whole position now, at the best bid."""
        wanted = (arg or "").strip()
        match = contract_matcher(wanted)
        holdings = self._holdings(match)
        if not holdings:
            return "No option position to close" + ("." if match is None else " for that contract.")
        if not wanted and len(holdings) > 1:
            lines = ["You hold more than one option. Type close all, or close one of them:"]
            for h in holdings:
                strike = format(D(h.contract.strike).normalize(), "f")
                lines.append(f"  close {strike}{h.contract.right[0].lower()}   ({fmt_qty(h.qty)} x {h.contract.label})")
            return "\n".join(lines)
        if not self.s.live:
            lines = []
            for h in holdings:
                with self.lock:
                    n = sum(1 for o in self.open_sells.values() if same_contract(o, h.contract))
                price = close_price(h.last, self.s, h.contract.underlying) if h.last else None
                lines.append(f"DRY RUN: would cancel {n} sell(s) and sell {fmt_qty(h.qty)} x {h.contract.label} "
                             f"at the best bid (limit {fmt_price(price)}). Type live to make it real.")
            return "\n".join(lines)
        return self._close(holdings)

    def _holdings(self, match: Optional[Callable[[OptionOrder], bool]] = None) -> List[Holding]:
        return [h for h in map(parse_position, self.broker.positions(self.account_id))
                if h and (match is None or match(h.contract))]

    def _close(self, holdings: List[Holding]) -> str:
        """Cancels its sells on these positions, then sells each one at the best bid, all straight away."""
        with self.lock:
            sells = [o for o in self.open_sells.values() if any(same_contract(o, h.contract) for h in holdings)]
        done, lines = self._cancel(sells)
        fresh = holdings
        if sells:
            self.sleep(0.5)  # a moment for Webull to free the contracts those sells held
            try:
                fresh = self._holdings()  # a take-profit may have filled meanwhile, in part or in full
            except BrokerError as err:
                self.log.warning("close: couldn't re-read your positions (%s); using the ones just read", err)
        closing = []
        for h in holdings:
            now = next((x for x in fresh if same_contract(x.contract, h.contract)), None)
            if now is None:
                lines.append(f"{h.contract.label}: nothing left to close (its take-profit may have filled).")
                continue
            result = self._place_close(now)
            if isinstance(result, str):
                lines.append(result)
            else:
                closing.append((result, sum(1 for o in done if same_contract(o, h.contract))))
        lines += self._report_closes(closing)
        message = "\n".join(lines)
        self.last_action = message.replace("\n", " ")
        self.log.info("close: %s", self.last_action, extra=FILE_ONLY)  # the reply shows it in the window
        self.notifier.send(message)
        return message

    def _place_close(self, h: Holding):
        """One close sell, with up to four tries. Returns (client order ID, holding, limit) or why not."""
        c = h.contract
        reason, tried, unclear = "no answer", [], False
        for attempt, pause in enumerate(self.CLOSE_RETRY):
            if pause:
                self.sleep(pause)  # usually contracts that a cancelled sell hasn't released yet
                if unclear:  # an earlier try may have gone in after all
                    found = self._close_went_in(tried)
                    if found:
                        return found
                try:
                    h = next((x for x in self._holdings() if same_contract(x.contract, c)), None)
                except BrokerError:
                    pass  # keep the last numbers
                if h is None:
                    return f"{c.label}: nothing left to close (its take-profit may have filled)."
            if h.last is None:
                return f"COULD NOT close {c.label}: Webull didn't give a last price. Close it in Webull."
            price = close_price(h.last, self.s, c.underlying)
            coid = close_client_order_id(c, h.qty, attempt)
            tried.append((coid, h, price))
            try:
                self.broker.place_sell_limit(self.account_id, c, h.qty, price, coid, self.close_intent)
            except BrokerError as err:
                reason = str(err) or "refused"
                unclear = unclear or not (err.rejected or err.busy)
                self.log.warning("close: Webull didn't take the sell for %s x %s @ %s (try %d): %s",
                                 fmt_qty(h.qty), c.label, fmt_price(price), attempt + 1, reason)
                continue
            self._track_sell(coid, c, h.qty, price)
            return coid, h, price
        if unclear:
            found = self._close_went_in(tried)
            if found:
                return found
        return (f"COULD NOT close {c.label}: {reason}. Close it in Webull (a sell you placed in the app keeps its "
                f"contracts until you cancel it there).")

    def _close_went_in(self, tried):
        """After an unclear error: did one of the earlier tries reach Webull?"""
        for coid, h, price in tried:
            try:
                found = self.broker.order_detail(self.account_id, coid, wait=1.0)
            except BrokerError:
                continue
            if found and str(found.get("status") or "").upper() not in ("", "FAILED", "REJECTED", "CANCELLED"):
                self._track_sell(coid, h.contract, h.qty, price)
                return coid, h, price
        return None

    def _track_sell(self, coid: str, c: OptionOrder, qty: Decimal, price: Decimal) -> None:
        """Remembers a sell it just placed, so `cancel` and `close` can find it straight away."""
        with self.lock:
            self._sell_times[coid] = time.monotonic()
            self.open_sells[coid] = OptionOrder(
                key=coid, client_order_id=coid, order_id="", side="SELL", status="SUBMITTED",
                underlying=c.underlying, strike=c.strike, expiry=c.expiry, right=c.right,
                total_qty=qty, filled_qty=D(0), avg_price=None, limit_price=price)

    def _report_closes(self, closing) -> List[str]:
        """Waits a few seconds for the closes to fill, then says how each one went."""
        deadline = time.monotonic() + self.CLOSE_FILL_WAIT
        if closing and self.CLOSE_FILL_WAIT:
            self.sleep(0.3)  # a sell at the bid usually fills within a moment
        lines = []
        for (coid, h, limit), cancelled in closing:
            c = h.contract
            filled, avg, status = D(0), None, ""
            while True:
                try:  # waits its turn under Webull's limit, leaving a look-up free for fill alerts
                    left = max(0.0, deadline - time.monotonic())
                    detail = parse_order(self.broker.order_detail(self.account_id, coid, wait=left, reserve=1))
                except BrokerError:
                    detail = None
                if detail is not None:
                    filled, avg, status = detail.filled_qty, detail.avg_price, detail.status
                if filled >= h.qty or time.monotonic() >= deadline:
                    break
                self.sleep(0.5)
            first = f"cancelled {cancelled} sell(s), then " if cancelled else ""
            if filled >= h.qty:
                with self.lock:  # filled, so no longer one of its open sells
                    self.open_sells.pop(coid, None)
                    self._sell_times.pop(coid, None)
                lines.append(f"CLOSED {fmt_qty(h.qty)} x {c.label}: {first}sold @ {fmt_price(avg)}.")
            elif filled > 0:
                lines.append(f"CLOSING {fmt_qty(h.qty)} x {c.label}: {first}{fmt_qty(filled)} sold @ {fmt_price(avg)} "
                             f"so far; the rest is working at the best bid, down to {fmt_price(limit)}. Check Webull.")
            else:
                state = f" ({status.lower()})" if status else ""
                lines.append(f"CLOSING {fmt_qty(h.qty)} x {c.label}: {first}the sell is in at the best bid, down to "
                             f"{fmt_price(limit)}, not filled yet{state}. Check Webull.")
        return lines

    def status_text(self) -> str:
        s = self.s
        symbols = ", ".join(sorted(s.symbols)) if s.symbols else "every option you buy"
        mode = "LIVE (places real sell orders)" if s.live else "DRY RUN (places nothing)"
        alerts = {"on": "on", "starting": "connecting", "off": "off",
                  "down": "unavailable, using the backup check"}.get(self.events_state, self.events_state)
        lines = [
            f"Mode: {mode}{'  [PAUSED]' if self.paused else ''}",
            f"Take-profit: {describe_tp(s)}, rounded {s.rounding}",
            f"Watching: {symbols}",
            f"Live fill alerts: {alerts}; backup check every {s.poll_seconds:g}s (open and recent orders take turns)",
            f"Since start: {self.placed} placed, {self.failed} failed, {self.dry_runs} dry-run; "
            f"{len(self.open_sells)} of its sells open now",
        ]
        if self.keys_text:
            lines.append(f"Keys (from any window): {self.keys_text}")
        if self.last_action:
            lines.append(f"Last: {self.last_action}")
        return "\n".join(lines)


# --------------------------------------------------------------------------
# Typed commands
# --------------------------------------------------------------------------

def set_take_profit(store: SettingsStore, raw: str) -> str:
    """Saves a take-profit typed as `tp ...` (or given with --tp) and says what it is now."""
    levels = parse_levels(raw)
    if not levels:
        raise ValueError("Type it like: tp 20, tp 5%, or tp 50% +10, 50% +20")
    if len(levels) == 1 and not levels[0].percent:
        value = levels[0].amount
        changes = {"dollars_per_contract": fmt_dollars(value)}
        if store.settings.tp_levels:
            changes["levels"] = ""  # back to a single dollar take-profit
        store.save_values("take_profit", changes)
        return (f"Take-profit is now ${fmt_dollars(value)} a contract (${value / 100:.2f} above your fill). "
                f"It applies to your next fills; sells already placed stay where they are.")
    store.save_values("take_profit", {"levels": levels_spec(levels)})
    return (f"Take-profit is now {describe_tp(store.settings)}. "
            f"It applies to your next fills; sells already placed stay where they are.")


class Console:
    TP_WORDS = ("tp", "takeprofit", "take-profit")

    def __init__(self, engine: TakeProfitEngine, store: SettingsStore, stop: threading.Event):
        self.engine = engine
        self.store = store
        self.stop = stop

    def handle(self, line: str) -> str:
        line = (line or "").strip()
        if not line:
            return ""
        cmd, _, arg = line.partition(" ")
        cmd = cmd.lower()
        if cmd in self.TP_WORDS or re.match(r"[+$]*\d", cmd):
            raw = arg.strip() if cmd in self.TP_WORDS else line  # "20", "5%" or "50% +10, 50% +20" alone work too
            if not raw:
                return (f"Take-profit is {describe_tp(self.store.settings)}. "
                        f"Change it like: tp 20, tp 5%, or tp 50% +10, 50% +20")
            try:
                return set_take_profit(self.store, raw)
            except ValueError as err:
                return str(err)
        if cmd in ("cancel", "close"):
            try:
                with self.engine.command_lock:  # a typed command and a key press take turns
                    if cmd == "cancel":
                        return self.engine.cancel_sells(arg)
                    return self.engine.close_positions(arg)
            except ValueError as err:
                return str(err)
            except BrokerError as err:
                return f"COULD NOT {cmd}: Webull didn't answer ({err}). Do it in Webull."
        if cmd == "status":
            return self.engine.status_text()
        if cmd == "pause":
            self.engine.paused = True
            return "Paused. New fills won't get a take-profit until you type resume."
        if cmd == "resume":
            self.engine.paused = False
            return "Resumed. New fills get a take-profit again."
        if cmd == "live":
            self.store.save_value("take_profit", "mode", "live")
            return "LIVE: your next fills get real sell orders."
        if cmd in ("dry", "dry-run", "dryrun"):
            self.store.save_value("take_profit", "mode", "dry-run")
            return "Dry run: it shows what it would place and places nothing."
        if cmd in ("quit", "exit", "q", "stop"):
            self.stop.set()
            return "Stopping..."
        if cmd in ("help", "?", "h"):
            keys = self.engine.keys_text
            return HELP + (f"\nKeys that work from any window: {keys} (change them in config.ini)" if keys else "")
        return "Unknown command. Type help."

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                line = input()
            except (EOFError, KeyboardInterrupt, OSError):
                return  # no keyboard attached (e.g. running as a service)
            try:
                reply = self.handle(line)
            except Exception as err:  # keep the window taking commands whatever happens
                self.engine.log.exception("Command failed: %s", line)
                reply = f"That didn't work ({err}). Check Webull, and try again."
            if reply:
                print(reply, flush=True)


# Words in a reply that mean a key press needs a look (it plays the other sound).
KEY_TROUBLE = ("COULD NOT", "not filled", "Check Webull", "DRY RUN", "No option position", "No open sells",
               "more than one", "nothing left", "Which contract", "Unknown command", "didn't work")
WM_QUIT, WM_HOTKEY, WM_USER, PM_NOREMOVE = 0x0012, 0x0312, 0x0400, 0x0000


class Hotkeys:
    """Keys that run a command from any window (Windows only), so a macro pad can close a trade with
    Webull in front. A press while the last one is still running is ignored, so a double press can't
    close twice."""

    def __init__(self, run_command: Callable[[str], str], bindings, log: logging.Logger, sounds: bool = True,
                 register: Optional[Callable[[int, int, int], bool]] = None):
        self.run_command = run_command
        self.bindings = list(bindings)
        self.log = log
        self.sounds = sounds
        self._register = register    # tests stand in for Windows' RegisterHotKey
        self.active: Dict[int, Tuple[str, str]] = {}
        self.busy = threading.Lock()
        self.ready = threading.Event()
        self.thread_id = 0
        self._user32 = None

    def start(self) -> bool:
        if sys.platform != "win32" or not self.bindings:
            return False
        threading.Thread(target=self._loop, name="keys", daemon=True).start()
        self.ready.wait(3.0)
        return bool(self.active)

    def describe(self) -> str:
        return ", ".join(f"{key} = {command}" for command, key in self.active.values())

    @staticmethod
    def _windows():
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT,
                                        wintypes.UINT]
        user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        for fn in (user32.RegisterHotKey, user32.UnregisterHotKey, user32.GetMessageW, user32.PeekMessageW,
                   user32.PostThreadMessageW):
            fn.restype = wintypes.BOOL
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        return ctypes, wintypes.MSG, user32, kernel32

    def _loop(self) -> None:
        try:
            ctypes, MSG, user32, kernel32 = self._windows()
            msg = MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)  # gives this thread a queue
            self.thread_id = kernel32.GetCurrentThreadId()
            self._user32 = user32
            register = self._register or (
                lambda n, mods, code: user32.RegisterHotKey(None, n, mods | MOD_NOREPEAT, code))
            for n, (command, key) in enumerate(self.bindings, start=1):
                mods, code = parse_hotkey(key)
                if register(n, mods, code):
                    self.active[n] = (command, key)
                else:
                    self.log.warning("Couldn't use %s for %s: another program is using that key.", key, command)
        except Exception as err:
            self.log.warning("Keys aren't available: %s", err)
            return
        finally:
            self.ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and msg.wParam in self.active:
                    self.press(*self.active[msg.wParam])
        finally:
            if self._register is None:
                for n in self.active:
                    user32.UnregisterHotKey(None, n)

    def stop(self) -> None:
        if self._user32 is not None and self.thread_id:
            self._user32.PostThreadMessageW(self.thread_id, WM_QUIT, 0, 0)

    def press(self, command: str, key: str) -> None:
        if not self.busy.acquire(blocking=False):
            self.log.info("%s: still busy with the last key, so this press was ignored.", key)
            return
        threading.Thread(target=self._run, args=(command, key), name="key", daemon=True).start()

    def _run(self, command: str, key: str) -> None:
        try:
            self.log.info("%s pressed: %s", key, command)
            try:
                reply = self.run_command(command)
            except Exception as err:
                self.log.exception("%s: %s failed", key, command)
                reply = f"COULD NOT {command}: {err}. Check Webull."
        finally:
            self.busy.release()
        if reply:
            print(reply, flush=True)
        self.sound(reply)

    def sound(self, reply: str) -> None:
        """A short sound: the usual one when it's done, the error one if the reply needs a look."""
        if not self.sounds or sys.platform != "win32":
            return
        try:
            import winsound
            trouble = any(word in (reply or "") for word in KEY_TROUBLE)
            winsound.MessageBeep(winsound.MB_ICONHAND if trouble else winsound.MB_OK)
        except Exception:
            pass


# --------------------------------------------------------------------------
# Startup
# --------------------------------------------------------------------------

def setup_logging(log_dir: Path, queued: bool = True) -> logging.Logger:
    log_dir.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("autotp")
    log.setLevel(logging.DEBUG)
    log.propagate = False
    if not log.handlers:
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.INFO)
        console.setFormatter(logging.Formatter("%(asctime)s  %(message)s", "%H:%M:%S"))
        console.addFilter(lambda record: not getattr(record, "file_only", False))
        if queued:
            # The window gets its lines through a queue: in a Windows console, starting to select text
            # pauses everything written to it until the selection ends, and the sells mustn't wait for that.
            lines: "queue.SimpleQueue" = queue.SimpleQueue()
            logging.handlers.QueueListener(lines, console, respect_handler_level=True).start()
            to_window = logging.handlers.QueueHandler(lines)
            to_window.setLevel(logging.INFO)
            log.addHandler(to_window)
        else:
            log.addHandler(console)
        file = logging.handlers.TimedRotatingFileHandler(
            log_dir / "autotp.log", when="midnight", backupCount=30, encoding="utf-8")
        file.setLevel(logging.DEBUG)
        file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(file)
    return log


def us_market_hours(now: Optional[datetime] = None) -> bool:
    """True from 9:25 to 16:20 New York time, Monday to Friday (holidays aren't checked)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)

    def nth_sunday(month: int, n: int) -> datetime:
        first = datetime(now.year, month, 1, tzinfo=timezone.utc)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))

    dst_start = nth_sunday(3, 2) + timedelta(hours=7)   # 2am EST
    dst_end = nth_sunday(11, 1) + timedelta(hours=6)    # 2am EDT
    eastern = now + timedelta(hours=-4 if dst_start <= now < dst_end else -5)
    if eastern.weekday() >= 5:
        return False
    minute = eastern.hour * 60 + eastern.minute
    return 9 * 60 + 25 <= minute <= 16 * 60 + 20


def choose_account(accounts: List[dict], wanted: str) -> Optional[dict]:
    if wanted:
        return next((a for a in accounts if str(a.get("account_id")) == wanted.strip()), None)
    if len(accounts) == 1:
        return accounts[0]
    return None


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Webull auto take-profit for option buys.")
    parser.add_argument("--config", default=str(BASE_DIR / "config.ini"), help="settings file (default: config.ini)")
    parser.add_argument("--tp", help="take-profit, e.g. 20 ($ a contract), 5%% or \"50%% +10, 50%% +20\" "
                                     "(saved to config.ini)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="place real sell orders (saved to config.ini)")
    mode.add_argument("--dry-run", action="store_true", help="only show what it would place (saved to config.ini)")
    parser.add_argument("--check", action="store_true", help="connect, show your account, then exit")
    args = parser.parse_args(argv)

    log = setup_logging(BASE_DIR / "logs")
    config_path = Path(args.config)
    example = config_path.with_name("config.example.ini")
    if not config_path.exists() and example.exists():
        shutil.copyfile(example, config_path)
        print(f"Made {config_path.name} from {example.name}. Add your App Key and App Secret to it, then run again.")
        return 2
    try:
        store = SettingsStore(config_path)
        if args.tp:
            set_take_profit(store, args.tp)
        if args.live:
            store.save_value("take_profit", "mode", "live")
        if args.dry_run:
            store.save_value("take_profit", "mode", "dry-run")
    except ValueError as err:
        print(f"config.ini has a problem: {err}")
        return 2
    s = store.settings
    if not s.app_key or not s.app_secret:
        print("Add your Webull App Key and App Secret to config.ini first (see README.md).")
        return 2

    print(f"Webull auto take-profit {VERSION}")
    print("Connecting to Webull...")
    print("  First run (or after 15 days unused): Webull texts you a code and puts a prompt in the Webull app")
    print("  (Menu > Messages > OpenAPI Notifications > Check Now). Enter the code within 5 minutes.")
    try:
        broker = WebullBroker(s, BASE_DIR)
        accounts = broker.accounts()
    except Exception as err:
        print(f"Couldn't connect to Webull: {err}")
        print("Check the App Key and App Secret in config.ini, and approve the prompt in the Webull app if one came.")
        return 1

    account = choose_account(accounts, s.account_id)
    if account is None:
        print("Pick the account to watch: paste its account_id into config.ini.")
        for a in accounts:
            print(f"  account_id = {a.get('account_id')}   ({a.get('account_number', '')}, {a.get('account_type', '')})")
        return 2
    account_id = str(account.get("account_id"))
    account_type = str(account.get("account_type") or "").upper()
    if account_type == "MARGIN" and not s.allow_margin:
        print("This is a margin account. In a margin account a buy can close a short, and a take-profit sell")
        print("would then open a new short. If every option buy you make opens a long position,")
        print("set allow_margin = true in config.ini and run it again.")
        return 2
    print(f"Watching account {account.get('account_number') or account_id} ({account_type or 'unknown type'}).")

    if args.check:
        opens = [o for o in map(parse_order, broker.open_orders(account_id)) if o]
        print(f"Connection works. {len(opens)} open option order(s) right now.")
        print(f"Take-profit: {describe_tp(s)}. Mode: {s.mode}.")
        return 0

    notifier = Notifier(store, log)
    engine = TakeProfitEngine(broker, store, account_id, account_type == "MARGIN", notifier, log)
    engine.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="fill")
    try:
        known, working = engine.baseline()
    except BrokerError as err:
        print(f"Couldn't read your orders from Webull: {err}")
        return 1
    log.info("Ready. Fills from now on get a take-profit (%d earlier order(s) left alone, %d still open).",
             known, working)

    stop = threading.Event()
    if s.use_events:
        engine.events_state = "starting"

        def connected():
            if engine.events_state != "on":
                log.info("Live fill alerts connected.")
            engine.events_state = "on"

        def events_loop():
            try:
                broker.run_events(account_id, engine.on_event, log, on_connected=connected)
            except Exception as err:
                log.debug("fill alerts stopped: %s", err)
            engine.events_state = "down"
            log.info("Live fill alerts aren't available; it checks your orders every %gs instead.",
                     store.settings.poll_seconds)

        threading.Thread(target=events_loop, name="fill-alerts", daemon=True).start()

    console = Console(engine, store, stop)
    keys = Hotkeys(console.handle, s.hotkeys, log, sounds=s.key_sounds)
    if keys.start():
        engine.keys_text = keys.describe()
    print(engine.status_text())
    print("Type help for commands.")
    threading.Thread(target=console.run, name="console", daemon=True).start()

    backoff = 0.0
    try:
        while not stop.is_set():
            started = time.time()
            try:
                if store.maybe_reload():
                    log.info("Settings changed: take-profit %s, %s.", describe_tp(store.settings), store.settings.mode)
            except ValueError as err:
                log.error("config.ini has a problem (%s); keeping the previous settings.", err)
                try:
                    store._mtime = store.path.stat().st_mtime
                except OSError:
                    pass
            try:
                engine.poll_due()
                backoff = 0.0
            except RateLimited:
                backoff = 0.0  # its turn comes round again on the next step
            except BrokerError as err:
                if err.busy:  # Webull's rate limit: the check slows itself down; fill alerts are unaffected
                    backoff = 1.0
                    log.debug("Backup check: Webull asked it to slow down (%s).", err)
                else:
                    backoff = min(backoff * 2 or 2.0, 30.0)
                    log.warning("Webull didn't answer (%s). Trying again in %.0fs.", err, backoff)
            except Exception:
                backoff = min(backoff * 2 or 2.0, 30.0)
                log.exception("Unexpected error; carrying on.")
            interval = store.settings.poll_seconds if us_market_hours() else max(30.0, store.settings.poll_seconds)
            wait = max(0.1, interval - (time.time() - started)) + backoff
            stop.wait(wait)
    except KeyboardInterrupt:
        pass
    keys.stop()
    print("Stopped. Any take-profit sells it placed stay open in Webull.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
