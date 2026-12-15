"""Build a "big movers" dashboard: Kalshi markets whose odds moved most over 24h and 7d.

Noise filters: liquid markets only (open interest, real volume during the move), tight spreads,
moves measured on bid/ask midpoints (not single last trades), markets closing within 3 days
excluded (daily crypto/weather ladders), and one row per event (its biggest mover).

Run scripts/kalshi_taxonomy.py --refresh first. Writes site/movers.html.
"""
import csv, json, time, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA, SITE = ROOT / "data", ROOT / "site"
B = "https://api.elections.kalshi.com/trade-api/v2"
MIN_OI, MAX_SPREAD, MIN_DAYS_LEFT, MIN_MOVE = 5000, 0.10, 3, 0.04
MIN_VOL_1D, MIN_VOL_7D = 250, 1000


def f(x):
    try: return float(x or 0)
    except Exception: return 0.0


def get(u):
    for i in range(5):
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            return json.loads(urllib.request.urlopen(req, timeout=30).read(), strict=False)
        except Exception:
            time.sleep(2 * (i + 1))
    return {}


def mid(b, a):
    b, a = f(b), f(a)
    if a <= 0 or a >= 1 or a - b > MAX_SPREAD + 0.05:
        return None
    return (a + b) / 2


def main():
    events = json.loads((DATA / "open_events_raw.json").read_text())
    tax = {r["series"]: r for r in csv.DictReader((DATA / "kalshi_open_series_taxonomy.csv").open())}
    now = time.time()
    cands = {}
    for e in events:
        for m in e.get("markets") or []:
            if m.get("status") != "active" or f(m.get("open_interest_fp")) < MIN_OI:
                continue
            ct = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")).timestamp()
            if ct - now < MIN_DAYS_LEFT * 86400:
                continue
            b, a = f(m.get("yes_bid_dollars")), f(m.get("yes_ask_dollars"))
            if a <= 0 or a - b > MAX_SPREAD:
                continue
            cands[m["ticker"]] = (e, m)
    tickers = list(cands)
    candles = {}
    for i in range(0, len(tickers), 100):
        chunk = tickers[i:i + 100]
        r = get(f"{B}/markets/candlesticks?market_tickers={','.join(chunk)}"
                f"&start_ts={int(now - 8.5 * 86400)}&end_ts={int(now)}&period_interval=1440")
        for mk, t in zip(r.get("markets") or [], chunk):
            candles[mk.get("market_ticker") or mk.get("ticker") or t] = mk.get("candlesticks") or []
        time.sleep(0.35)
    rows = []
    for t, (e, m) in cands.items():
        cs = candles.get(t) or []
        spark, vols = [], []
        for c in cs:
            spark.append(mid((c.get("yes_bid") or {}).get("close_dollars"), (c.get("yes_ask") or {}).get("close_dollars")))
            vols.append(f(c.get("volume_fp")))
        now_mid = (f(m["yes_bid_dollars"]) + f(m["yes_ask_dollars"])) / 2
        prev_mid = mid(m.get("previous_yes_bid_dollars"), m.get("previous_yes_ask_dollars"))
        wk_mid = next((p for p in spark[:2] if p is not None), None) if len(spark) >= 7 else None
        d1 = now_mid - prev_mid if prev_mid is not None and f(m.get("volume_24h_fp")) >= MIN_VOL_1D else None
        d7 = now_mid - wk_mid if wk_mid is not None and sum(vols) >= MIN_VOL_7D else None
        if (d1 is None or abs(d1) < MIN_MOVE) and (d7 is None or abs(d7) < MIN_MOVE):
            continue
        tx = tax.get(e["series_ticker"], {})
        label = m.get("yes_sub_title") or m.get("title") or ""
        rows.append(dict(t=t, ev=e["event_ticker"], s=e["series_ticker"], e=e["title"], o=label[:70],
                         now=round(now_mid, 3), d1=None if d1 is None else round(d1, 3),
                         d7=None if d7 is None else round(d7, 3),
                         sp=[None if p is None else round(p, 3) for p in spark] + [round(now_mid, 3)],
                         oi=round(f(m["open_interest_fp"])), v1=round(f(m["volume_24h_fp"])), v7=round(sum(vols)),
                         cat=e.get("category") or tx.get("kalshi_category", ""), b=tx.get("fund_bucket", ""),
                         sc=tx.get("fund_subcategory", ""), inn=tx.get("fund_scope") == "in",
                         close=m["close_time"][:10],
                         u=f"https://kalshi.com/markets/{e['series_ticker'].lower()}"))
    # one row per event per window: keep biggest mover, count siblings that also moved
    def collapse(key):
        best = {}
        for r in rows:
            v = r[key]
            if v is None or abs(v) < MIN_MOVE:
                continue
            k = r["ev"]
            if k not in best:
                best[k] = dict(r, sib=0)
            else:
                best[k]["sib"] += 1
                if abs(v) > abs(best[k][key]):
                    best[k] = dict(r, sib=best[k]["sib"])
        return sorted(best.values(), key=lambda r: -abs(r[key]))
    out = {"d1": collapse("d1"), "d7": collapse("d7"),
           "asof": datetime.now(timezone.utc).astimezone().strftime("%b %d, %Y %I:%M %p %Z"),
           "scanned": len(cands)}
    blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    SITE.mkdir(exist_ok=True)
    tpl = (ROOT / "templates" / "movers.html").read_text()
    (SITE / "movers.html").write_text(tpl.replace("__DATA__", blob))
    print(f"scanned {len(cands)} liquid markets -> {len(out['d1'])} 24h movers, {len(out['d7'])} 7d movers -> {SITE / 'movers.html'}")


if __name__ == "__main__":
    main()
