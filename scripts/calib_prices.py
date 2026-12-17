"""Calibration study, step 2: price each sampled settled market at fixed horizons before close.

Sample: settled in-scope markets that traded (volume >= MIN_VOL), lived >= 2 days, capped at
PER_SERIES random markets per series so no single recurring series dominates.
For each, pull daily candlesticks and record the YES price at 30d / 7d / 1d before close:
  - that day's mean trade price if it traded, else bid/ask midpoint if spread <= 10c.
Also records the price at 50% of the market's life. Resumable.

Output: data/calib/priced.jsonl
"""
import json, random, re, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kalshi_http import KalshiError, get  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "calib"
B = "https://api.elections.kalshi.com/trade-api/v2"
MIN_VOL, PER_SERIES, HORIZONS = 200, 30, {"h30": 30, "h7": 7, "h1": 1}
lock = threading.Lock()
CUTOFF = datetime.fromisoformat("2026-10-16T00:00:00+00:00").timestamp()  # /historical/cutoff



def f(x):
    try: return float(x)
    except Exception: return None


def ts(s):  # tolerant of any fractional-second length (py3.9 fromisoformat is strict)
    s = re.sub(r"\.\d+", "", s.replace("Z", "+00:00"))
    return datetime.fromisoformat(s).timestamp()


def pv(d, k):  # new format "close_dollars", archive format "close"
    if not d: return None
    v = d.get(k + "_dollars", d.get(k))
    return f(v)


def day_price(c):
    vol = f(c.get("volume_fp", c.get("volume"))) or 0
    pr = c.get("price") or {}
    if vol > 0 and pv(pr, "mean") is not None:
        return pv(pr, "mean"), vol
    b, a = pv(c.get("yes_bid"), "close"), pv(c.get("yes_ask"), "close")
    if b is not None and a is not None and 0 < a < 1 and a - b <= 0.10:
        return (a + b) / 2, vol
    return None, vol


def price(m):
    t0, t1 = ts(m["open_time"]), ts(m["close_time"])
    q = f"start_ts={int(t0)}&end_ts={int(t1) + 86400}&period_interval=1440"
    live = f"{B}/series/{m['series']}/markets/{m['ticker']}/candlesticks?{q}"
    hist = f"{B}/historical/markets/{m['ticker']}/candlesticks?{q}"
    first, second = (hist, live) if t1 < CUTOFF else (live, hist)  # archive holds markets settled before cutoff
    r = get(first)
    if not r or not r.get("candlesticks"):
        r = get(second)
    cs = (r or {}).get("candlesticks") or []
    days = [(c["end_period_ts"],) + day_price(c) for c in cs]
    out = dict(m)
    life = t1 - t0
    targets = {k: t1 - h * 86400 for k, h in HORIZONS.items()}
    targets["mid"] = t0 + life / 2
    for k, tgt in targets.items():
        if tgt < t0 + 86400 * 0.5:  # market didn't exist that early
            continue
        best = None
        for e, p, v in days:
            if p is None or e > tgt + 43200:
                continue
            if tgt - e <= 3 * 86400:  # within 3 days before target
                best = (e, p, v)
        if best:
            out[k], out[k + "_vol"] = round(best[1], 4), best[2]
    return out


def safe_price(m):
    try:
        return price(m)
    except KalshiError:
        return None  # not written, so a rerun retries it


def main():
    rows = [json.loads(l) for l in (OUT / "settled.jsonl").open()]
    by = {}
    rows = list({m["ticker"]: m for m in rows}.values())  # dedupe (collector may re-write on resume)
    for m in rows:
        vol = f(m.get("volume_fp", m.get("volume"))) or 0
        if vol < MIN_VOL or ts(m["close_time"]) - ts(m["open_time"]) < 2 * 86400:
            continue
        by.setdefault(m["series"], []).append(m)
    sample = []
    for s, ms in by.items():
        ms.sort(key=lambda m: m["ticker"])
        random.Random(s).shuffle(ms)  # deterministic per series, so resumed runs pick the same sample
        sample += ms[:PER_SERIES]
    pf = OUT / "priced.jsonl"
    done = {json.loads(l)["ticker"] for l in pf.open()} if pf.exists() else set()
    todo = [m for m in sample if m["ticker"] not in done]
    print(f"{len(rows)} settled, {len(sample)} sampled from {len(by)} series, {len(todo)} to price", flush=True)
    n = 0
    with ThreadPoolExecutor(12) as ex, pf.open("a") as fh:
        for d in ex.map(safe_price, todo):
            if d is None:
                continue
            with lock:
                fh.write(json.dumps(d) + "\n")
            n += 1
            if n % 1000 == 0:
                print(n, flush=True); fh.flush()
    print("done", n, flush=True)


if __name__ == "__main__":
    main()
