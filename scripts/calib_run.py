"""Run the whole calibration study: collect -> price -> analyze. Resumable; rerun to continue.

    python3 -I scripts/calib_run.py
"""
import os, subprocess, sys
from pathlib import Path

S = Path(__file__).resolve().parent
env = dict(os.environ, KALSHI_RATE=os.environ.get("KALSHI_RATE", "16"))
for step in ("calib_collect.py", "calib_prices.py", "calib_analyze.py"):
    print(f"== {step}", flush=True)
    subprocess.run([sys.executable, "-I", str(S / step)], check=True, env=env)
