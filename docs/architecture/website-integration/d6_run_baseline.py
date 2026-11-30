"""Run the existing disposable PostgreSQL runner with current env parity.

Credentials remain in process memory; no env file is copied to the snapshot.
Usage: python d6_run_baseline.py SNAPSHOT REPORT [TEST_LABEL ...]
"""
import os
from pathlib import Path
import runpy
import sys

root = Path(__file__).resolve().parents[3]
for raw in (root / ".env").read_text(encoding="utf-8").splitlines():
    line = raw.strip()
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))
runner = Path(__file__).with_name("run_catalog_security_checks.py")
sys.argv = [str(runner), "--run-isolated", *sys.argv[1:]]
runpy.run_path(str(runner), run_name="__main__")
