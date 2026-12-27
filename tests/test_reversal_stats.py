"""Hand-computed checks for reversal_stats. Run: python -m unittest discover -s tests"""

import csv
import datetime as dt
import gzip
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from reversal_stats import __main__ as cli  # noqa: E402
from reversal_stats import kalshi, polymarket, predict, report  # noqa: E402
from reversal_stats.rounds import detect, read_rounds, tkey  # noqa: E402

DAY = "2026-11-09"
PREV = "2026-11-08"
NEXT = "2026-11-10"
D0 = int(dt.datetime(2026, 11, 9, tzinfo=dt.timezone.utc).timestamp())


def gz(path, rows, compact=False):
    """``compact`` writes rows the way the archive does, without spaces."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, separators=(",", ":") if compact else None) + "\n")


def pm_market(start, outcome, tok):
    return {"slug": f"btc-updown-5m-{start}", "start_sec": start, "end_sec": start + 300, "interval_sec": 300,
            "token_ids": [f"{tok}u", f"{tok}d"], "resolved": outcome is not None,
            "outcome_prices": outcome or ["0.5", "0.5"]}


def bba(slug, tok, ts, bid, ask):
    return {"slug": slug, "asset_id": tok, "event_type": "best_bid_ask", "event_ts_ms": ts, "recv_ms": ts + 5,
            "payload": {"best_bid": bid, "best_ask": ask, "asset_id": tok}}


def trade(slug, tok, ts, px):
    return {"slug": slug, "asset_id": tok, "event_ts_ms": ts, "payload": {"price": px, "asset_id": tok, "side": "BUY", "size": "1"}}


class DetectTest(unittest.TestCase):
    def test_first_crossing_per_threshold_and_window(self):
        ev = [
            (999, "mid", "up", 0.99),        # before the window: ignored
            (1000, "mid", "up", 0.91),
            (1500, "mid", "down", 0.95),     # down reaches 93 and 95 first
            (1600, "mid", "up", 0.995),      # up reaches 98 and 99
            (2000, "mid", "down", 0.999),    # at end_ms: outside
        ]
        s = detect(ev, 1000, 2000, ("mid",))
        h = s["hits"]
        self.assertEqual(h[("mid", 0.90)], ("up", 1000, 0.91))
        self.assertEqual(h[("mid", 0.93)], ("down", 1500, 0.95))
        self.assertEqual(h[("mid", 0.95)], ("down", 1500, 0.95))
        self.assertEqual(h[("mid", 0.98)], ("up", 1600, 0.995))
        self.assertEqual(h[("mid", 0.99)], ("up", 1600, 0.995))
        self.assertEqual((s["peak_up"], s["peak_down"], s["samples"]), (0.995, 0.95, 3))

    def test_binary_rounding_still_counts_as_reached(self):
        s = detect([(0, "mid", "up", (0.94 + 0.96) / 2)], 0, 10, ("mid",))
        self.assertIn(("mid", 0.95), s["hits"])

    def test_order_independent_and_ties_go_to_arrival_order(self):
        ev = [(1500, "mid", "down", 0.97), (1200, "mid", "up", 0.99), (1200, "mid", "down", 0.99),
              (1100, "mid", "up", 0.92)] + [(1300 + i, "mid", "up", 0.995) for i in range(1000)]
        h = detect(ev, 1000, 2000, ("mid",))["hits"]
        self.assertEqual(h[("mid", 0.90)], ("up", 1100, 0.92))
        self.assertEqual(h[("mid", 0.95)], ("up", 1200, 0.99))       # same ts as down: up arrived first
        self.assertEqual(h[("mid", 0.99)], ("up", 1200, 0.99))
        self.assertEqual(len(detect(ev, 1000, 2000, ("mid",))["hits"]), 5)

    def test_threshold_keys(self):
        self.assertEqual([tkey(t) for t in (0.9, 0.93, 0.995)], ["90", "93", "99.5"])


class PolymarketTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        base = os.path.join(self.root, "data", "polymarket", "daily")
        s1, s2, s3 = D0, D0 + 300, D0 + 86400 - 300     # s3 = last slot of the day
        m1, m2, m3 = pm_market(s1, ["1", "0"], "a"), pm_market(s2, ["0", "1"], "b"), pm_market(s3, None, "c")
        prev = pm_market(D0 - 300, ["1", "0"], "z")                    # starts the day before: excluded
        gz(f"{base}/markets/BTC-5m/BTC-5m-markets-{DAY}.jsonl.gz", [prev, m1, m2, m3])
        # m3's outcome only arrives in the next day's file
        gz(f"{base}/markets/BTC-5m/BTC-5m-markets-{NEXT}.jsonl.gz", [pm_market(s3, ["0", "1"], "c")])
        t1, t2, t3 = s1 * 1000, s2 * 1000, s3 * 1000
        gz(f"{base}/best_bid_ask/BTC-5m/BTC-5m-best_bid_ask-{DAY}.jsonl.gz", [
            # m1: up mid 0.95 at +10s; written out of order on purpose
            bba(m1["slug"], "au", t1 + 20_000, "0.97", "0.99"),
            bba(m1["slug"], "au", t1 + 10_000, "0.94", "0.96"),
            bba(m1["slug"], "ad", t1 + 30_000, "0", "1"),            # empty book: no mid, no bid
            # m2: up mid 0.92 then down wins -> reversal at 90
            bba(m2["slug"], "bu", t2 + 5_000, "0.91", "0.93"),
            bba(m2["slug"], "bd", t2 + 200_000, "0.98", "0.99"),
            # m3: one-sided book (no ask): bid basis only
            bba(m3["slug"], "cd", t3 + 290_000, "0.99", ""),
        ])
        gz(f"{base}/last_trade_price/BTC-5m/BTC-5m-last_trade_price-{DAY}.jsonl.gz", [
            trade(m1["slug"], "au", t1 + 15_000, "0.96"),
            trade(m2["slug"], "bu", t2 + 299_999, "0.99"),             # trade basis: up at 99, lost
        ])

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_rounds(self):
        rows = {r["slug"][-10:]: r for r in polymarket.extract(self.root, DAY, D0, NEXT)}
        self.assertEqual(len(rows), 3)
        r1, r2, r3 = rows[str(D0)], rows[str(D0 + 300)], rows[str(D0 + 86100)]
        self.assertEqual(r1["outcome"], "up")
        self.assertEqual((r1["mid_95_side"], r1["mid_95_ts_ms"]), ("up", D0 * 1000 + 10_000))
        self.assertEqual((r1["mid_98_side"], r1["mid_98_px"]), ("up", "0.98"))
        self.assertEqual(r1["bid_95_ts_ms"], D0 * 1000 + 20_000)
        self.assertEqual(r1["trade_95_px"], "0.96")
        self.assertEqual((r1["samples"], r1["peak_down"]), (2, ""))
        self.assertEqual((r2["outcome"], r2["mid_90_side"], r2["mid_95_side"]), ("down", "up", "down"))
        self.assertEqual(r2["trade_99_side"], "up")
        self.assertEqual(r3["outcome"], "down")                         # from the next day's file
        self.assertEqual((r3["mid_90_side"], r3["bid_99_side"]), ("", "down"))

    def test_extract_then_report(self):
        out = tempfile.mkdtemp()
        try:
            cli.main(["extract", "--venue", "polymarket", "--data", self.root, "--day", DAY, "--out", os.path.join(out, "rounds")])
            rows = read_rounds(os.path.join(out, "rounds", f"{DAY}.csv.gz"))
            self.assertEqual(len(rows), 3)
            cli.main(["report", "--venue", "polymarket", "--rounds", os.path.join(out, "rounds"), "--out", out])
            with open(os.path.join(out, "results", "summary.csv"), encoding="utf-8") as f:
                s = {(r["asset"], r["threshold_pct"]): r for r in csv.DictReader(f)}
            # 90%: m1 (up, won), m2 (up, lost) -> 2 triggers, 1 reversal
            self.assertEqual((s[("ALL", "90")]["triggered"], s[("ALL", "90")]["reversed"]), ("2", "1"))
            self.assertEqual(s[("ALL", "90")]["reversal_rate_pct"], "50.000")
            self.assertEqual(s[("BTC", "90")]["avg_trigger_price"], f"{(0.95 + 0.92) / 2:.4f}")
            # 95%: m1 up (won), m2 down (won) -> 0 reversals
            self.assertEqual((s[("ALL", "95")]["triggered"], s[("ALL", "95")]["reversed"]), ("2", "0"))
            with open(os.path.join(out, "results", "by_price_basis.csv"), encoding="utf-8") as f:
                b = {(r["asset"], r["threshold_pct"], r["basis"]): r for r in csv.DictReader(f)}
            # trade 99: only m2's 0.99 print, up lost
            self.assertEqual((b[("ALL", "99", "trade")]["triggered"], b[("ALL", "99", "trade")]["reversed"]), ("1", "1"))
            # bid 99: m3 down at 0.99, won
            self.assertEqual((b[("ALL", "99", "bid")]["triggered"], b[("ALL", "99", "bid")]["reversed"]), ("1", "0"))
            with open(os.path.join(out, "results", "by_seconds_to_close.csv"), encoding="utf-8") as f:
                sc = {(r["asset"], r["threshold_pct"], r["seconds_to_close"]): r for r in csv.DictReader(f)}
            # m1 reached 95 with 290 s left, m2 with 100 s left
            self.assertEqual((sc[("ALL", "95", "120-300")]["triggered"], sc[("ALL", "95", "60-120")]["triggered"]), ("1", "1"))
            with open(os.path.join(out, "results", "by_loser_peak.csv"), encoding="utf-8") as f:
                lp = {(r["asset"], r["loser_peak_at_least_pct"]): r for r in csv.DictReader(f)}
            # m2: up (loser) peaked at mid 0.92
            self.assertEqual((lp[("ALL", "90")]["rounds"], lp[("ALL", "93")]["rounds"]), ("1", "0"))
            for fn in ("README.md", "README.zh-CN.md", "charts/calibration.svg", "charts/weekly.svg"):
                self.assertTrue(os.path.getsize(os.path.join(out, fn)) > 0, fn)
            with open(os.path.join(out, "README.md"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("predict-fun-reversal-stats", text)
            self.assertIn("a book with no ask is skipped rather than priced as 1.0", text)
            with open(os.path.join(out, "README.zh-CN.md"), encoding="utf-8") as f:
                self.assertIn("没有卖单的盘口直接跳过，不按 1.0 算", f.read())
        finally:
            shutil.rmtree(out)

    def test_rounds_file_is_byte_stable(self):
        out = tempfile.mkdtemp()
        try:
            p = os.path.join(out, "a.csv.gz")
            q = os.path.join(out, "b.csv.gz")
            for path in (p, q):
                cli.main(["extract", "--venue", "polymarket", "--data", self.root, "--day", DAY, "--out", out])
                os.replace(os.path.join(out, f"{DAY}.csv.gz"), path)
            with open(p, "rb") as f1, open(q, "rb") as f2:
                self.assertEqual(f1.read(), f2.read())
        finally:
            shutil.rmtree(out)


class PredictTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        base = os.path.join(self.root, "data", "predict-fun")
        mk = lambda mid, start, sp, ep, asset="btc", lab="5m": {  # noqa: E731
            "category_slug": f"{asset}-updown-5m-{start}", "asset": asset, "interval_label": lab, "market_id": mid,
            "start_sec": start, "end_sec": start + 300, "start_price": sp, "end_price": ep, "status": "OPEN"}
        gz(f"{base}/markets/predict-markets-{DAY}.jsonl.gz", [
            mk(1, D0, "100", "101"),          # up
            mk(2, D0 + 300, "100", "99.5"),   # down
            mk(3, D0 + 600, "100", "100.0"),  # push
            mk(4, D0 + 900, "100", None),     # no outcome yet
            {**mk(5, D0, "1", "2"), "end_sec": D0 + 3600, "interval_label": "hourly"},
        ])
        t = lambda s, off: (s * 1000) + off  # noqa: E731
        gz(f"{base}/orderbook/BTC-5M/BTC-5M-predict-orderbook-{DAY}.jsonl.gz", [
            # market 1: up bid 0.94 / ask 0.96 -> up mid 0.95
            {"market_id": 1, "update_ts_ms": t(D0, 1000), "payload": {"bids": [[0.94, 10], [0.5, 1]], "asks": [[0.96, 5], [0.99, 1]]}},
            # market 2: up bid 0.01 / ask 0.03 -> down mid 0.98, down bid 0.97
            {"market_id": 2, "update_ts_ms": t(D0 + 300, 2000), "payload": {"bids": [[0.01, 10]], "asks": [[0.03, 5], [0.2, 0]]}},
            # market 3: up mid 0.93 (push -> excluded from stats)
            {"market_id": 3, "update_ts_ms": t(D0 + 600, 2000), "payload": {"bids": [[0.92, 1]], "asks": [[0.94, 1]]}},
            # market 1 again, after the window closed
            {"market_id": 1, "update_ts_ms": t(D0, 300_000), "payload": {"bids": [[0.001, 1]], "asks": [[0.002, 1]]}},
        ])

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_rounds(self):
        rows = {r["slug"]: r for r in predict.extract(self.root, DAY, D0, NEXT)}
        self.assertEqual(len(rows), 4)                                  # hourly market excluded
        r1 = rows[f"btc-updown-5m-{D0}"]
        r2 = rows[f"btc-updown-5m-{D0 + 300}"]
        r3 = rows[f"btc-updown-5m-{D0 + 600}"]
        r4 = rows[f"btc-updown-5m-{D0 + 900}"]
        self.assertEqual((r1["outcome"], r1["mid_95_side"], r1["mid_98_side"]), ("up", "up", ""))
        self.assertEqual(r1["bid_93_px"], "0.94")
        self.assertEqual((r2["outcome"], r2["mid_98_side"], r2["mid_98_px"]), ("down", "down", "0.98"))
        self.assertEqual((r2["bid_95_side"], r2["bid_95_px"], r2["bid_98_side"]), ("down", "0.97", ""))
        self.assertEqual((r3["outcome"], r4["outcome"], r4["samples"]), ("flat", "unknown", 0))
        self.assertNotIn("trade_90_side", r1)

    def test_report_excludes_push_and_unknown(self):
        rows = predict.extract(self.root, DAY, D0, NEXT)
        for r in rows:
            r["date"] = report.day_of(r["start_sec"])
            for k, v in list(r.items()):
                r[k] = "" if v is None else str(v)
        t = report.summarise(rows)
        s = {(r[0], r[1]): r for r in t["summary"][1]}
        h = t["summary"][0]
        x = dict(zip(h, s[("ALL", "90")]))
        self.assertEqual((x["settled_rounds"], x["triggered"], x["reversed"]), (2, 2, 0))
        q = {(r[0], r[1]): r for r in t["data_quality"][1]}
        self.assertEqual(q[(DAY, "BTC")][2:6], [4, 2, 1, 1])


class KalshiTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        base = os.path.join(self.root, "data", "kalshi")
        mk = lambda name, start, result, series="KXBTC15M", length=900: {  # noqa: E731
            "ticker": f"{series}-{name}", "series_ticker": series, "open_ms": start * 1000,
            "close_ms": (start + length) * 1000, "status": "finalized" if result else "active", "result": result}
        gz(f"{base}/markets/kalshi-markets-{DAY}.jsonl.gz", [
            mk("Z", D0 - 900, "yes"),                    # opened the day before: excluded
            mk("A", D0, "yes"),
            mk("B", D0 + 900, "no"),
            mk("C", D0 + 1800, ""),                      # no result yet
            mk("H", D0, "yes", "KXBTCD", 3600),          # hourly: excluded
            mk("A", D0, "yes", "KXETH15M"),              # no ETH order book under root: asset skipped
        ])
        gz(f"{base}/markets/kalshi-markets-{NEXT}.jsonl.gz", [mk("E", D0 + 86400 - 900, "yes")])
        snap = lambda t, recv, yes, no: {"ticker": f"KXBTC15M-{t}", "type": "snapshot", "seq": 1, "ts_ms": None, "recv_ms": recv,  # noqa: E731
                                         "payload": {"msg": {"yes_dollars_fp": yes, "no_dollars_fp": no}}}
        delta = lambda t, ts, side, px, d: {"ticker": f"KXBTC15M-{t}", "type": "delta", "seq": 2, "ts_ms": ts, "recv_ms": ts + 9,  # noqa: E731
                                            "payload": {"msg": {"price_dollars": px, "delta_fp": d, "side": side}}}
        ms = lambda s, off=0: s * 1000 + off  # noqa: E731
        # A opens at 00:00: its snapshot is in the file of the day before
        gz(f"{base}/orderbook/KXBTC15M/KXBTC15M-kalshi-orderbook-{PREV}.jsonl.gz", [
            snap("A", ms(D0 - 60), [["0.9000", "10.00"]], [["0.0500", "5.00"]]),
            snap("Q", ms(D0 - 60), [["0.9900", "1.00"]], []),                 # not a market of the day
        ], compact=True)
        gz(f"{base}/orderbook/KXBTC15M/KXBTC15M-kalshi-orderbook-{DAY}.jsonl.gz", [
            # A: yes bid 0.90, no bid 0.06 -> yes ask 0.94 -> up mid 0.92
            delta("A", ms(D0, 1000), "no", "0.0600", "3.00"),
            # A: yes bid 0.93 -> up mid 0.935
            delta("A", ms(D0, 2000), "yes", "0.9300", "1.00"),
            # A: 0.93 pulled -> top back to 0.90 (mid 0.92); then 0.90 pulled -> no yes bid, no mid
            delta("A", ms(D0, 3000), "yes", "0.9300", "-1.00"),
            delta("A", ms(D0, 4000), "yes", "0.9000", "-10.00"),
            # B: snapshot and a change before it opens -> nothing recorded yet
            snap("B", ms(D0 + 800), [], [["0.9700", "2.00"]]),
            delta("B", ms(D0 + 850), "yes", "0.0100", "5.00"),
            # B: first event in the window, not at the top: the standing top is recorded now.
            # yes bid 0.01, no bid 0.97 -> yes ask 0.03 -> up mid 0.02, down mid 0.98
            delta("B", ms(D0 + 905), "no", "0.5000", "1.00"),
            # B: after the close
            delta("B", ms(D0 + 1800), "no", "0.9990", "1.00"),
            # C: changes without a snapshot are never priced
            delta("C", ms(D0 + 1801), "yes", "0.9900", "1.00"),
        ], compact=True)
        trade = lambda t, ts, yes, no: {"trade_id": "x", "ticker": f"KXBTC15M-{t}", "created_ms": ts, "yes_price": yes, "no_price": no}  # noqa: E731
        gz(f"{base}/trades/KXBTC15M/KXBTC15M-kalshi-trades-{DAY}.jsonl.gz", [
            trade("B", ms(D0 + 910), "0.0100", "0.9900"),
            trade("B", ms(D0 + 899), "0.0010", "0.9990"),     # before the open
            trade("A", ms(D0, 500), "0.9100", "0.0900"),
        ])

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_rounds(self):
        rows = {r["slug"]: r for r in kalshi.extract(self.root, DAY, D0, NEXT, prev_day=PREV)}
        self.assertEqual(sorted(rows), [f"KXBTC15M-{x}" for x in "ABCE"])
        a, b, c, e = (rows[f"KXBTC15M-{x}"] for x in "ABCE")
        self.assertEqual((a["asset"], a["start_sec"], a["end_sec"], a["outcome"]), ("BTC", D0, D0 + 900, "up"))
        self.assertEqual((a["mid_90_side"], a["mid_90_ts_ms"], a["mid_90_px"]), ("up", D0 * 1000 + 1000, "0.92"))
        self.assertEqual((a["mid_93_side"], a["mid_93_ts_ms"], a["mid_93_px"], a["mid_95_side"]), ("up", D0 * 1000 + 2000, "0.935", ""))
        self.assertEqual((a["bid_90_px"], a["bid_93_px"], a["bid_95_side"]), ("0.9", "0.93", ""))
        self.assertEqual((a["samples"], a["peak_up"], a["peak_down"]), (6, "0.935", "0.08"))
        self.assertEqual((a["trade_90_side"], a["trade_90_ts_ms"], a["trade_90_px"]), ("up", D0 * 1000 + 500, "0.91"))
        self.assertEqual((b["outcome"], b["mid_98_side"], b["mid_98_ts_ms"], b["mid_98_px"]), ("down", "down", (D0 + 905) * 1000, "0.98"))
        self.assertEqual((b["bid_95_side"], b["bid_95_px"], b["bid_98_side"], b["samples"]), ("down", "0.97", "", 2))
        self.assertEqual((b["trade_99_side"], b["trade_99_ts_ms"], b["trade_99_px"]), ("down", (D0 + 910) * 1000, "0.99"))
        self.assertEqual((c["outcome"], c["samples"], c["bid_99_side"]), ("unknown", 0, ""))
        self.assertEqual((e["outcome"], e["samples"]), ("up", 0))

    def test_without_the_day_before_a_midnight_market_has_no_quotes(self):
        rows = {r["slug"]: r for r in kalshi.extract(self.root, DAY, D0, NEXT)}
        a = rows["KXBTC15M-A"]
        self.assertEqual((a["samples"], a["mid_90_side"], a["bid_90_side"], a["trade_90_side"]), (0, "", "", "up"))
        self.assertEqual(rows["KXBTC15M-B"]["mid_98_px"], "0.98")

    def test_a_repeated_snapshot_is_not_a_new_quote_and_time_never_runs_back(self):
        base = os.path.join(self.root, "data", "kalshi")
        row = lambda typ, ts, recv, msg: {"ticker": "KXBTC15M-B", "type": typ, "seq": 1, "ts_ms": ts, "recv_ms": recv, "payload": {"msg": msg}}  # noqa: E731
        top = {"yes_dollars_fp": [["0.9400", "1.00"]], "no_dollars_fp": [["0.0400", "1.00"]]}   # up mid 0.95
        o = (D0 + 900) * 1000
        gz(f"{base}/orderbook/KXBTC15M/KXBTC15M-kalshi-orderbook-{DAY}.jsonl.gz", [
            row("snapshot", None, o + 1100, top),
            # same top, more depth: replaces the book, records nothing
            row("snapshot", None, o + 1200, {**top, "yes_dollars_fp": [["0.9400", "1.00"], ["0.5000", "9.00"]]}),
            # the venue's time is earlier than the receipt of the snapshot it changes
            row("delta", o + 1150, o + 1300, {"price_dollars": "0.9700", "delta_fp": "1.00", "side": "yes"}),
        ], compact=True)
        b = {r["slug"]: r for r in kalshi.extract(self.root, DAY, D0, NEXT, prev_day=PREV)}["KXBTC15M-B"]
        self.assertEqual((b["samples"], b["mid_95_ts_ms"], b["mid_95_px"]), (4, o + 1100, "0.95"))
        self.assertEqual((b["bid_95_ts_ms"], b["bid_95_px"]), (o + 1200, "0.97"))

    def test_report_refuses_rounds_of_another_venue(self):
        out = tempfile.mkdtemp()
        try:
            cli.main(["extract", "--venue", "kalshi", "--data", self.root, "--day", DAY, "--out", os.path.join(out, "rounds")])
            with self.assertRaises(SystemExit) as e:
                cli.main(["report", "--venue", "polymarket", "--rounds", os.path.join(out, "rounds"), "--out", out])
            self.assertIn("holds kalshi rounds", str(e.exception))
            cli.main(["report", "--venue", "kalshi", "--rounds", os.path.join(out, "rounds"), "--out", out])
            self.assertIn("Kalshi 15-minute", open(os.path.join(out, "README.md"), encoding="utf-8").read())
        finally:
            shutil.rmtree(out)

    def test_per_asset_extracts_merge_into_the_same_day_file(self):
        base = os.path.join(self.root, "data", "kalshi")
        gz(f"{base}/orderbook/KXETH15M/KXETH15M-kalshi-orderbook-{DAY}.jsonl.gz", [], compact=True)
        out = tempfile.mkdtemp()
        try:
            run = lambda *x: cli.main(["extract", "--venue", "kalshi", "--data", self.root, "--day", DAY, *x])  # noqa: E731
            run("--out", os.path.join(out, "whole"))
            run("--assets", "BTC", "--out", os.path.join(out, "btc"))
            run("--assets", "eth", "--out", os.path.join(out, "eth"))
            parts = [os.path.join(out, a, f"{DAY}.csv.gz") for a in ("eth", "btc")]
            self.assertEqual({r["asset"] for r in read_rounds(parts[0])}, {"ETH"})
            cli.main(["merge", "--venue", "kalshi", "--day", DAY, "--out", os.path.join(out, "merged"), *parts])
            with open(os.path.join(out, "whole", f"{DAY}.csv.gz"), "rb") as a, open(os.path.join(out, "merged", f"{DAY}.csv.gz"), "rb") as b:
                self.assertEqual(a.read(), b.read())
            with self.assertRaises(SystemExit):                     # the same asset twice
                cli.main(["merge", "--venue", "kalshi", "--day", DAY, "--out", os.path.join(out, "x"), parts[1], parts[1]])
            with self.assertRaises(SystemExit):                     # rounds of another day
                cli.main(["merge", "--venue", "kalshi", "--day", NEXT, "--out", os.path.join(out, "x"), *parts])
            with self.assertRaises(SystemExit):                     # not an asset of the venue
                run("--assets", "BTC,NEAR", "--out", os.path.join(out, "x"))
            run("--assets", " btc, BTC", "--out", os.path.join(out, "dup"))
            self.assertEqual(len(read_rounds(os.path.join(out, "dup", f"{DAY}.csv.gz"))), len(read_rounds(parts[1])))
            shutil.rmtree(os.path.join(out, "dup"))
            with self.assertRaises(SystemExit):                     # another venue's rounds
                cli.main(["merge", "--venue", "polymarket", "--day", DAY, "--out", os.path.join(out, "x"), parts[1]])
            self.assertFalse(os.path.exists(os.path.join(out, "x")))
        finally:
            shutil.rmtree(out)

    def test_a_day_without_rounds_is_an_error(self):
        out = tempfile.mkdtemp()
        try:
            with self.assertRaises(SystemExit) as e:
                cli.main(["extract", "--venue", "kalshi", "--data", self.root, "--day", "2026-11-20", "--out", out])
            self.assertIn("no rounds for 2026-11-20", str(e.exception))
            self.assertEqual(os.listdir(out), [])
        finally:
            shutil.rmtree(out)

    def test_report_uses_15_minute_buckets(self):
        rows = kalshi.extract(self.root, DAY, D0, NEXT, prev_day=PREV)
        for r in rows:
            r["date"] = report.day_of(r["start_sec"])
            for k, v in list(r.items()):
                r[k] = "" if v is None else str(v)
        t = report.summarise(rows, kalshi.ROUND_SEC)
        h, rr = t["by_seconds_to_close"]
        got = {(r[0], r[1], r[2]): r[3] for r in rr}
        self.assertEqual((got[("BTC", "90", "600-900")], got[("BTC", "90", "120-300")]), (2, 0))
        s = {(r[0], r[1]): dict(zip(t["summary"][0], r)) for r in t["summary"][1]}
        self.assertEqual((s[("ALL", "90")]["settled_rounds"], s[("ALL", "90")]["triggered"], s[("ALL", "90")]["reversed"]), (3, 2, 0))


class ReportMathTest(unittest.TestCase):
    def test_longer_markets_extend_the_buckets(self):
        self.assertEqual(report.stc_buckets(300), report.STC_BUCKETS)
        b = report.stc_buckets(900)
        self.assertEqual(b[-2:], ((300, 600), (600, 900)))
        self.assertEqual((report.stc_bucket(900, b), report.stc_bucket(300, b), report.stc_bucket(299.9, b)), ("600-900", "300-600", "120-300"))
        self.assertIsNone(report.stc_bucket(900.5, b))

    def test_seconds_to_close_buckets_cover_the_whole_window(self):
        self.assertEqual(report.stc_bucket(300), "120-300")   # trigger at the open
        self.assertEqual(report.stc_bucket(120), "120-300")
        self.assertEqual(report.stc_bucket(0.001), "0-15")
        self.assertEqual(report.stc_bucket(0), "0-15")
        self.assertIsNone(report.stc_bucket(300.5))

    def test_breakdowns_add_up_to_the_summary(self):
        def rnd(start, outcome, side, off_ms, px):
            r = {"venue": "polymarket", "asset": "BTC", "slug": str(start), "start_sec": str(start),
                 "end_sec": str(start + 300), "outcome": outcome, "samples": "3", "peak_up": "", "peak_down": "",
                 "date": report.day_of(start)}
            for t in (0.9, 0.93, 0.95, 0.98, 0.99):
                k = f"mid_{tkey(t)}"
                hit = px >= t
                r[f"{k}_side"] = side if hit else ""
                r[f"{k}_ts_ms"] = str(start * 1000 + off_ms) if hit else ""
                r[f"{k}_px"] = str(px) if hit else ""
            return r
        rows = [rnd(D0, "up", "up", 0, 0.99),            # at the open: 300 s left
                rnd(D0 + 300, "down", "up", 299_000, 0.95),
                rnd(D0 + 86400 * 8, "up", "down", 100_000, 0.93)]
        t = report.summarise(iter(rows))                 # a one-shot iterator is enough
        h, srows = t["summary"]
        summ = {(r[0], r[1]): dict(zip(h, r)) for r in srows}
        for name, key in (("by_seconds_to_close", 2), ("by_hour_utc", 2), ("daily", None), ("weekly", None), ("monthly", None)):
            hh, rr = t[name]
            c = {k: i for i, k in enumerate(hh)}
            for (asset, th), s in summ.items():
                got = [r for r in rr if r[c["asset"]] == asset and r[c["threshold_pct"]] == th]
                self.assertEqual(sum(int(r[c["triggered"]]) for r in got), s["triggered"], (name, asset, th))
                self.assertEqual(sum(int(r[c["reversed"]]) for r in got), s["reversed"], (name, asset, th))
        self.assertEqual(summ[("ALL", "90")]["triggered"], 3)
        self.assertEqual(summ[("ALL", "90")]["reversed"], 2)
        self.assertEqual(t["meta"]["days"], 2)

    def test_wilson(self):
        lo, hi = report.wilson(2062, 20869)   # matches the reference spreadsheet's 9.483 / 10.293
        self.assertEqual((round(100 * lo, 3), round(100 * hi, 3)), (9.483, 10.293))
        self.assertEqual(report.wilson(0, 0), (None, None))

    def test_archive_path(self):
        f = {"name": "BTC-5m-best_bid_ask-2026-11-09.jsonl.gz", "dataset": "best_bid_ask", "asset": "BTC", "interval": "5m"}
        self.assertEqual(cli.archive_path("polymarket", f), "data/polymarket/daily/best_bid_ask/BTC-5m/" + f["name"])
        self.assertIsNone(cli.archive_path("polymarket", {**f, "interval": "15m"}))
        self.assertIsNone(cli.archive_path("polymarket", {**f, "dataset": "book"}))
        g = {"name": "ETH-5M-predict-orderbook-2026-11-09.jsonl.gz", "dataset": "orderbook", "asset": "ETH", "interval": "5m"}
        self.assertEqual(cli.archive_path("predict", g), "data/predict-fun/orderbook/ETH-5M/" + g["name"])
        self.assertEqual(cli.archive_path("predict", {"name": "predict-markets-2026-11-09.jsonl.gz", "dataset": "markets"}),
                         "data/predict-fun/markets/predict-markets-2026-11-09.jsonl.gz")
        k = {"name": "KXBTC15M-kalshi-orderbook-2026-12-13.jsonl.gz", "dataset": "orderbook", "asset": "BTC", "interval": "15m"}
        self.assertEqual(cli.archive_path("kalshi", k), "data/kalshi/orderbook/KXBTC15M/" + k["name"])
        self.assertEqual(cli.archive_path("kalshi", {"name": "KXBTC15M-kalshi-trades-2026-12-13.jsonl.gz", "dataset": "trades"}),
                         "data/kalshi/trades/KXBTC15M/KXBTC15M-kalshi-trades-2026-12-13.jsonl.gz")
        self.assertEqual(cli.archive_path("kalshi", {"name": "kalshi-markets-2026-12-13.jsonl.gz", "dataset": "markets"}),
                         "data/kalshi/markets/kalshi-markets-2026-12-13.jsonl.gz")
        self.assertIsNone(cli.archive_path("kalshi", {**k, "name": "KXBTCD-kalshi-orderbook-2026-12-13.jsonl.gz"}))
        self.assertIsNone(cli.archive_path("kalshi", {"name": "BRTI-kalshi-index-2026-12-13.jsonl.gz", "dataset": "index"}))


if __name__ == "__main__":
    unittest.main()
