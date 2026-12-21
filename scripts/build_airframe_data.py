"""Build the bundled airframe reference database.

Source: OpenSky Network aircraft database (public CSV snapshot):
    https://opensky-network.org/datasets/metadata/aircraftDatabase.csv

Selection:
  * every Swiss-registered aircraft (``HB-*``) with a known aircraft type
  * every aircraft operated by SWISS / Swissair (operator ICAO ``SWR``)

The file is a local, instant lookup index for registering SWISS airframes.
Photos and fresher operator/owner data are added on demand from ADSBDB and
Planespotters when an airframe is looked up online.

Run manually when refreshing the data:
    .\\.venv\\Scripts\\python.exe scripts\\build_airframe_data.py
    .\\.venv\\Scripts\\python.exe scripts\\build_airframe_data.py --source path\\to\\aircraftDatabase.csv
Output: app/data/airframes.json.gz
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from app.swiss_fleet import AIRLINES  # noqa: E402

OUT_PATH = ROOT / "app" / "data" / "airframes.json.gz"
FLEET_PHOTOS_PATH = ROOT / "app" / "data" / "swiss_fleet_photos.json"
OPENSKY_URL = "https://opensky-network.org/datasets/metadata/aircraftDatabase.csv"
DATA_VERSION = "2026-12-20d"

SKIP_TYPES = {"", "GLID", "BALL", "DISC", "ZZZZ", "VENT", "ULAC", "GYRO", "PARA"}

FIELDS = (
    "reg",
    "icao24",
    "manufacturer",
    "model",
    "type_icao",
    "msn",
    "line_number",
    "operator",
    "operator_icao",
    "owner",
    "registered",
    "built",
    "first_flight",
    "engines",
    "aircraft_type",
    "country",
)

# Aircraft delivered after the OpenSky CSV snapshot (A350s, newer A320neo /
# A321neo deliveries). Details from Flightradar24 / SpottingLog (Dec 2026).
_EXTRA_FLEET = [
    # (reg, icao24, type_icao, model, msn, engines)
    ("HB-IFA", "4b15a2", "A359", "A350-941", "737", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IFB", "4b15a3", "A359", "A350-941", "748", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IFC", "4b15a4", "A359", "A350-941", "794", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IFD", "4b15a5", "A359", "A350-941", "", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-JDG", "4b1818", "A20N", "A320-271N", "11911", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDH", "4b1819", "A20N", "A320-271N", "12338", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDI", "4b181a", "A20N", "A320-271N", "12379", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDJ", "4b181b", "A20N", "A320-271N", "12470", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDK", "4b181c", "A20N", "A320-271N", "12565", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDL", "4b181d", "A20N", "A320-271N", "13107", "2 x Pratt & Whitney PW1127G"),
    ("HB-JDM", "4b181e", "A20N", "A320-271N", "", "2 x Pratt & Whitney PW1127G"),
    ("HB-JPD", "4b194d", "A21N", "A321-271NX", "", "2 x Pratt & Whitney PW1133G"),
    ("HB-JPE", "4b194e", "A21N", "A321-271NX", "", "2 x Pratt & Whitney PW1133G"),
    ("HB-JPF", "4b194f", "A21N", "A321-271NX", "", "2 x Pratt & Whitney PW1133G"),
    ("HB-JPG", "4b1950", "A21N", "A321-271NX", "", "2 x Pratt & Whitney PW1133G"),
    ("HB-JPH", "4b1951", "A21N", "A321-271NX", "", "2 x Pratt & Whitney PW1133G"),
    # Edelweiss Air A350-900s (delivered 2025-2026)
    ("HB-IHA", "4b15d6", "A359", "A350-941", "35", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IHB", "4b15d7", "A359", "A350-941", "45", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IHC", "4b15d8", "A359", "A350-941", "79", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IHD", "4b15d9", "A359", "A350-941", "226", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IHE", "4b15da", "A359", "A350-941", "245", "2 x Rolls-Royce Trent XWB-84"),
    ("HB-IHF", "4b15db", "A359", "A350-941", "363", "2 x Rolls-Royce Trent XWB-84"),
    # Helvetic Airways Embraer deliveries not in the OpenSky snapshot
    ("HB-JVY", "4b19fe", "E190", "ERJ 190-100 LR", "", "2 x GE CF34-10E5"),
    ("HB-JVA", "4b19e6", "E195", "ERJ 195AR", "", "2 x GE CF34-10E6"),
    ("HB-JVJ", "4b19ef", "E195", "ERJ 195AR", "", "2 x GE CF34-10E6"),
    ("HB-JVW", "4b19fc", "E195", "ERJ 195AR", "", "2 x GE CF34-10E6"),
    ("HB-JVZ", "4b19ff", "E195", "ERJ 195AR", "", "2 x GE CF34-10E6"),
    ("HB-AZM", "4b0296", "E295", "E195-E2", "", "2 x Pratt & Whitney PW1900G"),
]

EXTRA_AIRFRAMES = [
    {
        "reg": reg,
        "icao24": icao24,
        "manufacturer": "Airbus",
        "model": model,
        "type_icao": type_icao,
        "msn": msn,
        "line_number": "",
        "operator": "Swiss International Air Lines",
        "operator_icao": "SWR",
        "owner": "Swiss International Air Lines Ltd.",
        "registered": "",
        "built": "",
        "first_flight": "",
        "engines": engines,
        "aircraft_type": "L2J",
        "country": "Switzerland",
        "source": "Flightradar24 / SpottingLog",
    }
    for reg, icao24, type_icao, model, msn, engines in _EXTRA_FLEET
]

# Fields OpenSky is missing for some of the seeded SWISS examples; only used
# to fill blanks, never to overwrite data present in the source snapshot.
MANUAL_FILL = {
    "HB-IJB": {
        "operator": "Swiss International Air Lines",
        "operator_icao": "SWR",
        "built": "1995-06-20",
        "first_flight": "1995-06-20",
        "engines": "SNECMA CFM56-5B4/P",
    },
}


def clean(value) -> str:
    return str(value or "").strip()


def from_csv_row(raw: dict) -> dict:
    reg = clean(raw.get("registration")).upper()
    type_icao = clean(raw.get("typecode")).upper()
    item = {
        "reg": reg,
        "icao24": clean(raw.get("icao24")).lower(),
        "manufacturer": clean(raw.get("manufacturername") or raw.get("manufacturericao")),
        "model": clean(raw.get("model")),
        "type_icao": type_icao,
        "msn": clean(raw.get("serialnumber")),
        "line_number": clean(raw.get("linenumber")),
        "operator": clean(raw.get("operator")),
        "operator_icao": clean(raw.get("operatoricao")).upper(),
        "owner": clean(raw.get("owner")),
        "registered": clean(raw.get("registered")),
        "built": clean(raw.get("built")),
        "first_flight": clean(raw.get("firstflightdate")),
        "engines": clean(raw.get("engines")),
        "aircraft_type": clean(raw.get("icaoaircrafttype")).upper(),
        "country": "Switzerland" if reg.startswith("HB-") else "",
    }
    for key, value in MANUAL_FILL.get(reg, {}).items():
        if not item.get(key):
            item[key] = value
    return item


def score(item: dict, is_swr: bool) -> int:
    filled = sum(1 for key in FIELDS if item.get(key))
    return (
        filled
        + (4 if "swiss international" in item["operator"].lower() else 0)
        + (2 if "swissair" in item["operator"].lower() else 0)
        + (3 if is_swr else 0)
        + (1 if item.get("msn") else 0)
    )


def build(rows: list[dict]) -> list[dict]:
    selected: dict[str, tuple[int, dict]] = {}
    for raw in rows:
        reg = clean(raw.get("registration")).upper()
        if not reg:
            continue
        is_hb = reg.startswith("HB-")
        operator = clean(raw.get("operator"))
        operator_icao = clean(raw.get("operatoricao")).upper()
        is_swr = operator_icao == "SWR" or "swiss international" in operator.lower()
        if not (is_hb or is_swr):
            continue
        item = from_csv_row(raw)
        if item["type_icao"] in SKIP_TYPES:
            continue
        rank = score(item, is_swr)
        previous = selected.get(reg)
        if previous is None or rank > previous[0]:
            selected[reg] = (rank, item)
    selected_regs = {item["reg"] for _, item in selected.values()}
    for extra in EXTRA_AIRFRAMES:
        if extra["reg"] not in selected_regs:
            selected[extra["reg"]] = (score(extra, True), dict(extra))
    items = [item for _, item in sorted(selected.values(), key=lambda pair: pair[1]["reg"])]
    # Keep operator data in sync with the current SWISS / Edelweiss / Helvetic fleets.
    operator_by_reg = {
        reg: (airline.get("operator") or airline["name"], airline["icao"])
        for airline in AIRLINES
        for reg, *_rest in airline["fleet"]
    }
    for item in items:
        operator = operator_by_reg.get(item["reg"])
        if operator:
            item["operator"], item["operator_icao"] = operator
            item["country"] = "Switzerland"
    # Fleet photos collected from the public Planespotters photo API
    # (scripts/build_airframe_data.py data asset; credit + link kept per photo).
    if FLEET_PHOTOS_PATH.exists():
        photos = json.loads(FLEET_PHOTOS_PATH.read_text(encoding="utf-8"))
        for item in items:
            photo = photos.get(item["reg"])
            if photo:
                item.update(photo)
                base_source = item.get("source") or "OpenSky Network"
                if "Planespotters" not in base_source:
                    item["source"] = f"{base_source} + Planespotters"
    return items


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", help="existing aircraftDatabase.csv (skips download)")
    args = parser.parse_args()

    source = args.source or os.path.join(
        os.environ.get("TEMP", "/tmp"), "aircraftDatabase.csv"
    )
    if args.source:
        with open(source, encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        source_note = "OpenSky Network"
    else:
        print(f"Downloading {OPENSKY_URL} â€¦")
        response = httpx.get(OPENSKY_URL, timeout=240, follow_redirects=True)
        response.raise_for_status()
        rows = list(csv.DictReader(io.StringIO(response.text)))
        source_note = "OpenSky Network"

    airframes = build(rows)
    payload = {
        "version": DATA_VERSION,
        "source": source_note,
        "source_url": "https://opensky-network.org/data/aircraft",
        "airframes": airframes,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    with gzip.open(OUT_PATH, "wb", compresslevel=9) as handle:
        handle.write(raw)
    print(f"Wrote {len(airframes)} airframes to {OUT_PATH} ({OUT_PATH.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()

