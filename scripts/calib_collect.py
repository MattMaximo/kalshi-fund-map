"""Calibration study, step 1: collect settled markets for in-scope series.

For every series in data/series_raw.json that passes the fund scope (same rules as the map),
pull settled markets from both the archive (/historical/markets) and the recent window
(/markets?status=settled). Capped at MAX_PER_SERIES newest markets per series so daily
ladders (crypto, weather, FX) don't swamp the sample. Resumable.

Output: data/calib/settled.jsonl (one compact row per market) + done_series.txt
"""
import json, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from kalshi_taxonomy import classify, scope  # noqa: E402
from kalshi_http import KalshiError, get  # noqa: E402

OUT = ROOT / "data" / "calib"; OUT.mkdir(parents=True, exist_ok=True)
B = "https://api.elections.kalshi.com/trade-api/v2"
MAX_PER_SERIES = 600
KEEP = ["ticker", "event_ticker", "result", "open_time", "close_time", "volume_fp", "volume",
        "last_price_dollars", "yes_sub_title", "title", "strike_type"]
lock = threading.Lock()



def pull(series):
    st = series["ticker"]; rows = []
    for base in (f"{B}/markets?series_ticker={st}&status=settled&limit=1000",
                 f"{B}/historical/markets?series_ticker={st}&limit=1000"):
        cur = ""
        while len(rows) < MAX_PER_SERIES:
            r = get(base + (f"&cursor={cur}" if cur else "")) or {}
            ms = r.get("markets") or []
            for m in ms:
                if m.get("mve_collection_ticker") or m.get("result") not in ("yes", "no"):
                    continue
                d = {k: m.get(k) for k in KEEP if m.get(k) is not None}
                d.update(series=st, cat=series["_cat"], bucket=series["_bucket"], sub=series["_sub"],
                         freq=series.get("frequency"))
                rows.append(d)
            cur = r.get("cursor") or ""
            if not cur or not ms:
                break
    rows = rows[:MAX_PER_SERIES]
    with lock:
        with (OUT / "settled.jsonl").open("a") as fh:
            for d in rows:
                fh.write(json.dumps(d) + "\n")
        with (OUT / "done_series.txt").open("a") as fh:
            fh.write(st + "\n")
    return len(rows)


def safe_pull(s):
    try:
        return pull(s)
    except KalshiError:
        print("failed (will retry on next run):", s["ticker"], flush=True)
        return 0


def main():
    series = json.loads((ROOT / "data" / "series_raw.json").read_text())
    done = set((OUT / "done_series.txt").read_text().split()) if (OUT / "done_series.txt").exists() else set()
    todo = []
    for s in series:
        cat = s.get("category") or ""
        text = f"{s.get('title') or ''} | {s.get('title') or ''} | {'; '.join(s.get('tags') or [])}"
        if scope(cat, text, s["ticker"]) != "in":
            continue
        s["_bucket"], s["_sub"] = classify(cat, text)
        s["_cat"] = cat
        if s["ticker"] not in done:
            todo.append(s)
    print(f"{len(todo)} in-scope series to pull ({len(done)} already done)", flush=True)
    n = tot = 0
    with ThreadPoolExecutor(16) as ex:
        for k in ex.map(safe_pull, todo):
            n += 1; tot += k
            if n % 250 == 0:
                print(f"{n}/{len(todo)} series, {tot} markets", flush=True)
    print("done", n, tot, flush=True)


if __name__ == "__main__":
    main()
