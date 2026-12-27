"""Kalshi 15-minute crypto Up/Down markets -> rounds.

Inputs, from the archive layout (``data/kalshi/``), one series per asset
(``KXBTC15M`` ...):

* markets/kalshi-markets-<day>.jsonl.gz        -- day D and, when present, D+1
* orderbook/<SERIES>/...-<day>.jsonl.gz        -- day D-1 and day D
* trades/<SERIES>/...-<day>.jsonl.gz           -- day D

Kalshi publishes a snapshot per market and then the changes to it, and the
files are cut on the UTC day: a market that opens at 00:00 was subscribed
before midnight, so its snapshot and first changes are in D-1's file. D-1 is
read only for the markets that open on D.

A Kalshi book is bids on both outcomes; Up is ``yes`` and Down is ``no``. A
yes ask at ``p`` is a no bid at ``1 - p``. Bases: ``bid`` = the best bid of a
side, ``mid`` = (yes bid + yes ask) / 2 for Up and its mirror for Down,
``trade`` = a print's ``yes_price`` for Up and ``no_price`` for Down (one
contract, so every print prices both sides).

The top of book is rebuilt from the snapshot and the changes; a quote is
recorded when the top changes, and nothing is recorded for a market until a
snapshot of it has been seen, so a book is never priced from changes alone.
Outcome: ``result`` -- ``yes`` up, ``no`` down, anything else unknown.
"""

from __future__ import annotations

import gzip
import json
import os
import sys

from .rounds import Scan, row

BASES = ("mid", "bid", "trade")
VENUE = "kalshi"
ASSETS = ("BTC", "ETH", "SOL", "XRP", "DOGE", "BNB", "HYPE")
ROUND_SEC = 900
UNIT = 10000  # prices are 4-decimal dollar strings: "0.9880" -> 9880


def series_of(asset: str) -> str:
    return f"KX{asset}15M"


def _jsonl(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def _units(v, scale):
    """A decimal string as an integer number of 1/scale, else None."""
    try:
        return round(float(v) * scale)
    except (TypeError, ValueError):
        return None


def outcome_of(m: dict) -> str:
    res = str(m.get("result") or "").lower()
    return "up" if res == "yes" else "down" if res == "no" else "unknown"


def _path(root, dataset, asset, day):
    s = series_of(asset)
    return os.path.join(root, "data", "kalshi", dataset, s, f"{s}-kalshi-{dataset}-{day}.jsonl.gz")


def markets_for(root, day, day_start, next_day):
    """15-minute markets opening within day D, keyed by ticker, from D's and
    D+1's markets files. A row with a result wins over one without."""
    out = {}
    for d in (day, next_day):
        p = os.path.join(root, "data", "kalshi", "markets", f"kalshi-markets-{d}.jsonl.gz")
        if not os.path.exists(p):
            continue
        for m in _jsonl(p):
            try:
                start_ms, end_ms, ticker = int(m["open_ms"]), int(m["close_ms"]), str(m["ticker"])
            except (KeyError, TypeError, ValueError):
                continue
            if end_ms - start_ms != ROUND_SEC * 1000 or not (day_start <= start_ms // 1000 < day_start + 86400):
                continue
            old = out.get(ticker)
            if old is None or outcome_of(m) != "unknown" or outcome_of(old) == "unknown":
                out[ticker] = m
    return out


class Book:
    """Both bid ladders of one market, with the best price of each cached."""

    __slots__ = ("lv", "best", "ready", "shown", "clock")

    def __init__(self):
        self.lv = {"yes": {}, "no": {}}
        self.best = {"yes": None, "no": None}
        self.ready = False   # a snapshot has been applied
        self.shown = False   # the current top has been handed to the Scan
        self.clock = 0       # latest time seen for this market, ms

    def snapshot(self, msg):
        before = dict(self.best)
        for side, key in (("yes", "yes_dollars_fp"), ("no", "no_dollars_fp")):
            lv = {}
            for pair in msg.get(key) or ():
                try:
                    p, size = _units(pair[0], UNIT), _units(pair[1], 100)
                except (TypeError, IndexError):
                    continue
                if p is not None and size is not None and size > 0 and 0 < p < UNIT:
                    lv[p] = size
            self.lv[side] = lv
            self.best[side] = max(lv) if lv else None
        if not self.ready or self.best != before:   # a repeated snapshot with the same top is not a new quote
            self.shown = False
        self.ready = True

    def delta(self, msg):
        side = msg.get("side")
        p, d = _units(msg.get("price_dollars"), UNIT), _units(msg.get("delta_fp"), 100)
        if side not in self.lv or p is None or d is None or not (0 < p < UNIT):
            return
        lv = self.lv[side]
        size = lv.get(p, 0) + d
        best = self.best[side]
        if size > 0:
            lv[p] = size
            if best is None or p > best:
                self.best[side] = p
                self.shown = False
        else:
            lv.pop(p, None)
            if p == best:
                self.best[side] = max(lv) if lv else None
                self.shown = False


def _quote(sc: Scan, ts: int, book: Book):
    """Hand the top of ``book`` to the Scan. Mid needs both sides quoted."""
    yb, nb = book.best["yes"], book.best["no"]
    if yb is not None and nb is not None:
        mid = (yb + (UNIT - nb)) / (2 * UNIT)
        sc.add(ts, "mid", "up", mid)
        sc.add(ts, "mid", "down", 1 - mid)
    if yb is not None:
        sc.add(ts, "bid", "up", yb / UNIT)
    if nb is not None:
        sc.add(ts, "bid", "down", nb / UNIT)
    book.shown = True


def _replay(path, books, scans, only_state):
    """Apply one order-book file to ``books``. With ``only_state`` (the file of
    the day before) nothing is recorded: it only brings the books of markets
    that open at midnight up to date."""
    with gzip.open(path, "rb") as f:
        for line in f:
            # an archive row starts {"ticker":"<ticker>", ...: skip other markets unparsed
            r = None
            if line.startswith(b'{"ticker":"'):
                ticker = line[11:line.find(b'"', 11)].decode("ascii", "replace")
            else:
                if not line.strip():
                    continue
                r = json.loads(line)
                ticker = r.get("ticker")
            book = books.get(ticker)
            if book is None:
                continue
            if r is None:
                r = json.loads(line)
            msg = (r.get("payload") or {}).get("msg") or {}
            if r.get("type") == "snapshot":
                book.snapshot(msg)
            elif book.ready:
                book.delta(msg)
            # A snapshot carries our receipt time only, a change the venue's own
            # time, which can be a little earlier than the receipt of the snapshot
            # it builds on. Rows are in arrival order, so the clock never runs back.
            ts = r.get("ts_ms")
            if ts is None:
                ts = r.get("recv_ms")
            if ts is not None and int(ts) > book.clock:
                book.clock = int(ts)
            if only_state or not book.ready or book.shown or not book.clock:
                continue
            sc = scans[ticker]
            if book.clock >= sc.start_ms:
                _quote(sc, book.clock, book)


def extract(root, day, day_start, next_day, assets=ASSETS, prev_day=None):
    """Rounds of every asset whose day-D order-book file exists under ``root``."""
    rows = []
    mk = markets_for(root, day, day_start, next_day)
    for asset in assets:
        ob = _path(root, "orderbook", asset, day)
        if not os.path.exists(ob):
            continue
        prefix = series_of(asset) + "-"
        mine = {t: m for t, m in mk.items() if t.startswith(prefix)}
        scans = {t: Scan(int(m["open_ms"]), int(m["close_ms"])) for t, m in mine.items()}
        books = {t: Book() for t in mine}
        before = _path(root, "orderbook", asset, prev_day) if prev_day else None
        if before and os.path.exists(before):
            _replay(before, books, scans, True)
        else:
            print(f"{day} {asset}: no order book of the day before; the market that opens at 00:00 UTC gets no quotes", file=sys.stderr)
        _replay(ob, books, scans, False)

        trades = _path(root, "trades", asset, day)
        if os.path.exists(trades):
            for r in _jsonl(trades):
                sc = scans.get(r.get("ticker"))
                ts = r.get("created_ms")
                if sc is None or ts is None:
                    continue
                for side, key in (("up", "yes_price"), ("down", "no_price")):
                    p = _units(r.get(key), UNIT)
                    if p is not None and 0 < p < UNIT:
                        sc.add(int(ts), "trade", side, p / UNIT)

        for t, m in mine.items():
            scan = scans[t].result(BASES)
            rows.append(row(VENUE, asset, t, int(m["open_ms"]) // 1000, int(m["close_ms"]) // 1000, outcome_of(m), scan, BASES))
    return rows
