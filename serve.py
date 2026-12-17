"""Refresh Kalshi data, rebuild the market map, and serve it on localhost.

    python3 serve.py              # refresh + build + serve on http://localhost:8765
    python3 serve.py --no-refresh # reuse the last pull
    python3 serve.py --port 9000
"""
import argparse, functools, http.server, subprocess, sys, webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-refresh", action="store_true")
    ap.add_argument("--no-open", action="store_true")
    a = ap.parse_args()
    py = [sys.executable, "-I"]
    have_data = (ROOT / "data" / "open_events_raw.json").exists()
    if a.no_refresh and have_data:
        subprocess.run(py + [str(ROOT / "scripts/kalshi_taxonomy.py")], check=True)
    else:
        print("Pulling every open Kalshi market (about 30-60s)...")
        subprocess.run(py + [str(ROOT / "scripts/kalshi_taxonomy.py"), "--refresh"], check=True)
    subprocess.run(py + [str(ROOT / "scripts/build_site.py")], check=True)
    subprocess.run(py + [str(ROOT / "scripts/build_movers.py")], check=True)
    subprocess.run(py + [str(ROOT / "scripts/build_lowliq.py")], check=True)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT / "site"))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", a.port), handler)
    url = f"http://localhost:{a.port}"
    print(f"Serving {url}  (also /movers.html, /lowliq.html, /calibration.html once built)  (Ctrl+C to stop)")
    if not a.no_open:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
