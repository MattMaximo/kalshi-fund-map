"""Build site/index.html from data/kalshi_in_scope.csv + data/open_events_raw.json.

Run scripts/kalshi_taxonomy.py first (serve.py does both).
"""
import csv, json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA, SITE = ROOT / "data", ROOT / "site"
MEDIA_SUB = "Media & entertainment commercial performance (units, streams, charts, views, attendance, release timing)"


def f(x):
    try: return float(x or 0)
    except Exception: return 0.0


def main():
    rows = list(csv.DictReader((DATA / "kalshi_in_scope.csv").open()))
    events = json.loads((DATA / "open_events_raw.json").read_text())
    best = {}
    for e in events:
        oi = sum(f(m.get("open_interest_fp")) for m in e.get("markets") or [])
        s = e["series_ticker"]
        if s not in best or oi > best[s][0]:
            best[s] = (oi, e)
    out = []
    for r in rows:
        e = best.get(r["series"], (0, None))[1]
        title, outcomes = r["example_event"], []
        if e:
            title = e["title"]
            ms = sorted(e.get("markets") or [], key=lambda m: -(f(m.get("last_price_dollars")) or f(m.get("yes_bid_dollars"))))
            for m in ms[:3]:
                p = f(m.get("last_price_dollars")) or f(m.get("yes_bid_dollars"))
                outcomes.append([(m.get("yes_sub_title") or m.get("title") or "")[:60], round(p * 100)])
        b, sc = r["fund_bucket"], r["fund_subcategory"]
        if b == "Entertainment & culture":  # in-scope leftovers are commercial/creator-economy items
            b, sc = "Company & industry", MEDIA_SUB
        if b == "Company & industry" and sc.startswith("Weather"):
            b = "Science, health & climate"
        out.append(dict(s=r["series"], t=r["series_title"], e=title, b=b, sc=sc, k=r["kalshi_category"],
                        oi=round(f(r["open_interest_usd"])), v=round(f(r["volume_24h_usd"])),
                        n=int(r["open_markets"]), o=outcomes, u=r["url"]))
    blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    tpl = (ROOT / "templates" / "index.html").read_text()
    SITE.mkdir(exist_ok=True)
    (SITE / "index.html").write_text(tpl.replace("__DATA__", blob))
    print(f"{len(out)} series -> {SITE / 'index.html'}")


if __name__ == "__main__":
    main()
