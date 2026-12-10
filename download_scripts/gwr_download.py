#!/usr/bin/env python3
"""
India-WRIS Ground Water Resources (GWR) bulk downloader.

The WRIS site is an Angular single-page app, so the data comes from background
JSON API calls (not from the HTML). This script has two modes:

  1) python gwr_download.py discover
       Opens the page in a real browser, records every API call the page makes while
       you click through State / Year selections, and saves them to discovered_calls.json.
       Use that to fill in the CONFIG block below.

  2) python gwr_download.py download
       Loops over every state/UT x year using the CONFIG block and saves
       raw JSON + CSV per combination, then a combined CSV. Safe to re-run (resumes).

Install:  pip install requests pandas playwright && playwright install chromium
"""
import json
import sys
import time
from pathlib import Path

import pandas as pd
import requests

# ----------------------------------------------------------------------------
# CONFIG  -- fill these from discovered_calls.json (see `discover` mode)
# ----------------------------------------------------------------------------
PAGE_URL = "https://indiawris.gov.in/wris/#/GWResources"

# Endpoint that returns the list of states/UTs (leave None to use STATES below)
STATES_ENDPOINT = None          # e.g. "https://indiawris.gov.in/....../getStates"
STATES_METHOD = "GET"
STATES_KEY = None               # JSON key holding the name/code, e.g. "stateName"

# Fallback manual list (used when STATES_ENDPOINT is None)
STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa",
    "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala",
    "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram", "Nagaland",
    "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana", "Tripura",
    "Uttar Pradesh", "Uttarakhand", "West Bengal",
    "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir",
    "Ladakh", "Lakshadweep", "Puducherry",
]

# Years of assessment (adjust to whatever the site's dropdown offers)
YEARS = ["2004", "2009", "2011", "2013", "2017", "2020", "2022", "2023", "2024", "2025"]

# The data endpoint. Use {state} and {year} placeholders in URL / params / body.
DATA_ENDPOINT = "https://indiawris.gov.in/REPLACE_WITH_DISCOVERED_PATH"
DATA_METHOD = "POST"            # "GET" or "POST"
DATA_PARAMS = {}                # query-string params, e.g. {"stateName": "{state}", "year": "{year}"}
DATA_BODY = {}                  # JSON body (POST), e.g. {"stateName": "{state}", "year": "{year}"}
DATA_BODY_AS_FORM = False       # True if the site sends form-encoded instead of JSON
RECORDS_KEY = None              # key where the rows live in the response, or None if it's a list

OUT_DIR = Path("gwr_data")
DELAY_SEC = 1.0                 # be polite to the server
RETRIES = 3
VERIFY_SSL = True               # set False only if you hit certificate errors
HEADERS = {
    "User-Agent": "Mozilla/5.0 (research script)",
    "Accept": "application/json, text/plain, */*",
    "Origin": "https://indiawris.gov.in",
    "Referer": "https://indiawris.gov.in/",
}
# ----------------------------------------------------------------------------


def discover():
    from playwright.sync_api import sync_playwright

    calls = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()

        def on_response(resp):
            req = resp.request
            if req.resource_type not in ("xhr", "fetch"):
                return
            try:
                body = resp.text()[:1500]
            except Exception:
                body = ""
            calls.append({
                "method": req.method,
                "url": req.url,
                "post_data": req.post_data,
                "status": resp.status,
                "response_preview": body,
            })
            print(f"[{req.method}] {resp.status} {req.url}")

        page.on("response", on_response)
        page.goto(PAGE_URL)
        print("\nIn the browser: pick a state, year, and any other filters so the data loads.")
        print("Try 2-3 different states/years. Then come back here and press Enter.")
        input()
        browser.close()

    Path("discovered_calls.json").write_text(json.dumps(calls, indent=2))
    print(f"Saved {len(calls)} calls to discovered_calls.json")
    print("Find the call that returns the GWR table, then copy its URL/method/params into CONFIG.")


def _fill(obj, state, year):
    """Recursively substitute {state}/{year} placeholders."""
    if isinstance(obj, dict):
        return {k: _fill(v, state, year) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, state, year) for v in obj]
    if isinstance(obj, str):
        return obj.replace("{state}", state).replace("{year}", year)
    return obj


def _request(session, method, url, params=None, body=None, form=False):
    last = None
    for attempt in range(1, RETRIES + 1):
        try:
            kwargs = dict(params=params, headers=HEADERS, timeout=60, verify=VERIFY_SSL)
            if method == "POST":
                kwargs["data" if form else "json"] = body
            r = session.request(method, url, **kwargs)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * attempt)
    raise last


def get_states(session):
    if not STATES_ENDPOINT:
        return STATES
    data = _request(session, STATES_METHOD, STATES_ENDPOINT)
    if STATES_KEY:
        return [row[STATES_KEY] for row in data]
    return data


def download():
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "raw").mkdir(exist_ok=True)
    session = requests.Session()
    states = get_states(session)
    frames, failed = [], []

    for state in states:
        for year in YEARS:
            tag = f"{state.replace(' ', '_')}_{year}"
            raw_path = OUT_DIR / "raw" / f"{tag}.json"

            if raw_path.exists():
                data = json.loads(raw_path.read_text())
            else:
                try:
                    data = _request(
                        session, DATA_METHOD, DATA_ENDPOINT,
                        params=_fill(DATA_PARAMS, state, year) or None,
                        body=_fill(DATA_BODY, state, year) or None,
                        form=DATA_BODY_AS_FORM,
                    )
                except Exception as e:  # noqa: BLE001
                    print(f"FAIL {state} {year}: {e}")
                    failed.append((state, year, str(e)))
                    continue
                raw_path.write_text(json.dumps(data))
                time.sleep(DELAY_SEC)

            rows = data.get(RECORDS_KEY, []) if (RECORDS_KEY and isinstance(data, dict)) else data
            if not rows:
                print(f"empty {state} {year}")
                continue
            df = pd.json_normalize(rows)
            df.insert(0, "year", year)
            df.insert(0, "state", state)
            df.to_csv(OUT_DIR / f"{tag}.csv", index=False)
            frames.append(df)
            print(f"ok   {state} {year}: {len(df)} rows")

    if frames:
        pd.concat(frames, ignore_index=True).to_csv(OUT_DIR / "gwr_all.csv", index=False)
        print(f"\nCombined file: {OUT_DIR / 'gwr_all.csv'}")
    if failed:
        pd.DataFrame(failed, columns=["state", "year", "error"]).to_csv(OUT_DIR / "failed.csv", index=False)
        print(f"{len(failed)} failures logged to failed.csv (re-run to retry them)")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "discover":
        discover()
    elif mode == "download":
        download()
    else:
        print(__doc__)
