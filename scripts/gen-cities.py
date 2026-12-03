#!/usr/bin/env python3
"""Generate cities.json from GeoNames and OpenTravelData.

City data: GeoNames cities1000, licensed CC-BY-4.0. https://www.geonames.org
Code data: OpenTravelData optd_por_public.csv, licensed CC-BY-4.0.
https://github.com/opentraveldata/opentraveldata
"""

import csv
import hashlib
import io
import json
import math
import re
import sys
import unicodedata
import urllib.request
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

GEONAMES_URL = "https://download.geonames.org/export/dump/cities1000.zip"
OPTD_REV = "f1bc11d20089136d6717659b02a4fcfcba500796"
OPTD_URL = f"https://raw.githubusercontent.com/opentraveldata/opentraveldata/{OPTD_REV}/opentraveldata/optd_por_public.csv"
CITIES = Path(__file__).resolve().parent.parent / "cities.json"
CN_KEY_COUNTRIES = {"CN", "HK", "MO", "TW"}
# Letters that NFKD does not decompose into a base letter and a mark.
LATIN_FOLD = str.maketrans(
    {"ı": "i", "ł": "l", "Ł": "L", "ß": "ss", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "Ð": "D", "ð": "d",
     "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE"}
)
# GeoNames refines coordinates over time; only a larger shift means the key
# now names a different place.
MOVED_KM = 10


def download(url):
    with urllib.request.urlopen(url) as resp:
        return resp.read()


def city_key(country, name):
    prefix = "CN" if country in CN_KEY_COUNTRIES else country
    plain = "".join(ch for ch in unicodedata.normalize("NFKD", name.translate(LATIN_FOLD)) if not unicodedata.combining(ch))
    return f"{prefix} {plain}"


def sanitize(key):
    # Existing consumers expect one underscore per UTF-8 byte.
    return re.sub(rb"[^A-Za-z0-9]", b"_", key.encode()).decode()


def distance_km(a, b):
    lat1, lng1, lat2, lng2 = map(math.radians, map(float, (a["lat"], a["lng"], b["lat"], b["lng"])))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lng2 - lng1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def load_geonames(stats):
    data = download(GEONAMES_URL)
    print(f"geonames cities1000.zip sha256: {hashlib.sha256(data).hexdigest()}", file=sys.stderr)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        text = archive.read("cities1000.txt").decode("utf-8")

    chosen = {}
    for line in text.splitlines():
        f = line.split("\t")
        record = {
            "geonameid": f[0],
            "name": f[1],
            "lat": f[4],
            "lng": f[5],
            "section": f[7] == "PPLX",
            "country": f[8],
            "admin1": f[10],
            "admin2": f[11],
            "population": int(f[14] or 0),
        }
        key = city_key(record["country"], record["name"])
        current = chosen.get(key)
        if current is None:
            chosen[key] = record
            continue
        stats["geonames same-key duplicates"] += 1
        if rank(record) > rank(current):
            chosen[key] = record
    return chosen


def rank(record):
    # A section of a city (PPLX) loses to a real place of the same name even
    # when GeoNames gives the section a larger population.
    return (not record["section"], record["population"], -int(record["geonameid"]))


def load_optd():
    text = download(OPTD_URL).decode("utf-8")
    rows = [r for r in csv.DictReader(io.StringIO(text), delimiter="^") if not r["date_until"]]
    city_rows = [r for r in rows if "C" in r["location_type"]]
    airports = [r for r in rows if "A" in r["location_type"]]
    return city_rows, airports


def attach_colos(cities, stats):
    city_rows, airports = load_optd()
    key_by_geonameid = {city["geonameid"]: key for key, city in cities.items()}

    # OPTD lists every city a code serves, e.g. CKG for Chongqing and Jiangbei.
    code_to_keys = defaultdict(set)
    for row in city_rows:
        key = key_by_geonameid.get(row["geoname_id"])
        if key:
            code_to_keys[row["iata_code"]].add(key)

    airport_city_codes = {c for a in airports for c in a["city_code_list"].split(",") if c}
    stats["city codes matched"] = len(airport_city_codes & code_to_keys.keys())
    stats["city codes unmatched"] = len(airport_city_codes - code_to_keys.keys())

    city_codes = defaultdict(set)
    for code in airport_city_codes & code_to_keys.keys():
        for key in code_to_keys[code]:
            city_codes[key].add(code)
    city_airports = defaultdict(dict)
    for a in airports:
        keys = {k for c in a["city_code_list"].split(",") for k in code_to_keys.get(c, ())}
        stats["airports matched" if keys else "airports unmatched"] += 1
        for key in keys:
            city_airports[key][a["iata_code"]] = float(a["page_rank"] or 0)

    for key, city in cities.items():
        ranked = sorted(city_airports.get(key, {}).items(), key=lambda item: (-item[1], item[0]))
        city["colos"] = {
            "airports": [code for code, _ in ranked],
            "city": sorted(city_codes.get(key, ())),
        }
    stats["cities with codes"] = len(city_codes.keys() | city_airports.keys())


def main():
    stats = Counter()
    records = load_geonames(stats)
    cities = {
        key: {
            "admin1": r["admin1"],
            "admin2": r["admin2"],
            "country": r["country"],
            "geonameid": r["geonameid"],
            "gfw": r["country"] == "CN",
            "lat": r["lat"],
            "lng": r["lng"],
            "name": r["name"],
            "sanitized": sanitize(key),
        }
        for key, r in records.items()
    }
    attach_colos(cities, stats)

    previous = json.loads(CITIES.read_text(encoding="utf-8")) if CITIES.exists() else {}
    stats["cities"] = len(cities)
    stats["keys removed"] = len(previous.keys() - cities.keys())
    stats["keys added"] = len(cities.keys() - previous.keys())
    stats[f"keys moved over {MOVED_KM} km"] = sum(
        1 for key in previous.keys() & cities.keys() if distance_km(previous[key], cities[key]) > MOVED_KM
    )

    CITIES.write_text(json.dumps(cities, ensure_ascii=False, separators=(",", ":"), sort_keys=True), encoding="utf-8")
    for name, count in sorted(stats.items()):
        print(f"{name}: {count}", file=sys.stderr)


if __name__ == "__main__":
    main()
