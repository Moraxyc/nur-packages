#!/usr/bin/env python3
"""Add IATA city and airport codes to cities.json.

Code data: OpenTravelData optd_por_public.csv, licensed CC-BY-4.0.
https://github.com/opentraveldata/opentraveldata
"""

import csv
import io
import json
import math
import sys
import unicodedata
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

OPTD_REV = "f1bc11d20089136d6717659b02a4fcfcba500796"
OPTD_URL = f"https://raw.githubusercontent.com/opentraveldata/opentraveldata/{OPTD_REV}/opentraveldata/optd_por_public.csv"
CITIES = Path(__file__).resolve().parent.parent / "cities.json"
# cities.json keeps one city per "CC Name" key, so a same-named town elsewhere
# in the country must not receive the codes.
MAX_DISTANCE_KM = 30


def normalize(name):
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return "".join(ch for ch in ascii_name.lower() if ch.isalnum())


def distance_km(lat1, lng1, lat2, lng2):
    lat1, lng1, lat2, lng2 = map(math.radians, map(float, (lat1, lng1, lat2, lng2)))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def load_optd():
    with urllib.request.urlopen(OPTD_URL) as resp:
        text = resp.read().decode("utf-8")
    rows = [r for r in csv.DictReader(io.StringIO(text), delimiter="^") if not r["date_until"]]
    city_rows = defaultdict(list)
    for r in rows:
        if "C" in r["location_type"]:
            city_rows[r["iata_code"]].append(r)
    airports = [r for r in rows if "A" in r["location_type"]]
    return city_rows, airports


def match_city(rows, by_name, cities):
    best = None
    for r in rows:
        keys = by_name.get((r["country_code"], normalize(r["name"]))) or by_name.get(
            (r["country_code"], normalize(r["asciiname"])), []
        )
        for key in keys:
            d = distance_km(r["latitude"], r["longitude"], cities[key]["lat"], cities[key]["lng"])
            if d <= MAX_DISTANCE_KM and (best is None or d < best[0]):
                best = (d, key)
    return best and best[1]


def main():
    cities = json.loads(CITIES.read_text(encoding="utf-8"))
    city_rows, airports = load_optd()

    by_name = defaultdict(list)
    for key, city in cities.items():
        by_name[(city["country"], normalize(city["name"]))].append(key)

    airport_city_codes = {c for a in airports for c in a["city_code_list"].split(",") if c}
    code_to_city = {}
    stats = Counter()
    for code in sorted(airport_city_codes):
        if code not in city_rows:
            stats["city codes without city row"] += 1
            continue
        key = match_city(city_rows[code], by_name, cities)
        if key:
            code_to_city[code] = key
            stats["city codes matched"] += 1
        else:
            stats["city codes unmatched"] += 1

    colos = defaultdict(lambda: {"airports": set(), "city": set()})
    for code, key in code_to_city.items():
        colos[key]["city"].add(code)
    for a in airports:
        keys = {code_to_city[c] for c in a["city_code_list"].split(",") if c in code_to_city}
        stats["airports matched" if keys else "airports unmatched"] += 1
        for key in keys:
            colos[key]["airports"].add(a["iata_code"])

    for key, city in cities.items():
        found = colos.get(key, {"airports": set(), "city": set()})
        city["colos"] = {"airports": sorted(found["airports"]), "city": sorted(found["city"])}
    stats["cities with codes"] = len(colos)

    CITIES.write_text(json.dumps(cities, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    for name, count in sorted(stats.items()):
        print(f"{name}: {count}", file=sys.stderr)


if __name__ == "__main__":
    main()
