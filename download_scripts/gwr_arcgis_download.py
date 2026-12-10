#!/usr/bin/env python3
"""
Download India-WRIS Ground Water Resource (GWR) data from the ArcGIS map services
that the GWResources page uses.

Usage:
    python gwr_arcgis_download.py            # download everything
    python gwr_arcgis_download.py --list     # just list layers per year and row counts

For every year in YEARS it:
  1. reads the MapServer metadata to find all layers/tables,
  2. downloads every layer fully (where=1=1, paginated, attributes only),
  3. writes gwr_data/GWR<year>/<layerId>_<name>.csv
  4. writes gwr_data/gwr_all_layers.csv (all layers stacked, with year/layer columns)

Safe to re-run: finished layers are skipped.
"""
import re
import sys
import time
from pathlib import Path

import pandas as pd
import requests

BASE = "https://arc.indiawris.gov.in/server/rest/services/NWIC"
YEARS = [2011, 2013, 2017, 2020]      # services seen on the page
SERVICE = "GWR{year}_CGWB"
OUT = Path("gwr_data")
GEOMETRY = False                       # True also downloads polygons (much bigger)
DELAY = 0.5
RETRIES = 4
HEADERS = {"User-Agent": "Mozilla/5.0 (research script)", "Referer": "https://indiawris.gov.in/"}

session = requests.Session()
session.headers.update(HEADERS)


def get(url, **params):
    params.setdefault("f", "json")
    last = None
    for i in range(1, RETRIES + 1):
        try:
            r = session.get(url, params=params, timeout=90)
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and "error" in data:
                raise RuntimeError(data["error"])
            return data
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * i)
    raise last


def safe(name):
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")[:60]


def list_layers(service_url):
    meta = get(service_url)
    items = []
    for kind in ("layers", "tables"):
        for l in meta.get(kind, []):
            if l.get("subLayerIds"):      # group layer, no data of its own
                continue
            items.append((l["id"], l["name"], kind))
    return items


def count_rows(layer_url):
    return get(layer_url + "/query", where="1=1", returnCountOnly="true")["count"]


def fetch_layer(layer_url):
    info = get(layer_url)
    page = min(int(info.get("maxRecordCount") or 1000), 1000)
    total = count_rows(layer_url)
    oid_field = next(
        (f["name"] for f in info.get("fields", []) if f.get("type") == "esriFieldTypeOID"),
        "OBJECTID",
    )
    rows, offset = [], 0
    while offset < total:
        data = get(
            layer_url + "/query",
            where="1=1",
            outFields="*",
            returnGeometry="true" if GEOMETRY else "false",
            orderByFields=oid_field,
            resultOffset=offset,
            resultRecordCount=page,
        )
        feats = data.get("features", [])
        if not feats:
            break
        rows.extend(f["attributes"] for f in feats)
        offset += len(feats)
        time.sleep(DELAY)
    return pd.DataFrame(rows), total


def main():
    list_only = "--list" in sys.argv
    OUT.mkdir(exist_ok=True)
    combined = {}

    for year in YEARS:
        svc = f"{BASE}/{SERVICE.format(year=year)}/MapServer"
        try:
            layers = list_layers(svc)
        except Exception as e:  # noqa: BLE001
            print(f"[{year}] cannot read service: {e}")
            continue
        print(f"\n[{year}] {len(layers)} layers")
        ydir = OUT / f"GWR{year}"
        ydir.mkdir(exist_ok=True)

        for lid, name, kind in layers:
            layer_url = f"{svc}/{lid}"
            try:
                n = count_rows(layer_url)
            except Exception as e:  # noqa: BLE001
                print(f"  {lid:>3} {name}: count failed ({e})")
                continue
            print(f"  {lid:>3} {name}: {n} rows")
            if list_only:
                continue

            path = ydir / f"{lid}_{safe(name)}.csv"
            if path.exists():
                df = pd.read_csv(path)
            else:
                try:
                    df, _ = fetch_layer(layer_url)
                except Exception as e:  # noqa: BLE001
                    print(f"      FAILED: {e}")
                    continue
                if df.empty:
                    continue
                df.to_csv(path, index=False)
                print(f"      saved {path} ({len(df)} rows)")

            d = df.copy()
            d.insert(0, "src_year", year)      # 'year' etc. may already exist in the data
            combined.setdefault((lid, name.strip()), []).append(d)

    # one combined file per layer, all assessment years stacked
    for (lid, name), frames in combined.items():
        p = OUT / f"ALL_YEARS_{lid}_{safe(name)}.csv"
        pd.concat(frames, ignore_index=True).to_csv(p, index=False)
        print(f"Combined: {p}")


if __name__ == "__main__":
    main()