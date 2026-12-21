"""
collect_velov.py
Collects real-time Vélo'v station status from DataGrandLyon at a fixed interval
and appends it to one CSV file per day.

Usage:
    python collect_velov.py                 # every 10 minutes (default)
    python collect_velov.py --interval 5    # every 5 minutes
    python collect_velov.py --once          # one snapshot, to test
    python collect_velov.py --once --snapshot-files   # used by GitHub Actions

Output: data/raw/velov_YYYY-MM-DD.csv
Log:    data/raw/collector.log

Data source: DataGrandLyon, dataset jcd_jcdecaux.jcdvelov
Licence: Licence Ouverte / Open Licence 2.0 (check before publishing)
"""

import argparse
import csv
import gzip
import json
import logging
import os
import time
from datetime import datetime, timezone

import requests

URL = "https://download.data.grandlyon.com/ws/rdata/jcd_jcdecaux.jcdvelov/all.json"
PARAMS = {"maxfeatures": -1, "start": 1}
OUT_DIR = os.path.join("data", "raw")
SNAPSHOT_FILES = False   # set by --snapshot-files

# Columns we want first in the CSV (if they exist in the API answer).
# Any other column the API returns is kept too, after these.
PREFERRED = [
    "collected_at_utc",       # when THIS script took the snapshot
    "number",                 # station id
    "name",
    "lat", "lng",
    "status",
    "bike_stands",            # station capacity
    "available_bikes",
    "available_bike_stands",
    "bikes", "stands",
    "electricalBikes",
    "mechanicalBikes",
    "electricalInternalBatteryBikes",
    "electricalRemovableBatteryBikes",
    "last_update",            # when the STATION last updated (important!)
]


def flatten(d, parent=""):
    """Turn nested dicts like {'totalStands': {'availabilities': {'bikes': 3}}}
    into flat keys like 'totalStands.availabilities.bikes'."""
    out = {}
    for k, v in d.items():
        key = f"{parent}.{k}" if parent else k
        if isinstance(v, dict):
            out.update(flatten(v, key))
        elif isinstance(v, list):
            out[key] = json.dumps(v, ensure_ascii=False)
        else:
            out[key] = v
    return out


def short_names(row):
    """Also expose the last part of nested keys, e.g. 'electricalBikes',
    so the column names stay simple. Does not overwrite existing keys."""
    extra = {}
    for k, v in row.items():
        if "." in k:
            last = k.split(".")[-1]
            if last not in row and last not in extra:
                extra[last] = v
    row.update(extra)
    return row


def fetch_snapshot():
    # short connect timeout: a dead connection fails fast and we retry sooner
    r = requests.get(URL, params=PARAMS, timeout=(10, 60))
    r.raise_for_status()
    data = r.json()

    # The API answers either {"values": [...]} or GeoJSON {"features": [...]}
    if "values" in data:
        records = data["values"]
    elif "features" in data:
        records = []
        for f in data["features"]:
            rec = dict(f.get("properties", {}))
            coords = (f.get("geometry") or {}).get("coordinates")
            if coords:
                rec.setdefault("lng", coords[0])
                rec.setdefault("lat", coords[1])
            records.append(rec)
    else:
        raise ValueError(f"Unknown answer format, keys: {list(data)[:10]}")

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = []
    for rec in records:
        row = short_names(flatten(rec))
        row["collected_at_utc"] = now
        rows.append(row)
    return rows


def save_snapshot_file(rows):
    """One small gzipped CSV per snapshot: data/raw/YYYY-MM-DD/HHMM.csv.gz
    (used on GitHub Actions, so the repository does not grow too fast)."""
    now = datetime.now(timezone.utc)
    folder = os.path.join(OUT_DIR, now.strftime("%Y-%m-%d"))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, now.strftime("%H%M") + ".csv.gz")

    all_keys = set().union(*(r.keys() for r in rows))
    columns = [c for c in PREFERRED if c in all_keys]
    columns += sorted(all_keys - set(columns))

    with gzip.open(path, "wt", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def save(rows):
    if SNAPSHOT_FILES:
        return save_snapshot_file(rows)
    os.makedirs(OUT_DIR, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = os.path.join(OUT_DIR, f"velov_{day}.csv")

    all_keys = set().union(*(r.keys() for r in rows))
    columns = [c for c in PREFERRED if c in all_keys]
    columns += sorted(all_keys - set(columns))

    # If the file already exists, keep its header (new keys go to the end).
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8") as f:
            header = next(csv.reader(f), [])
        new_cols = [c for c in columns if c not in header]
        if new_cols:
            logging.warning("New columns ignored for today's file: %s", new_cols)
        columns = header

    write_header = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, extrasaction="ignore")
        if write_header:
            w.writeheader()
        w.writerows(rows)
    return path


def collect_once():
    waits = [5, 10, 20, 30, 45, 60]                # pauses between tries (seconds)
    for attempt in range(len(waits) + 1):          # up to 7 tries, about 4 minutes
        try:
            rows = fetch_snapshot()
            path = save(rows)
            logging.info("Saved %d stations -> %s", len(rows), path)
            return True
        except Exception as e:
            logging.error("Attempt %d failed: %s", attempt + 1, e)
            if attempt < len(waits):
                time.sleep(waits[attempt])
    logging.error("GAP: snapshot missed at %s", datetime.now(timezone.utc).isoformat())
    return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--interval", type=float, default=10, help="minutes between snapshots")
    p.add_argument("--once", action="store_true", help="take one snapshot and stop")
    p.add_argument("--snapshot-files", action="store_true",
                   help="one gzipped file per snapshot (for GitHub Actions)")
    args = p.parse_args()

    global SNAPSHOT_FILES
    SNAPSHOT_FILES = args.snapshot_files

    os.makedirs(OUT_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(os.path.join(OUT_DIR, "collector.log")),
                  logging.StreamHandler()],
    )

    if args.once:
        ok = collect_once()
        # exit code 1 makes the GitHub run red, so a missed snapshot is visible
        raise SystemExit(0 if ok else 1)

    period = args.interval * 60
    logging.info("Collector started, every %.1f min. Stop with Ctrl+C.", args.interval)
    while True:
        start = time.time()
        collect_once()
        # keep a regular rhythm (e.g. exactly every 10 min)
        time.sleep(max(0, period - (time.time() - start)))


if __name__ == "__main__":
    main()
