import time
import requests
import pandas as pd

# --------------------------
# Overpass endpoints (failover)
# --------------------------
OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
]

TIMEOUT_S = 240
RETRIES_PER_ENDPOINT = 3
SLEEP_BETWEEN_REQUESTS = 2.0

# --------------------------
# Continents as bounding boxes (south, west, north, east)
# Approximations; good enough for shop=bicycle extraction.
# --------------------------
CONTINENTS = {
    "Europe": (34.0, -25.0, 72.0, 45.0),
    "North_America": (7.0, -170.0, 84.0, -50.0),
    "South_America": (-56.0, -82.0, 13.0, -34.0),
    "Africa": (-35.0, -18.0, 38.0, 52.0),
    "Asia": (1.0, 26.0, 78.0, 180.0),

    # Oceania is tricky: use TWO boxes to cover Australia/NZ + Pacific islands.
    "Oceania_1_Australia_NZ": (-50.0, 110.0, 0.0, 180.0),
    "Oceania_2_Pacific": (-30.0, 140.0, 30.0, -110.0),  # crosses dateline via west>east handling below
}

# Simple franchise heuristic (optional)
FRANCHISE_KEYWORDS = {
    "giant", "decathlon", "trek", "specialized", "culture vélo", "intersport",
    "halfords", "cannondale", "canyon", "scott", "cube", "merida"
}

def is_franchise(name: str) -> str:
    if not name:
        return "Non"
    n = name.lower()
    return "Oui" if any(k in n for k in FRANCHISE_KEYWORDS) else "Non"


def overpass_query_shop_bicycle(south, west, north, east) -> str:
    # out center tags returns nodes + center for ways/relations
    return f"""
[out:json][timeout:300];
(
  node["shop"="bicycle"]({south},{west},{north},{east});
  way["shop"="bicycle"]({south},{west},{north},{east});
  relation["shop"="bicycle"]({south},{west},{north},{east});
);
out center tags;
"""


def call_overpass(query: str) -> dict:
    last_err = None
    for url in OVERPASS_ENDPOINTS:
        for attempt in range(RETRIES_PER_ENDPOINT):
            try:
                r = requests.post(url, data=query.encode("utf-8"), timeout=TIMEOUT_S)
                if r.status_code in (429, 504):
                    # overloaded / throttled
                    time.sleep(8)
                    continue
                r.raise_for_status()
                return r.json()
            except Exception as e:
                last_err = e
                time.sleep(3)
                continue
    raise RuntimeError(f"Overpass indisponible (tous endpoints). Dernière erreur: {last_err}")


def element_to_row(el: dict) -> dict | None:
    tags = el.get("tags", {})
    name = tags.get("name", "").strip()

    # coords
    if el.get("type") == "node":
        lat = el.get("lat")
        lon = el.get("lon")
    else:
        center = el.get("center", {})
        lat = center.get("lat")
        lon = center.get("lon")

    if lat is None or lon is None:
        return None

    # address (often incomplete in OSM)
    address_parts = [
        tags.get("addr:housenumber", ""),
        tags.get("addr:street", ""),
        tags.get("addr:postcode", ""),
        tags.get("addr:city", ""),
        tags.get("addr:country", ""),
    ]
    address = " ".join([p for p in address_parts if p]).strip()

    osm_id = f'{el.get("type")}:{el.get("id")}'

    return {
        "OSM_ID": osm_id,
        "Name": name if name else "Bike Shop",
        "Address": address,
        "Franchise": is_franchise(name),
        "Lat": float(lat),
        "Lon": float(lon),
    }


def fetch_bbox(name: str, bbox: tuple[float, float, float, float]) -> pd.DataFrame:
    south, west, north, east = bbox

    # Handle dateline crossing (west > east): split into two bboxes.
    bboxes = []
    if west <= east:
        bboxes.append((south, west, north, east))
    else:
        # Example: west=140, east=-110 => [west..180] + [-180..east]
        bboxes.append((south, west, north, 180.0))
        bboxes.append((south, -180.0, north, east))

    rows = []
    seen = set()

    for idx, b in enumerate(bboxes, start=1):
        s, w, n, e = b
        print(f"→ {name} (part {idx}/{len(bboxes)}) bbox=({s},{w},{n},{e})")
        q = overpass_query_shop_bicycle(s, w, n, e)
        data = call_overpass(q)

        elements = data.get("elements", [])
        added = 0
        for el in elements:
            row = element_to_row(el)
            if not row:
                continue
            if row["OSM_ID"] in seen:
                continue
            seen.add(row["OSM_ID"])
            rows.append(row)
            added += 1

        print(f"   +{added} (total {len(rows)})")
        time.sleep(SLEEP_BETWEEN_REQUESTS)

    return pd.DataFrame(rows, columns=["OSM_ID", "Name", "Address", "Franchise", "Lat", "Lon"])


def main():
    all_dfs = []

    for cont, bbox in CONTINENTS.items():
        try:
            df = fetch_bbox(cont, bbox)
            out = f"bike_shops_{cont}.csv"
            df.to_csv(out, index=False)
            print(f"✅ Écrit: {out} ({len(df)} lignes)\n")
            all_dfs.append(df)
        except Exception as e:
            print(f"❌ Échec {cont}: {e}\n")

    # Optionnel: concat global
    if all_dfs:
        global_df = pd.concat(all_dfs, ignore_index=True).drop_duplicates(subset=["OSM_ID"])
        global_df.to_csv("bike_shops_ALL_continents.csv", index=False)
        print(f"🌍 Global: bike_shops_ALL_continents.csv ({len(global_df)} lignes)")

if __name__ == "__main__":
    main()
