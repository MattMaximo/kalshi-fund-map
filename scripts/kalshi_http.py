"""Shared rate-limited GET for Kalshi's public API.

Kalshi's basic tier allows ~20 reads/sec per IP. Each process gets its own budget (RATE);
keep the sum across concurrently running scripts under ~18/sec.
get() returns parsed JSON, None for 400/404, and raises KalshiError when retries run out,
so callers never mistake a throttled request for an empty result.
"""
import json, os, threading, time, urllib.error, urllib.request

RATE = float(os.environ.get("KALSHI_RATE", "8"))
_lock = threading.Lock(); _next = [0.0]


class KalshiError(RuntimeError):
    pass


def _wait():
    with _lock:
        now = time.monotonic()
        t = max(now, _next[0]); _next[0] = t + 1.0 / RATE
    if t > now:
        time.sleep(t - now)


def get(u, tries=10):
    for i in range(tries):
        _wait()
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
            return json.loads(urllib.request.urlopen(req, timeout=60).read(), strict=False)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404):
                return None
            time.sleep(min(30, 2 * (i + 1)))
        except Exception:
            time.sleep(min(30, 2 * (i + 1)))
    raise KalshiError(u)
