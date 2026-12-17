"""Build the "low-liquidity screen": open Kalshi markets in the high-error zone of Kalshi's
calibration paper (https://kalshi.com/research/kalshi-research-calibration.pdf), tagged with an
outside fair-value source and, where a confident match exists, a live Polymarket cross-check.

Inputs (no full-catalog re-download):
  data/open_events_raw.json            every open Kalshi event with nested markets (snapshot)
  data/kalshi_open_series_taxonomy.csv fund scope / bucket per series
Network:
  Polymarket gamma API (keyless): ~350 searches + a few hundred slug lookups for NFL/NBA/NHL games.
  Kalshi public API: only to refresh bid/ask of Polymarket-matched markets, batched (<=10 calls),
  via scripts/kalshi_http.py at KALSHI_RATE=2 so a concurrent pull keeps its rate budget.

Writes site/lowliq.html (+ a copy for Boo Chat media). Flags: --no-poly (skip all network calls).

Universe rules
  * market: status active, has a bid (not dead), ask 1-99c, spread <= 20c, not at the 1c/99c
    extremes (bid >= 97c or ask <= 3c leaves nothing to earn), resolves > 2 days out, no combos (MVE).
  * event: total event dollar volume < $200K (paper's three worst tiers), and it has traded at least
    10 contracts ever (never-traded events are just a market maker's quote).
  * dollar volume ~= lifetime contracts x last price per market, summed over the event (the API
    gives contracts, not dollars). The public API has no trader counts, so volume is the proxy.
  * repetitive ladders (hourly/daily/weekly series, and macro/crypto/commodity/weather series with
    >= 5 open dates) collapse to one card per series: the date with the most open interest.
"""
import csv, gzip, json, os, re, shutil, statistics, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA, SITE = ROOT / "data", ROOT / "site"
MEDIA = Path.home() / ".hermes/boo-chat/media/kalshi-low-liquidity.html"
KB = "https://api.elections.kalshi.com/trade-api/v2"
GAMMA = "https://gamma-api.polymarket.com"

MAX_SPREAD, MIN_DAYS, MIN_EVENT_CONTRACTS, MAX_EVENT_USD = 0.20, 2.0, 10, 200_000
LADDER_FREQ = {"hourly", "fifteen_min", "daily", "weekly"}
LADDER_CATS = {"Crypto", "Financials", "Commodities", "Climate and Weather", "Economics"}
POLY_CATS = {"Elections", "Politics", "Sports", "Entertainment", "Crypto"}
POLY_TOP_N = 350          # bounded Polymarket search set: top events by open interest
POLY_MAX_SPREAD, POLY_MIN_VOL = 0.05, 1000   # ignore Polymarket books wider than 5c or with < $1K traded
MAX_MARKETS_PER_CARD = 4

# Kalshi paper: Brier score at close by total event dollar volume
TIERS = [(10_000, "<$10K", 0.0631), (50_000, "$10K–50K", 0.0237),
         (200_000, "$50K–200K", 0.0145), (float("inf"), "$200K+", 0.0090)]
# Kalshi paper Table 1: Brier by category and horizon (3-Mo, 2-Mo, 1-Mo, 1-Wk, 1-Day)
TABLE1 = {"Climate and Weather": [0.069, 0.066, 0.128, 0.053, 0.112], "Commodities": [0.156, 0.141, 0.098, 0.073, 0.105],
          "Crypto": [0.130, 0.109, 0.082, 0.085, 0.087], "Economics": [0.108, 0.110, 0.101, 0.089, 0.074],
          "Elections": [0.072, 0.073, 0.055, 0.034, 0.022], "Entertainment": [0.088, 0.085, 0.082, 0.074, 0.057],
          "Financials": [0.076, 0.080, 0.075, 0.071, 0.074], "Mentions": [0.082, 0.193, 0.149, 0.178, 0.161],
          "Politics": [0.086, 0.066, 0.069, 0.068, 0.053], "Sports": [0.085, 0.077, 0.070, 0.107, 0.155],
          "Science and Technology": [0.107, 0.119, 0.086, 0.056, 0.035]}
HORIZONS = ["3-Mo", "2-Mo", "1-Mo", "1-Wk", "1-Day"]

# Fair-value source families: (id, short label, where to look, url, matcher(series, category, series_title))
S = lambda pat: (lambda s, c, t: re.search(pat, s) is not None)
SC = lambda pat, cats: (lambda s, c, t: c in cats and re.search(pat, s) is not None)
C = lambda cats: (lambda s, c, t: c in cats)
FV = [
    ("draft", "Mock-draft consensus", "NFL Mock Draft Database consensus + sportsbook draft props", "https://www.nflmockdraftdatabase.com/", SC(r"DRAFT", {"Sports"})),
    ("chess", "FIDE live ratings", "2700chess live ratings and FIDE lists", "https://2700chess.com/", SC(r"CHESS|BULLETBRAWL", {"Sports"})),
    ("sb_special", "Sportsbook specials / news", "Sportsbook specials where offered; beat-reporter news", "https://the-odds-api.com/", SC(r"NEXTTEAM|JOINCLUB|RETIRE|COACH|DEBUT|STADIUM|CBA|OPENINGDAY|EXPANSION|FRANCHISE", {"Sports"})),
    ("sb_game", "Sportsbook game lines", "Pinnacle / DraftKings game odds, spreads, totals & props (The Odds API, needs key)", "https://the-odds-api.com/", SC(r"GAME|SPREAD|TOTAL|BTTS|1H|2H|1Q|3Q|MATCH$|FIRSTTD|TDPROT|^KXNFLTD$|YDS|PTS$|AST$|REB$|GOAL$|FIRSTGOAL|MAP$|OT$|HFT|ESOCCER|FT$|MATCHUP$", {"Sports"})),
    ("sb_fut", "Sportsbook futures", "Pinnacle / DraftKings futures & award odds; Polymarket", "https://the-odds-api.com/", C({"Sports"})),
    ("fed", "CME FedWatch", "CME FedWatch (fed funds futures)", "https://www.cmegroup.com/markets/interest-rates/cme-fedwatch-tool.html", SC(r"^KX(FED|RATECUT|RATEHIKE|FOMC)", {"Economics", "Financials"})),
    ("cb", "OIS / swap pricing", "Overnight-index-swap implied policy path for that central bank", "https://www.cmegroup.com/markets/interest-rates.html", S(r"^KXCBD")),
    ("ust", "Treasury futures / forwards", "CME Treasury futures and the forward curve", "https://www.cmegroup.com/markets/interest-rates.html", S(r"^KXUST\d|^KXTNOTE|^KXTBILL")),
    ("spx", "Index options", "SPX / NDX options implied distribution (Cboe)", "https://www.cboe.com/", SC(r"^KX(INX|NASDAQ|SP500|NDX|DJI|RUT|TSX|NIKKEI|DAX|FTSE|VIX)", {"Financials"})),
    ("crypto", "Deribit options", "Deribit BTC/ETH options; other coins: perp futures + realized vol", "https://www.deribit.com/", lambda s, c, t: c == "Crypto" or (c == "Financials" and re.match(r"^KX(BTC|ETH|SOL|XRP|DOGE|ADA|BNB|HYPE|ZEC|NEAR|LTC|AVAX|LINK|SUI)", s) is not None)),
    ("cpi", "Cleveland Fed nowcast", "Cleveland Fed inflation nowcast (CPI/PCE)", "https://www.clevelandfed.org/indicators-and-data/inflation-nowcasting", SC(r"CPI|PCE|INF|PPI", {"Economics", "Financials"})),
    ("gdp", "GDPNow", "Atlanta Fed GDPNow / NY Fed staff nowcast", "https://www.atlantafed.org/cqer/research/gdpnow", SC(r"GDP|RECESS", {"Economics"})),
    ("jobs", "Economist consensus", "Bloomberg/WSJ consensus; ADP + Chicago Fed real-time labor data", "https://www.chicagofed.org/research/data/chicago-fed-labor-market-indicators", SC(r"PAYROLL|^KXU3|^KXUE$|UNEMP|^KXADP|JOLTS|CLAIMS|LFPR|^KXAHE|LAYOFF|ECONSTATU3", {"Economics"})),
    ("gas", "AAA + RBOB futures", "AAA daily gas price + RBOB/ULSD futures (CME), EIA weekly", "https://gasprices.aaa.com/", S(r"AAAGAS|DIESEL|GASCPI")),
    ("power", "Forward power curves", "ICE/CME forward power prices for that hub", "https://www.theice.com/energy/power", SC(r"PJM|ERCOT|MISO|CAISO", {"Commodities", "Economics"})),
    ("commod", "Futures & options", "CME/ICE futures and options on the underlying", "https://www.cmegroup.com/", lambda s, c, t: c == "Commodities" or (c in ("Financials", "Economics") and re.search(r"WTI|BRENT|GOLD|SILVER|COPPER|NATGAS|NGAS|TTF", s) is not None)),
    ("fx", "FX options / forwards", "CME FX options and forwards", "https://www.cmegroup.com/markets/fx.html", SC(r"USD|EUR|JPY|GBP|MXN|CAD|AUD|BRL", {"Financials"})),
    ("mortgage", "Freddie Mac PMMS", "Freddie Mac weekly survey + 10-year Treasury", "https://www.freddiemac.com/pmms", S(r"MORTGAGE|FM30")),
    ("home", "Zillow / Case-Shiller", "Zillow ZHVI & Case-Shiller indices", "https://www.zillow.com/research/data/", S(r"HOME$|HOMEA$|HPI|HOMEPRICE|CONDO")),
    ("weather", "NWS / NOAA forecasts", "NWS point forecasts; NOAA CPC 6–10 day, monthly & seasonal outlooks", "https://www.cpc.ncep.noaa.gov/", SC(r"RAIN|SNOW|TEMP|HIGH|LOW|WIND|PRECIP|HDD|CDD|HMONTH|TORNADO|HURR|DROUGHT|NINO|NINA|RONI|ICE|URI|MEAD|GTEMP|WARM", {"Climate and Weather"})),
    ("quake", "USGS base rates", "USGS historical event frequency", "https://earthquake.usgs.gov/", S(r"QUAKE|VEI|ERUPT|METEOR")),
    ("cards", "TCGplayer / Collectr", "TCGplayer market price, Collectr, PriceCharting sales", "https://www.tcgplayer.com/", S(r"POKEMON|TCG")),
    ("music", "Kworb / Spotify / Billboard", "Kworb & Spotify charts, Billboard/Luminate data", "https://kworb.net/", SC(r"STREAMS|BILLBOARD|^KXBBSINGLE|^KXBBALBUM|SONG|ALBUM|WRAPPED|TOPSONGS|MUSICREPORT|ALBEQUIV|WEEKSNUM1|YTVIEWS|YTUBE|RANKLISTSONG|RANKLISTIFPI|PRODSALES|WRAPPED", {"Entertainment"})),
    ("rt", "Rotten Tomatoes / tracking", "Early Rotten Tomatoes reviews; box-office tracking (The Numbers)", "https://www.rottentomatoes.com/", SC(r"^KXRT$|^KXRTCOMPARE|BOXOFFICE|OPENWEEKEND|GROSS", {"Entertainment"})),
    ("awards", "Gold Derby + sportsbooks", "Gold Derby expert/user odds, sportsbook awards odds, Polymarket", "https://www.goldderby.com/", SC(r"GRAMMY|^KXGRAM|OSCAR|^KXGG|CRITICS|^KXCCCOUNT|SAGNOM|BAFTA|EMMY|TONY|^KXTIME|POYTYPE|^KXFT$|SEXYMAN", {"Entertainment"})),
    ("usda", "USDA forecasts", "USDA WASDE / NASS crop, livestock & dairy forecasts", "https://www.usda.gov/oce/commodity/wasde", lambda s, c, t: c in ("Economics", "Commodities") and re.search(r"\b(corn|cotton|milk|cattle|maple|broiler|catfish|turkey|wheat|soy|yield|eggs?|lobster|quahog|ham)\b", t or "", re.I) is not None and not re.match(r"(?i)price of", t or "")),
    ("statleg", "Ballotpedia + district lean", "Ballotpedia race pages; district presidential margin; incumbency", "https://ballotpedia.org/", S(r"STATELEG")),
    ("elect", "Polls & forecast models", "Polling averages & models (Silver Bulletin, Cook/Sabato ratings, RCP) + Polymarket", "https://www.realclearpolling.com/", C({"Elections"})),
    ("approval", "Approval averages", "RCP / Silver Bulletin approval averages", "https://www.realclearpolling.com/polls/approval/donald-trump/approval-rating", SC(r"APPROVAL|VHAPRPOTUS|TRUMPVH", {"Politics"})),
    ("scotus", "SCOTUSblog", "SCOTUSblog case tracker & oral-argument analysis", "https://www.scotusblog.com/", SC(r"SCOTUS|COURT|JUDGMENT", {"Politics", "Elections"})),
    ("mentions", "Past transcripts (base rate)", "How often the word came up in prior calls/speeches (transcripts)", "https://www.fool.com/earnings-call-transcripts/", C({"Mentions"})),
    ("kpi", "Consensus + alt data", "Sell-side consensus (FactSet/Visible Alpha); card spend, app downloads, foot traffic", "https://www.visiblealpha.com/", lambda s, c, t: c in ("Financials", "Companies") and re.search(r"KPI|metric|Credit Card|Foot Traffic|Point of Sale|downloads|Ad Spend|deliver|comparable|sales|revenue|subscriber|array|EPS|earnings", t or "", re.I) is not None),
    ("ai", "LMArena / OpenRouter", "LMArena leaderboard, OpenRouter usage stats, Artificial Analysis", "https://lmarena.ai/leaderboard", SC(r"LLM|ARENA|TOPAI|SHARE$|SHAREOR|TOKENUSE|AASCORE|EPOCH|MATHAI|VIDEOAI|IMAGEAI|SPEECHAI|CHINAAI|OPENINTAI|TECHRANK|USAGEAI|CHINA1", {"Science and Technology", "AI"})),
    ("fda", "PDUFA calendar", "PDUFA dates & historical FDA approval rates", "https://www.biopharmcatalyst.com/calendars/fda-calendar", S(r"^KXFDA(APPROV|VERVE|RETATRUTIDE|TYPE1)|^KXNEWDRUG")),
    ("launch", "Launch manifests", "NextSpaceflight / FAA launch schedules", "https://nextspaceflight.com/", S(r"LAUNCH|STARSHIP|NEWGLENN|SPACEXCOUNT|RKLB")),
    ("disease", "CDC surveillance", "CDC case counts and trend", "https://www.cdc.gov/", SC(r"MEASLES|H5N1|MPOX|POLIO|DENGUE|^KXTBCOUNT|GONORRHEA|EBOLA|SCREWWORM|CYCLO|PLAGUE", {"Health", "Science and Technology"})),
    ("tsa", "TSA checkpoint data", "TSA daily passenger throughput", "https://www.tsa.gov/travel/passenger-volumes", S(r"^KXTSA")),
    ("fng", "CNN Fear & Greed", "CNN Fear & Greed index (live)", "https://www.cnn.com/markets/fear-and-greed", S(r"FEAR")),
]


def f(x):
    try: return float(x or 0)
    except Exception: return 0.0


def ts(s):
    try: return datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp()
    except Exception: return None


def fv_for(series, cat, stitle):
    for i, (_, _, _, _, fn) in enumerate(FV):
        if fn(series, cat or "", stitle or ""):
            return i
    return -1


def horizon_idx(days):
    return 0 if days >= 75 else 1 if days >= 45 else 2 if days >= 15 else 3 if days >= 3 else 4


# ---------------------------------------------------------------- universe
def build_universe(events, tax, now):
    rows, excluded = [], Counter()
    for e in events:
        st = e.get("series_ticker") or ""
        if "MVE" in st or "MVE" in (e.get("event_ticker") or ""):
            excluded["combo/parlay (MVE) events"] += 1; continue
        # Matt: word-mention bets (earnings calls, press briefings, speeches) are noise for us
        if e.get("category") == "Mentions" or "MENTION" in st:
            excluded["word-mention markets (earnings calls, briefings)"] += 1; continue
        ms = e.get("markets") or []
        vol_usd = contracts = oi = v24 = 0.0
        for m in ms:
            b, a = f(m.get("yes_bid_dollars")), f(m.get("yes_ask_dollars"))
            p = f(m.get("last_price_dollars")) or ((b + a) / 2 if a else 0)
            vol_usd += f(m.get("volume_fp")) * p
            contracts += f(m.get("volume_fp")); oi += f(m.get("open_interest_fp")); v24 += f(m.get("volume_24h_fp"))
        keep = []
        for m in ms:
            if m.get("status") != "active" or m.get("mve_collection_ticker"): continue
            b, a = f(m.get("yes_bid_dollars")), f(m.get("yes_ask_dollars"))
            if b <= 0 or a <= 0 or a >= 1 or a - b > MAX_SPREAD: continue
            if b >= 0.97 or a <= 0.03: continue
            t = [x for x in (ts(m.get("close_time")), ts(m.get("expected_expiration_time"))) if x]
            if not t: continue
            days = (min(t) - now) / 86400
            if days <= MIN_DAYS: continue
            keep.append((m, b, a, days))
        if not keep:
            excluded["no tradeable market (dead book, extreme price, wide spread or < 2 days)"] += 1; continue
        if contracts < MIN_EVENT_CONTRACTS:
            excluded["never traded (quote only)"] += 1; continue
        if vol_usd >= MAX_EVENT_USD:
            excluded["$200K+ tier (well calibrated)"] += 1; continue
        tier = next(i for i, (hi, _, _) in enumerate(TIERS) if vol_usd < hi)
        tx = tax.get(st, {})
        cat = e.get("category") or tx.get("kalshi_category") or "Other"
        days = min(k[3] for k in keep)
        keep.sort(key=lambda k: -f(k[0].get("open_interest_fp")))
        mk = [dict(t=m["ticker"], l=(m.get("yes_sub_title") or m.get("title") or "")[:80], b=round(b, 2), a=round(a, 2),
                   lp=round(f(m.get("last_price_dollars")), 2), oi=round(f(m.get("open_interest_fp"))),
                   v=round(f(m.get("volume_24h_fp"))))
              for m, b, a, _ in keep]
        hz = horizon_idx(days)
        rows.append(dict(
            et=e["event_ticker"], s=st, e=e.get("title") or "", sub=(e.get("sub_title") or "")[:60], cat=cat,
            b=tx.get("fund_bucket", ""), sc=tx.get("fund_subcategory", ""), inn=tx.get("fund_scope") == "in",
            freq=tx.get("frequency", ""), stitle=tx.get("series_title", ""),
            vol=round(vol_usd), tier=tier, br=TIERS[tier][2], oi=round(oi), v24=round(v24),
            spr=round(statistics.median([a - b for _, b, a, _ in keep]) * 100, 1),
            d=round(days, 1), close=datetime.fromtimestamp(now + days * 86400, timezone.utc).strftime("%Y-%m-%d"),
            hz=hz, cbr=(TABLE1.get(cat) or [None] * 5)[hz], n=len(keep), mk=mk,
            fv=fv_for(st, cat, tx.get("series_title", "")),
            u=f"https://kalshi.com/markets/{st.lower()}", lad=0, pm=[]))
    # collapse repetitive ladders to one card per series
    by_series = defaultdict(list)
    for r in rows: by_series[r["s"]].append(r)
    out = []
    for st, rs in by_series.items():
        ladder = rs[0]["freq"] in LADDER_FREQ or (rs[0]["cat"] in LADDER_CATS and len(rs) >= 5)
        if ladder and len(rs) > 1:
            rs.sort(key=lambda r: -r["oi"])
            best = rs[0]; best["lad"] = len(rs) - 1
            excluded["ladder dates collapsed into their series card"] += len(rs) - 1
            out.append(best)
        else:
            out.extend(rs)
    return out, excluded


# ---------------------------------------------------------------- Polymarket matching
STOP = set("the a an of in on at to for by be will who what which win winner wins vs v and or before after season regular "
           "pro football basketball baseball hockey next is this year end".split())
SPORT_SUB = [("Pro Football", "NFL"), ("Pro Basketball", "NBA"), ("Pro Baseball", "MLB"), ("Pro Hockey", "NHL")]
CONFLICT = [("nomin",), ("top 4", "top four"), ("top 3",), ("top 2",), ("top 5",), ("top 10",), ("relegat",),
            ("final four", "semifinal"), ("round of 64", "first round"), ("mvp",), ("rookie",), ("coach",), ("defensive",),
            ("vice president", "vp "), ("primary",), ("1st half", "first half"), ("spread",), ("total",), ("seed",),
            ("division",), ("conference",), ("playoff",), ("draft",), ("golden boot", "top scorer"), ("fantasy",),
            ("runner", "second place", "2nd"), ("popular vote",), ("margin",), ("governor",), ("senate",), ("house",),
            ("mayor",), ("oscar",), ("golden globe",), ("grammy",), ("emmy",), ("critics choice",), ("sag ",), ("bafta",),
            ("best",), ("worst",), ("half",), ("most ",), ("least",), ("lowest",), ("highest",), ("bottom",), ("women",),
            ("1st quarter", "first quarter"), ("3rd quarter",), ("2nd half", "second half"), ("exact",), ("by state",),
            ("matchup",), ("outcome",), ("league phase",), ("record",), ("announce",), ("deport",), ("impeach",),
            ("resign",), ("confirm",), ("nominat",), ("final ",)]
ALIAS = {"democrats": "democratic", "democrat": "democratic", "republicans": "republican", "gop": "republican", "tie": "draw"}
MON3 = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
MONFULL = {m: i for i, m in enumerate("january february march april may june july august september october november december".split(), 1)}
GAME_LEAGUES = {"KXNFLGAME": "nfl", "KXNBAGAME": "nba", "KXNHLGAME": "nhl", "KXMLBGAME": "mlb", "KXWNBAGAME": "wnba"}
ABBR_ALIAS = {"jac": ["jax"], "was": ["wsh"], "la": ["lar"], "gsw": ["gs"], "nop": ["no"], "nyk": ["ny"], "sas": ["sa"],
              "phx": ["pho"], "uta": ["utah"], "vgk": ["veg", "lv"], "lak": ["la"], "njd": ["nj"], "sjs": ["sj"], "tbl": ["tb"]}


def norm(s):
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s.replace(".", "").replace("'", ""))
    return re.sub(r"\s+", " ", s).strip()


def toks(s): return [t for t in norm(s).split() if t not in STOP and not re.fullmatch(r"20\d\d", t)]


def nname(s):
    s = re.sub(r"\b(party|the|fc|cf|afc)\b", " ", norm(s))
    return " ".join(ALIAS.get(w, w) for w in s.split())


def name_match(k, p):
    kt, pt = nname(k).split(), nname(p).split()
    if not kt or not pt: return False
    if kt == pt: return True
    for i in range(len(pt)):  # Kalshi abbreviations like "Los Angeles C" -> "Los Angeles Chargers"
        if pt[i] == kt[0] and len(pt) - i >= len(kt):
            if all(pt[i + j].startswith(kt[j]) if j == len(kt) - 1 else pt[i + j] == kt[j] for j in range(len(kt))):
                return len(kt) > 1 or len(kt[0]) >= 4
    return False


def conflicts(a, b):
    a, b = " " + norm(a) + " ", " " + norm(b) + " "
    return any(any(x in a for x in g) != any(x in b for x in g) for g in CONFLICT)


def nums(s):
    out = set()
    for n in re.findall(r"\b\d+\b", norm(s)):
        if (len(n) == 4 and n.startswith("20")) or (len(n) == 2 and 24 <= int(n) <= 30) or n == "1": continue
        out.add(n)
    return out


def jacc(a, b):
    A, B = set(toks(a)), set(toks(b))
    return len(A & B) / max(1, len(A | B))


def k_game_date(et):
    m = re.search(r"-(\d\d)([A-Z]{3})(\d\d)", et)
    if not m: return None
    try: return date(2000 + int(m.group(1)), MON3[m.group(2).lower()], int(m.group(3)))
    except Exception: return None


def et_date(iso):
    t = ts(iso)
    return (datetime.fromtimestamp(t, timezone.utc) - timedelta(hours=5)).date() if t else None


def k_deadline(lab):
    s = lab.strip()
    m = re.match(r"(?i)(before|by)\s+([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})$", s)
    if m and m.group(2).lower() in MON3:
        d = date(int(m.group(4)), MON3[m.group(2).lower()], int(m.group(3)))
        return d - timedelta(days=1) if m.group(1).lower() == "before" else d
    m = re.match(r"(?i)before\s+(\d{4})$", s)
    if m: return date(int(m.group(1)), 1, 1) - timedelta(days=1)
    return None


def p_deadline(o):
    lab, ed = (o["label"] or "").strip(), et_date(o.get("end"))
    m = re.match(r"(?i)(?:by\s+)?([a-z]+)\s+(\d{1,2})(?:,?\s+(\d{4}))?\??$", lab)
    if not (m and m.group(1).lower() in MONFULL) or not ed: return None
    yq = re.search(r"\b(20\d\d)\b", o.get("q") or "")
    y = int(m.group(3)) if m.group(3) else (int(yq.group(1)) if yq else ed.year)
    try: d = date(y, MONFULL[m.group(1).lower()], int(m.group(2)))
    except Exception: return None
    return d if abs((d - ed).days) <= 2 else None


def pget(u):
    req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Accept-Encoding": "gzip"})
    for i in range(3):
        try:
            raw = urllib.request.urlopen(req, timeout=60).read()
            if raw[:2] == b"\x1f\x8b": raw = gzip.decompress(raw)
            return json.loads(raw)
        except urllib.error.HTTPError as ex:
            if ex.code in (400, 404, 422): return None
            time.sleep(2 * (i + 1))
        except Exception:
            time.sleep(2 * (i + 1))
    return None


def query_for(r):
    t = r["e"]
    for a, b in SPORT_SUB: t = t.replace(a, b)
    return " ".join(re.sub(r"[:?()·|]", " ", t).split()[:8])


def psearch(q):
    r = pget(f"{GAMMA}/public-search?" + urllib.parse.urlencode({"q": q, "limit_per_type": 8, "events_status": "active"}))
    return (r or {}).get("events") or []


def poly_options(pe):
    opts = []
    for pm in pe.get("markets") or []:
        if pm.get("closed") or not pm.get("active"): continue
        try:
            outs = json.loads(pm.get("outcomes") or "[]"); prices = [float(x) for x in json.loads(pm.get("outcomePrices") or "[]")]
        except Exception:
            continue
        bb, ba = pm.get("bestBid"), pm.get("bestAsk")
        bb = float(bb) if bb not in (None, "") else None; ba = float(ba) if ba not in (None, "") else None
        base = dict(q=pm.get("question"), slug=pm.get("slug"), vol=f(pm.get("volumeNum") or pm.get("volume")),
                    end=pm.get("endDate"), smt=pm.get("sportsMarketType"))
        if outs == ["Yes", "No"]:
            opts.append(dict(base, label=pm.get("groupItemTitle") or pm.get("question"), bid=bb, ask=ba, yn=True))
        elif len(outs) == 2 and len(prices) == 2:
            for i, o in enumerate(outs):
                b, a = (bb, ba) if i == 0 else ((1 - ba) if ba is not None else None, (1 - bb) if bb is not None else None)
                opts.append(dict(base, label=o, bid=b, ask=a, yn=False, idx=i))
    return opts


def pmid(o):
    b, a = o["bid"], o["ask"]
    if b is not None and a is not None and b > 0 and a < 1 and a - b <= POLY_MAX_SPREAD and o["vol"] >= POLY_MIN_VOL:
        return (a + b) / 2
    return None  # Polymarket book too thin/wide (or untraded) to be a useful reference


AWARD_RE = re.compile(r"oscar|grammy|golden globe|critics choice|sag award|bafta|emmy|tony award", re.I)
AWARD_GENERIC = set("winner winners nominee nominees nomination nominations award awards the of in a an for best and or by motion picture".split())


def award_category(title):
    """'Critics Choice Awards: Best Comedy' -> {'comedy'}; None if not an awards title."""
    if not AWARD_RE.search(title or ""): return None
    tail = title.rsplit(":", 1)[-1] if ":" in title else title
    out = set()
    for t in norm(tail).split():
        if t in AWARD_GENERIC or re.fullmatch(r"\d+", t) or AWARD_RE.search(t): continue
        out.add(t[:-1] if t.endswith("s") and len(t) > 3 else t)
    return out


def pm_row(m, o, pe, how):
    return dict(t=m["t"], l=m["l"], pl=o["label"][:60], pb=round(o["bid"], 3), pa=round(o["ask"], 3),
                pmid=round(pmid(o), 3), pv=round(o["vol"]), pu=f"https://polymarket.com/event/{pe['slug']}",
                pt=pe.get("title", "")[:90], how=how)


def match_search(r, pes):
    """Title/outcome matching for futures, awards, elections, date-deadline binaries and soccer games."""
    res = []
    gd = k_game_date(r["et"]) if r["cat"] == "Sports" else None  # dated non-sports (weekly counts) need exact numbers
    ktitle = r["e"] + " " + r["sub"]
    kaw = award_category(r["e"])
    for a, b in SPORT_SUB: ktitle = ktitle.replace(a, b)
    for pe in pes or []:
        if pe.get("closed"): continue
        ptitle = pe.get("title", "")
        if conflicts(ktitle, ptitle): continue
        if not gd and nums(r["e"]) != nums(ptitle): continue
        paw = award_category(ptitle)
        if (kaw is None) != (paw is None) or (kaw is not None and kaw != paw): continue  # e.g. Best Comedy vs Best Picture
        j = jacc(ktitle, ptitle)
        if gd:
            ms = re.search(r"(\d{4}-\d\d-\d\d)$", pe.get("slug", ""))
            try: pd = date.fromisoformat(ms.group(1)) if ms else et_date(pe.get("endDate"))
            except Exception: pd = None
            if not pd or abs((pd - gd).days) > 1: continue
        elif j < 0.3:
            continue
        opts = poly_options(pe)
        pend = ts(pe.get("endDate"))
        for m in r["mk"]:
            lab = m["l"]
            kd = k_deadline(lab)
            if kd:
                hits = [o for o in opts if o["yn"] and p_deadline(o) and abs((p_deadline(o) - kd).days) <= 1]
                if len(hits) != 1:
                    hits = [o for o in opts if o["yn"] and len(opts) == 1 and et_date(o.get("end")) and abs((et_date(o["end"]) - kd).days) <= 1]
            else:
                if re.search(r"\d", lab) and not gd: continue  # numeric thresholds rarely line up exactly
                if not gd and (not pend or abs(now_ts + r["d"] * 86400 - pend) > 200 * 86400):
                    continue  # same question, different season/cycle
                hits = [o for o in opts if name_match(lab, o["label"])]
            if len(hits) != 1 or pmid(hits[0]) is None: continue
            row = pm_row(m, hits[0], pe, "title+outcome" if not kd else "title+deadline")
            row["j"] = j
            res.append(row)
    by = defaultdict(list)
    for x in res: by[x["t"]].append(x)
    out = []
    for t, l in by.items():
        l.sort(key=lambda x: -x["j"])
        if len({x["pu"] for x in l}) > 1 and abs(l[0]["pmid"] - l[1]["pmid"]) > 0.03: continue  # ambiguous
        x = l[0]; x.pop("j", None); out.append(x)
    return out


def match_game(r):
    """NFL/NBA/NHL moneylines: Polymarket slugs use the same team codes as Kalshi tickers."""
    lg = GAME_LEAGUES.get(r["s"]); gd = k_game_date(r["et"])
    mm = re.match(r"(\S+) vs (\S+)", r["sub"])
    if not (lg and gd and mm): return []
    a, h = mm.group(1).lower(), mm.group(2).lower()
    pe = None
    for aa in [a] + ABBR_ALIAS.get(a, []):
        for hh in [h] + ABBR_ALIAS.get(h, []):
            for dd in (0, 1):
                pe = pget(f"{GAMMA}/events?slug={lg}-{aa}-{hh}-{(gd + timedelta(days=dd)).isoformat()}")
                pe = pe[0] if pe else None
                if pe: break
            if pe: break
        if pe: break
    if not pe or pe.get("closed"): return []
    ml = [pm for pm in pe.get("markets") or [] if pm.get("sportsMarketType") == "moneyline" and not pm.get("closed")]
    if len(ml) != 1: return []
    opts = [o for o in poly_options(dict(pe, markets=ml)) if not o["yn"]]
    if len(opts) != 2: return []
    teams = [t.get("name") or "" for t in pe.get("teams") or []]
    out = []
    for m in r["mk"]:
        suf = m["t"].rsplit("-", 1)[-1].lower()
        idx = 0 if suf == a else 1 if suf == h else None
        if idx is None or pmid(opts[idx]) is None: continue
        # double-check: Kalshi's city name and Polymarket's nickname must belong to the same listed team
        tm = [t for t in teams if name_match(m["l"], t)]
        if len(tm) != 1 or not norm(tm[0]).endswith(norm(opts[idx]["label"])): continue
        out.append(pm_row(m, opts[idx], pe, "team code+date"))
    return out


def kalshi_refresh(tickers):
    """Re-read bid/ask for matched markets so both venues are compared at (nearly) the same time."""
    os.environ.setdefault("KALSHI_RATE", "2")
    sys.path.insert(0, str(ROOT / "scripts"))
    import kalshi_http  # noqa: E402  (shared rate limiter; a calibration pull may be running)
    fresh = {}
    tickers = list(tickers)
    for i in range(0, len(tickers), 50):
        try:
            r = kalshi_http.get(f"{KB}/markets?tickers={','.join(tickers[i:i + 50])}&limit=100") or {}
        except Exception as ex:
            print("kalshi refresh failed:", ex); break
        for m in r.get("markets") or []:
            fresh[m["ticker"]] = (f(m.get("yes_bid_dollars")), f(m.get("yes_ask_dollars")))
    return fresh


def poly_cross_check(rows):
    stats = Counter()
    by_et = {r["et"]: r for r in rows}
    games = [r for r in rows if r["s"] in GAME_LEAGUES]
    pool = sorted((r for r in rows if r["cat"] in POLY_CATS and r["s"] not in GAME_LEAGUES and not r["lad"]),
                  key=lambda r: -r["oi"])[:POLY_TOP_N]
    stats["events searched"] = len(pool); stats["game events looked up"] = len(games)
    with ThreadPoolExecutor(6) as ex:
        found = list(ex.map(lambda r: (r, psearch(query_for(r))), pool))
        game_rows = list(ex.map(lambda r: (r, match_game(r)), games))
    for r, pes in found:
        r["pm"] = match_search(r, pes)
    for r, ms in game_rows:
        r["pm"] = ms
    matched = [m for r in rows for m in r["pm"]]
    fresh = kalshi_refresh({m["t"] for m in matched}) if matched else {}
    stats["kalshi refresh calls"] = (len({m["t"] for m in matched}) + 49) // 50
    for r in rows:
        keep = []
        for m in r["pm"]:
            mk = next(x for x in r["mk"] if x["t"] == m["t"])
            kb, ka = fresh.get(m["t"], (mk["b"], mk["a"]))
            if ka <= 0 or ka >= 1 or kb <= 0:  # book emptied since snapshot
                continue
            m.update(kb=round(kb, 3), ka=round(ka, 3), km=round((kb + ka) / 2, 3), fr=m["t"] in fresh)
            m["gap"] = round(m["pmid"] - m["km"], 3)
            m["edge"] = round(max(m["pmid"] - ka, kb - m["pmid"]), 3)  # >0: Polymarket mid is outside Kalshi's spread
            m["side"] = "YES" if m["pmid"] - ka >= kb - m["pmid"] else "NO"
            keep.append(m)
        r["pm"] = keep
    stats["matched markets"] = sum(len(r["pm"]) for r in rows)
    stats["matched events"] = sum(1 for r in rows if r["pm"])
    return stats


now_ts = time.time()


def main():
    no_poly = "--no-poly" in sys.argv
    events = json.loads((DATA / "open_events_raw.json").read_text())
    tax = {r["series"]: r for r in csv.DictReader((DATA / "kalshi_open_series_taxonomy.csv").open())}
    snap = datetime.fromtimestamp((DATA / "open_events_raw.json").stat().st_mtime).astimezone()
    rows, excluded = build_universe(events, tax, now_ts)
    pstats = Counter() if no_poly else poly_cross_check(rows)
    # trim payload: keep the most-open markets per card, but never drop a matched one
    for r in rows:
        matched = {m["t"] for m in r["pm"]}
        top = r["mk"][:MAX_MARKETS_PER_CARD]
        extra = [m for m in r["mk"][MAX_MARKETS_PER_CARD:] if m["t"] in matched]
        r["more"] = r["n"] - len(top) - len(extra)
        r["mk"] = top + extra
        for k in ("freq", "stitle"): r.pop(k, None)
    rows.sort(key=lambda r: (-r["br"], -r["oi"]))
    tiers = Counter(r["tier"] for r in rows)
    out = dict(
        rows=rows, fv=[dict(id=a, n=b, w=c, u=d) for a, b, c, d, _ in FV],
        tiers=[dict(n=n, br=b) for _, n, b in TIERS], horizons=HORIZONS,
        snap=snap.strftime("%b %d, %Y %I:%M %p %Z"),
        built=datetime.now().astimezone().strftime("%b %d, %Y %I:%M %p %Z"),
        excluded=dict(excluded), pstats=dict(pstats), poly=not no_poly)
    blob = json.dumps(out, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    SITE.mkdir(exist_ok=True)
    html = (ROOT / "templates" / "lowliq.html").read_text().replace("__DATA__", blob)
    (SITE / "lowliq.html").write_text(html)
    try:
        MEDIA.parent.mkdir(parents=True, exist_ok=True); shutil.copyfile(SITE / "lowliq.html", MEDIA)
    except Exception as ex:
        print("media copy failed:", ex)
    nm = sum(r["n"] for r in rows)
    print(f"events {len(rows)} (markets {nm}) by tier: " + ", ".join(f"{TIERS[t][1]}={tiers[t]}" for t in sorted(tiers)))
    print("markets by tier: " + ", ".join(f"{TIERS[t][1]}={sum(r['n'] for r in rows if r['tier'] == t)}" for t in sorted(tiers)))
    print(f"with fair-value source: {sum(1 for r in rows if r['fv'] >= 0)} events")
    print("excluded:", dict(excluded))
    print("polymarket:", dict(pstats))
    print(f"wrote {SITE / 'lowliq.html'} ({len(html) / 1e6:.1f} MB) and {MEDIA}")


if __name__ == "__main__":
    main()
