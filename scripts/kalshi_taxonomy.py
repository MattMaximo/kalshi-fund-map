"""Pull every open Kalshi event (public API, no auth) and map each series into a
fund-oriented taxonomy. Writes data/kalshi_open_series_taxonomy.csv and prints a summary.

Usage: python3 -I scripts/kalshi_taxonomy.py [--refresh]
"""
import csv, json, re, sys, time, urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"; DATA.mkdir(exist_ok=True)
B = "https://api.elections.kalshi.com/trade-api/v2"


def get(u):
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
    return json.loads(urllib.request.urlopen(req, timeout=30).read(), strict=False)


def paged(path, key):
    out, cur = [], None
    while True:
        u = B + path + (f"&cursor={cur}" if cur else "")
        for i in range(4):
            try:
                r = get(u); break
            except Exception:
                time.sleep(2 * (i + 1))
        else:
            raise RuntimeError(u)
        out += r.get(key) or []
        cur = r.get("cursor")
        if not cur or not r.get(key):
            return out


def f(x):
    try: return float(x or 0)
    except Exception: return 0.0


def load(refresh):
    sp, ep = DATA / "series_raw.json", DATA / "open_events_raw.json"
    if refresh or not sp.exists():
        sp.write_text(json.dumps(paged("/series?limit=1000", "series")))
    if refresh or not ep.exists():
        ep.write_text(json.dumps(paged("/events?status=open&limit=200&with_nested_markets=true", "events")))
    return json.loads(sp.read_text()), json.loads(ep.read_text())


# (bucket, sub-bucket, regex on "title | example | tags", restrict-to Kalshi categories or None)
# First match wins. Order matters: specific business angles before generic category fallbacks.
R = [
    # --- Business of sports / entertainment (the "hidden company" angle) ---
    ("Company & industry", "Business of sports (franchise sales, expansion, relocation, stadiums, CBA, media)",
     r"franchise (cost|owner)|expansion|relocat|team sale|be sold|stake sale|stadium|\bCBA\b|commissioner|sellout|attendance|brand deal|partnership deal|owning team|buys major sports|Sonics|LIV Golf (event|tournament) occur|White House|Buck and Aikman|CBS's|ESPN|Gameday Guest|F1 team from China|FIFA Leave|Real Madrid: Florentino|trophies stripped|Honey Deuce", ["Sports"]),
    ("Company & industry", "Media, streaming & gaming KPIs (Netflix, GTA VI, Spotify, YouTube, Broadway)",
     r"Netflix|GTA|Rockstar|units sold|stream|Spotify|YouTube|subscriber|Broadway|Billboard|album|song|chart|Halftime|Super Bowl|Big Game|broadcaster|HBO|video game|Disney", ["Entertainment"]),
    ("Company & industry", "Collectibles & luxury pricing (art, Pokémon, Birkin)",
     r"\bart\b|artwork|auction|Pok|Birkin|Hermes|Fragrance|price of (card|art)", ["Entertainment"]),
    # --- Company-specific ---
    ("Company & industry", "Earnings-call mentions", r"mention|say|said", ["Mentions"]),
    ("Company & industry", "Reported KPIs & EPS (deliveries, revenue, subs, seats flown)",
     r"EPS|revenue|deliver|passengers|seats flown|vehicle sales|customers|subscribers|KPI|Earnings & KPIs|growth in (Q\d|fiscal)|attendance growth", None),
    ("Company & industry", "Alt-data: consumer spend, POS, foot traffic, app downloads, TikTok Shop",
     r"point of sale|foot traffic|app download|TikTok Shop|credit card spend|Array|Carbon Arc|Consumer activity", None),
    ("Company & industry", "IPOs & M&A", r"\bIPO\b|acqui|merger|M&A|takeover|buyout", ["Financials", "Companies", "Economics", "Science and Technology"]),
    ("Company & industry", "CEO / leadership changes", r"CEO|leadership|step down|out as|chair", ["Financials", "Companies"]),
    ("Company & industry", "AI labs: model releases, market share, token prices",
     r"Claude|GPT|Gemini|Grok|Llama|DeepSeek|OpenAI|Anthropic|market share|Vercel|Arena|token price|LLM|AI model|AGI|Millennium|self-improvement|AI Labs", None),
    ("Company & industry", "Space & frontier tech (SpaceX, Starship, Waymo, Optimus)",
     r"SpaceX|Starship|Blue Origin|launch|Waymo|Optimus|robotaxi|Virgin Galactic|HLS|Mars|moon", ["Science and Technology", "World", "Companies", "AI"]),
    ("Company & industry", "Biotech / FDA approvals", r"FDA|drug|therapeutics|Lilly|Novo|vaccine|\bcure\b|Retatrutide|psychedelic", None),
    ("Company & industry", "Consumer prices of specific products (Big Mac, Costco, Disneyland)",
     r"Big Mac|McMuffin|Costco|Starbucks|Disneyland|Fyre|hot dog", None),
    ("Company & industry", "Company news, layoffs, product launches, lawsuits",
     r".", ["Companies", "Business", "Transportation"]),
    # --- Geopolitics ---
    ("Geopolitics", "Conflicts, shipping lanes, territory, world leaders",
     r"Iran|Israel|Gaza|Russia|Ukraine|China|Taiwan|Venezuela|Greenland|Canad|Panama|Strait|shipping|Hormuz|ceasefire|\bwar\b|nuclear|territor|world leader|Pahlavi|Putin|\bXi\b|Maduro|NATO|\bEU\b|travel advisory|Cuba|North Korea|Syria", ["Politics", "World", "Social"]),
    # --- Policy that moves companies/sectors ---
    ("Policy & regulation", "Trade & tariffs", r"tariff|trade deal|USMCA|export ban|import|sanction", ["Politics", "Economics", "World"]),
    ("Policy & regulation", "Antitrust, courts vs companies", r"monopoly|antitrust|FTC|DOJ|Nvidia|Meta|Amazon|Google|Apple|lawsuit|penalty|charges", ["Politics", "Science and Technology"]),
    ("Policy & regulation", "Crypto, AI & tech policy", r"crypto|stablecoin|\bAI\b|Anthropic|kill switch|bitcoin reserve|Clarity Act|GENIUS", ["Politics"]),
    ("Policy & regulation", "Tax, spending, shutdowns, budget", r"\btax|budget|shutdown|debt ceiling|spending|stimulus|checks|credit rating|SNAP|credit card", ["Politics"]),
    ("Policy & regulation", "Gambling, labor, immigration & other regulation", r"gambling|H1B|immigra|minimum wage|trading stocks|banned|regulat", ["Politics"]),
    ("Policy & regulation", "Legislation (Congress bills, other)", r"\bbill\b|\bact\b|Congress|become law|legislat|pass", ["Politics"]),
    # --- Macro & markets ---
    ("Macro & rates", "Fed & global central banks", r"\bFed\b|rate cut|rate hike|interest rate|Fed decision|FOMC|central bank|ECB|BoE|BoJ|Powell|Warsh|Fed chair", ["Economics", "Financials", "Politics"]),
    ("Macro & rates", "Inflation & consumer prices (CPI, gas, eggs)", r"CPI|PCE|inflation|gas price|AAA|price of|egg|beef", ["Economics", "Politics"]),
    ("Macro & rates", "Jobs, growth, GDP", r"jobs|payroll|unemploy|claims|GDP|growth|recession", ["Economics"]),
    ("Macro & rates", "Housing", r"hous|home|mortgage|rent|Case-Shiller", ["Economics", "Financials"]),
    ("Macro & rates", "Energy & oil", r"oil|WTI|Brent|energy|gasoline|crude|natural gas", ["Economics", "Financials", "Commodities"]),
    ("Macro & rates", "Other economic data", r".", ["Economics"]),
    ("Markets & assets", "Equity indices (S&P, Nasdaq)", r"S&P|Nasdaq|Dow|index|Indices|VIX|Russell", ["Financials"]),
    ("Markets & assets", "FX & rates", r"EUR|USD|yen|JPY|Treasury|yield|Foreign Exchange|10-year", ["Financials"]),
    ("Markets & assets", "Commodities (metals, energy, ag, compute/tokens)", r".", ["Commodities"]),
    ("Markets & assets", "Crypto prices (BTC, ETH, SOL; hourly to yearly)", r".", ["Crypto"]),
    ("Markets & assets", "Other financial", r".", ["Financials"]),
    # --- Politics & elections ---
    ("Elections & politics", "2028 presidential & nominations", r"2028|President|nominee|nomination|ticket|run", ["Elections"]),
    ("Elections & politics", "Congress, governors, local & international races", r".", ["Elections"]),
    ("Elections & politics", "Personnel, approval & Trump-admin actions", r".", ["Politics"]),
    ("Elections & politics", "Politician / media word mentions", r".", ["Mentions"]),
    # --- Science/health/weather ---
    ("Science, health & climate", "Weather (temperature, rain, snow — daily city contracts)", r"temperature|rain|snow|high|low|wind|degree", ["Climate and Weather"]),
    ("Science, health & climate", "Disasters & climate (hurricanes, drought, climate stats)", r".", ["Climate and Weather"]),
    ("Science, health & climate", "Public health & medicine", r".", ["Health"]),
    ("Science, health & climate", "Science & tech milestones (other)", r".", ["Science and Technology", "AI", "World"]),
    # --- Pure sports / entertainment ---
    ("Sports (pure)", "Player & team futures, awards, coaching/trade moves",
     r"award|trophy|MVP|of the Year|coach|manager|next team|trade|retire|join|club|fantasy|Hall of Fame|All-|champion|title|winner", ["Sports"]),
    ("Sports (pure)", "Games, props & parlays", r".", ["Sports"]),
    ("Entertainment & culture", "Awards (Oscars, Grammys, Globes)", r"Oscar|Grammy|Globe|Critics|Emmy|award|Rotten", ["Entertainment"]),
    ("Entertainment & culture", "People, TV, culture & other", r".", ["Entertainment", "Social", "Culture", "Education", "Exotics"]),
]
RC = [(b, s, re.compile(p, re.I), c) for b, s, p, c in R]


# ---- Fund scope (Matt, 2026-12-12) ----
# Sports: out unless the contract has a business/economic outcome (franchise sales, relocation,
#   stadiums, labor deals, league governance, sponsorship/sales). Games, stats, awards, titles,
#   coaching/player moves = out.
# Entertainment: same lens. Commercial performance (units, streams, charts, views, attendance,
#   auctions, product release timing, prices) = in. Awards, critics scores, casting, gossip = out.
# Climate: same lens. Cat risk, ag/energy/water-relevant, ski-resort snow = in. Daily/monthly
#   city temperature/rain/snow and pure climate stats = out.
# Everything else (elections, politics, macro, markets, companies, crypto, science...) = in.
SCOPE_IN = {
    "Sports": r"relocat|franchise|expansion|team sale|be sold|stake sale|ownership|owner of|majority owner|"
              r"stadium|arena be completed|practice facility|new CBA|CBA (agreement|terms|include)|Pro Baseball CBA|"
              r"salary cap|commissioner|sellout|attendance|Honey Deuce|brand deal|Partnership Deal|Sonics|"
              r"LIV Golf|PGA Tour before|White House|F1 team from China|out as President|"
              r"titles stripped|trophies stripped|host the|Club World Cup Host|Join Conference|join the (SEC|Eastern)|"
              r"Game Location",
    "Entertainment": r"units sold|sold-in|streams|stream|Billboard|#1|number 1|number one|top 10 song|top 20 song|"
                     r"album equivalent|vinyl|album sales|Music Industry|music report|view count|views|Netflix|"
                     r"attendance|Broadway|release date|be released|released this year|delay|GTA|Rockstar|PS6|"
                     r"auction|sale price|price of|Pok|Birkin|announce a (new )?tour|lawsuit|Spotify Wrapped|"
                     r"weeks at #1|straight weeks",
    "Climate and Weather": r"hurricane|earthquake|volcan|eruption|drought|degree days|El Ni|La Ni|RONI|Lake Mead|"
                           r"energy|EV market share|Texas \(DFW|tornado|Big Sky|Park City|Mammoth|Beaver Creek|Alta Ski|"
                           r"Keystone|Northstar|Stowe|Napa|Saskatchewan|Great Falls|Corn Belt|Plains states|Midwest states",
}
SCOPE_IN = {k: re.compile(v, re.I) for k, v in SCOPE_IN.items()}
SCOPE_OUT_OVERRIDE = re.compile(r"Players to Join the CBA|sign with a CBA team|Rotten Tomatoes|Halftime Show: Perf|"
                                r"Admissions Rate|Applicant", re.I)


# Matt's explicit flips (2026-12-12): keep global-temperature records and the big Oscar
# (Best Picture win + nominations); drop movie/TV release dates and delays (video games stay in).
SCOPE_IN_SERIES = {"KXGTEMP", "KXHMONTH", "KXHMONTHRANGE", "KXWARMING", "KXOSCARPIC", "KXOSCARNOMPIC"}
SCOPE_OUT_SERIES_RX = re.compile(r"^KX(KX)?(MOVIEDELAY|MEDIARELEASE|MOVIERELEASE|TVSEASONRELEASE|JUMANJI3DELAY|MAYOROFKINGSTOWN|TWOW)")


def scope(cat, text, series=""):
    if series in SCOPE_IN_SERIES:
        return "in"
    if SCOPE_OUT_SERIES_RX.search(series) or SCOPE_OUT_OVERRIDE.search(text):
        return "out"
    rx = SCOPE_IN.get(cat)
    if rx is None:
        return "in"
    return "in" if rx.search(text) else "out"


def classify(cat, text):
    for b, s, rx, cats in RC:
        if cats and cat not in cats:
            continue
        if rx.search(text):
            return b, s
    return "Unclassified", cat or "?"


def main():
    series, events = load("--refresh" in sys.argv)
    meta = {s["ticker"]: s for s in series}
    agg = {}
    for e in events:
        ms = e.get("markets") or []
        st = e["series_ticker"]; sm = meta.get(st, {})
        a = agg.setdefault(st, dict(series=st, kalshi_category=e.get("category") or sm.get("category"),
                                    kalshi_tags="; ".join(sm.get("tags") or []), series_title=sm.get("title") or e["title"],
                                    example_event=e["title"], open_events=0, open_markets=0,
                                    open_interest_usd=0.0, volume_24h_usd=0.0, lifetime_volume_usd=0.0,
                                    frequency=sm.get("frequency")))
        a["open_events"] += 1; a["open_markets"] += len(ms)
        a["open_interest_usd"] += sum(f(m.get("open_interest_fp")) for m in ms)
        a["volume_24h_usd"] += sum(f(m.get("volume_24h_fp")) for m in ms)
        a["lifetime_volume_usd"] += sum(f(m.get("volume_fp")) for m in ms)
    rows = []
    for a in agg.values():
        text = f"{a['series_title']} | {a['example_event']} | {a['kalshi_tags']}"
        cat = a["kalshi_category"]
        a["fund_bucket"], a["fund_subcategory"] = classify(cat, text)
        a["fund_scope"] = scope(cat, text, a["series"])
        if a["fund_scope"] == "in" and cat == "Sports":
            a["fund_bucket"] = "Company & industry"
            a["fund_subcategory"] = "Business of sports (franchise sales, expansion, relocation, stadiums, labor deals, league governance)"
        elif a["fund_scope"] == "in" and cat == "Entertainment":
            a["fund_bucket"] = "Company & industry"
            a["fund_subcategory"] = ("Awards with box-office impact (Oscar Best Picture)" if a["series"].startswith("KXOSCAR")
                                     else "Collectibles & auctions (art, sports memorabilia, Pokémon)"
                                     if re.search(r"auction|sale price|Pok|Birkin|artwork", text, re.I)
                                     else "Media & entertainment commercial performance (units, streams, charts, views, attendance, release timing)")
        elif a["fund_scope"] == "in" and cat == "Climate and Weather":
            a["fund_subcategory"] = "Weather & climate with economic impact (cat risk, drought/ag, energy, water, ski resorts)"
        elif a["fund_scope"] == "out":
            a["fund_bucket"] = f"OUT: {cat}"
        a["url"] = f"https://kalshi.com/markets/{a['series'].lower()}"
        rows.append(a)
    rows.sort(key=lambda r: (r["fund_bucket"], r["fund_subcategory"], -r["open_interest_usd"]))
    cols = ["fund_scope", "fund_bucket", "fund_subcategory", "series", "series_title", "example_event", "kalshi_category",
            "kalshi_tags", "frequency", "open_events", "open_markets", "open_interest_usd", "volume_24h_usd",
            "lifetime_volume_usd", "url"]
    out = DATA / "kalshi_open_series_taxonomy.csv"
    with out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore"); w.writeheader(); w.writerows(rows)
    with (DATA / "kalshi_in_scope.csv").open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore"); w.writeheader()
        w.writerows(r for r in rows if r["fund_scope"] == "in")
    summ = defaultdict(lambda: defaultdict(lambda: [0, 0.0, 0.0, []]))
    for r in rows:
        x = summ[r["fund_bucket"]][r["fund_subcategory"]]
        x[0] += 1; x[1] += r["open_interest_usd"]; x[2] += r["volume_24h_usd"]; x[3].append(r)
    res = {}
    for b, subs in summ.items():
        res[b] = {}
        for s, (n, oi, v, rs) in subs.items():
            top = sorted(rs, key=lambda r: -r["open_interest_usd"])[:4]
            res[b][s] = dict(series=n, oi=round(oi), v24=round(v),
                             top=[(t["series"], t["example_event"], round(t["open_interest_usd"])) for t in top])
    (DATA / "taxonomy_summary.json").write_text(json.dumps(res, indent=1))
    print(len(rows), "series ->", out)


if __name__ == "__main__":
    main()
