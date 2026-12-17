"""Calibration study, step 3: analyze priced settled markets.

Reads data/calib/priced.jsonl, writes data/calib/summary.json and site/calibration.html.

Method
- Calibration: bin each market's YES price at a horizon (30d / 7d / 1d before close, and
  halfway through its life), compare average price with how often YES actually won.
- Uncertainty: outcomes inside one event are correlated (one winner per field), so standard
  errors are clustered by event: SE = sqrt(sum_event (sum_i (y_i - p_i))^2) / n.
- Backtests: simple rules ("buy NO on YES < 10c at 7d") using the recorded day price,
  minus Kalshi's taker fee (ceil(7% * p * (1-p))) and 1c assumed slippage. Return is per
  dollar risked. Prices are daily mean trades / mids, not live asks, so treat as optimistic.
"""
import json, math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CAL = ROOT / "data" / "calib"
BINS = [0, .05, .10, .20, .30, .40, .50, .60, .70, .80, .90, .95, 1.0001]
HZ = {"h30": "30 days before close", "h7": "7 days before close", "h1": "1 day before close", "mid": "Halfway through life"}
SLIP = 0.01


def fee(p): return math.ceil(0.07 * p * (1 - p) * 100) / 100


def bin_of(p):
    for lo, hi in zip(BINS, BINS[1:]):
        if lo <= p < hi:
            return f"{int(lo*100)}–{int(min(hi,1)*100)}¢"


def stats(items):
    """items: list of (p, y, event). Returns n, events, mean p, win rate, gap, clustered se."""
    n = len(items)
    if not n:
        return None
    mp = sum(p for p, _, _ in items) / n; wr = sum(y for _, y, _ in items) / n
    ev = defaultdict(float)
    for p, y, e in items:
        ev[e] += y - p
    se = math.sqrt(sum(v * v for v in ev.values())) / n
    return dict(n=n, events=len(ev), price=round(mp, 4), won=round(wr, 4), gap=round(wr - mp, 4), se=round(se, 4))


def curve(rows, hz, flt=lambda r: True):
    b = defaultdict(list)
    for r in rows:
        p = r.get(hz)
        if p is None or not flt(r):
            continue
        b[bin_of(p)].append((p, 1 if r["result"] == "yes" else 0, r["event_ticker"]))
    order = [bin_of((lo + hi) / 2) for lo, hi in zip(BINS, BINS[1:])]
    return [dict(bin=k, **stats(b[k])) for k in order if b.get(k)]


def backtest(rows, hz, side, lo, hi, flt=lambda r: True):
    """Buy `side` on every market whose YES price at hz is in [lo, hi). Return per $ risked."""
    pnl = cost = 0.0; n = 0; ev = defaultdict(float); wins = 0
    for r in rows:
        p = r.get(hz)
        if p is None or not (lo <= p < hi) or not flt(r):
            continue
        y = 1 if r["result"] == "yes" else 0
        px = (p if side == "yes" else 1 - p) + SLIP
        win = y if side == "yes" else 1 - y
        f_ = fee(px)
        pnl_i = win - px - f_
        pnl += pnl_i; cost += px + f_; n += 1; wins += win; ev[r["event_ticker"]] += pnl_i
    if not n:
        return None
    se = math.sqrt(sum(v * v for v in ev.values())) / cost
    return dict(n=n, events=len(ev), win_rate=round(wins / n, 3), ret=round(pnl / cost, 4), se=round(se, 4),
                pnl_per_contract=round(pnl / n, 4))


def main():
    rows = [json.loads(l) for l in (CAL / "priced.jsonl").open()]
    rows = list({r["ticker"]: r for r in rows}.values())
    rows = [r for r in rows if r.get("bucket") and r["result"] in ("yes", "no")]
    out = dict(n_markets=len(rows), n_series=len({r["series"] for r in rows}),
               n_events=len({r["event_ticker"] for r in rows}),
               date_range=[min(r["close_time"] for r in rows)[:10], max(r["close_time"] for r in rows)[:10]],
               horizons={}, by_bucket={}, by_sub={}, backtests=[], by_year={})
    for hz in HZ:
        out["horizons"][hz] = dict(label=HZ[hz], n=sum(1 for r in rows if r.get(hz) is not None), curve=curve(rows, hz))
    buckets = sorted({r["bucket"] for r in rows})
    for b in buckets:
        sel = lambda r, b=b: r["bucket"] == b
        out["by_bucket"][b] = {hz: curve(rows, hz, sel) for hz in ("h7", "h30")}
    # longshot / favorite gap by bucket and subcategory at 7d
    def zone(flt, hz, lo, hi):
        items = [(r[hz], 1 if r["result"] == "yes" else 0, r["event_ticker"]) for r in rows
                 if r.get(hz) is not None and lo <= r[hz] < hi and flt(r)]
        return stats(items)
    for key, field in (("by_bucket_zone", "bucket"), ("by_sub", "sub")):
        res = {}
        for v in sorted({r[field] for r in rows}):
            flt = lambda r, v=v, field=field: r[field] == v
            res[v] = {z: zone(flt, hz, lo, hi) for z, hz, lo, hi in
                      (("long7", "h7", 0, .15), ("fav7", "h7", .85, 1.01), ("long30", "h30", 0, .15), ("fav30", "h30", .85, 1.01))}
        out[key] = res
    # year split for stability
    for yr in sorted({r["close_time"][:4] for r in rows}):
        flt = lambda r, yr=yr: r["close_time"][:4] == yr
        out["by_year"][yr] = {z: zone(flt, "h7", lo, hi) for z, lo, hi in (("long", 0, .15), ("fav", .85, 1.01))}
    tests = [("Buy NO on longshots (YES < 10¢)", "no", 0, .10), ("Buy NO on longshots (YES 10–20¢)", "no", .10, .20),
             ("Buy YES on favorites (YES 80–90¢)", "yes", .80, .90), ("Buy YES on favorites (YES ≥ 90¢)", "yes", .90, .99),
             ("Buy YES on coin flips (40–60¢)", "yes", .40, .60), ("Buy NO on coin flips (40–60¢)", "no", .40, .60)]
    scopes = [("All in-scope", lambda r: True)] + [(b, (lambda r, b=b: r["bucket"] == b)) for b in buckets]
    for hz in ("h30", "h7", "h1"):
        for name, side, lo, hi in tests:
            for sname, flt in scopes:
                bt = backtest(rows, hz, side, lo, hi, flt)
                if bt and bt["n"] >= 30:
                    out["backtests"].append(dict(rule=name, hz=hz, scope=sname, **bt))
    (CAL / "summary.json").write_text(json.dumps(out, indent=1))
    tpl = (ROOT / "templates" / "calibration.html").read_text()
    blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    (ROOT / "site").mkdir(exist_ok=True)
    (ROOT / "site" / "calibration.html").write_text(tpl.replace("__DATA__", blob))
    print(f"{len(rows)} markets, {out['n_series']} series, {out['n_events']} events -> site/calibration.html")


if __name__ == "__main__":
    main()
