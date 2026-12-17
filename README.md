# Kalshi fund market map

A browsable, Kalshi-style map of every open [Kalshi](https://kalshi.com) market, re-sorted into fund-relevant buckets and filtered to what a fund would actually trade.

## Run it

Python 3.9+ only, no dependencies.

```bash
git clone https://github.com/MattMaximo/kalshi-fund-map.git
cd kalshi-fund-map
python3 serve.py
```

This pulls every open market from Kalshi's public API (no account needed, ~30–60s), rebuilds the page and opens `http://localhost:8765`.

- Big movers dashboard: `http://localhost:8765/movers.html` (biggest 24h and 7-day odds swings, noise-filtered)
- Low-liquidity screen: `/lowliq.html` (thin markets where Kalshi's own research finds prices are least reliable, tagged with an outside fair-value source, plus a Polymarket cross-check)
- Calibration study: run `python3 -I scripts/calib_run.py` once (slow: hours; resumable), then open `/calibration.html`
- `python3 serve.py --no-refresh`: reuse the last pull (instant)
- `python3 serve.py --port 9000`: use a different port

## What's in it

- **Buckets:** Elections & politics · Markets & assets · Company & industry · Macro & rates · Policy & regulation · Science, health & climate · Geopolitics, each with subcategories.
- **Framing:** each market is bucketed by what it's economically exposed to, not by Kalshi's label (e.g. a sports-labelled franchise sale is a company market).
- **Scope rules:** Sports, Entertainment and Climate are included only when the outcome is economic (franchise sales, relocations, stadiums, labor deals, host cities, sales, streams, charts, views, game/console releases, auctions, catastrophe risk, drought, energy, ski snow, global temperature records, Oscar Best Picture). Games, player stats, other awards, critics scores, casting, movie/TV release dates and daily city weather are excluded. Everything else, including all elections and politics, is included.
- **Cards** show each series' busiest event and its top outcomes with prices, open interest, 24h volume and a link to the live market.

## Files

- `scripts/kalshi_taxonomy.py [--refresh]`: pulls `/series` and `/events?status=open` from `https://api.elections.kalshi.com/trade-api/v2`, then classifies them with keyword rules (`R`, `SCOPE_IN`, `SCOPE_IN_SERIES`). Writes `data/kalshi_open_series_taxonomy.csv` (all series, tagged in/out) and `data/kalshi_in_scope.csv`.
- `scripts/build_site.py`: builds `site/index.html` from `templates/index.html`.
- `scripts/build_movers.py`: builds `site/movers.html` from the same pull plus Kalshi's batch candlestick endpoint (8 days of daily bid/ask).
- `serve.py`: refresh, build both pages, serve.

Kalshi structure: Category → Series (recurring template) → Event → Market (one YES/NO contract). Classification is keyword-based, so a few markets will be misfiled; fix the rules in `kalshi_taxonomy.py`, not the CSV.

Kalshi also has an official MCP server for AI assistants: `https://api.elections.kalshi.com/mcp` (public tools need no login).
