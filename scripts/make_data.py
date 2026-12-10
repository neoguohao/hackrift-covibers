"""Generate WasteMatch's demo CSVs in app/data/.

Run from the repository root:
    python scripts/make_data.py

Writes recyclers.csv, outlets.csv and logs.csv. The random seed is fixed, so
every run gives the same files. Every made-up number is listed in
app/data/ASSUMPTIONS.md.
"""

import csv
import random
from datetime import date, timedelta
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent.parent / "app" / "data"
SEED = 2026
START = date(2026, 11, 23)  # Monday
DAYS = 14                   # two full weeks, Mon 23 Nov to Sun 6 Dec 2026

# ---------------------------------------------------------------------------
# Recyclers: real company names and accepted waste from NEA's list of local
# food waste recycling facilities. NEA publishes no prices, minimum loads or
# addresses, so those are SIMULATED (see ASSUMPTIONS.md).
# ---------------------------------------------------------------------------
NEA_RECYCLERS = {
    "800 Super Waste Management Pte Ltd": ["spent_grain", "okara"],
    "A1 Environment Pte Ltd": ["coffee_grounds"],
    "Bee Joo Industries Pte Ltd": ["spent_grain", "okara", "bread", "cooked_mixed"],
    "BioEnergy Pte Ltd": ["cooked_mixed"],
    "Chuan Huat Poultry Farm Pte Ltd": ["bread"],
    "Ento Industries Ltd": ["cooked_mixed", "spent_grain", "okara"],
    "Envcares Pte Ltd": ["okara", "spent_grain", "fruit_veg"],
    "Life Lab Resources Pte Ltd": ["cooked_mixed", "spent_grain", "bread"],
    "Tiong Lam Supplies Pte Ltd": ["bread"],
    "Zero Waste Solution Pte Ltd": ["cooked_mixed"],
}

# Placeholder map pins in industrial areas. NOT the companies' real addresses.
RECYCLER_PINS = {
    "800 Super Waste Management Pte Ltd": (1.3290, 103.6890),  # Jurong
    "A1 Environment Pte Ltd": (1.4310, 103.7740),              # Woodlands
    "Bee Joo Industries Pte Ltd": (1.3200, 103.6460),          # Tuas
    "BioEnergy Pte Ltd": (1.3360, 103.7000),                   # Jurong
    "Chuan Huat Poultry Farm Pte Ltd": (1.4180, 103.7110),     # Lim Chu Kang
    "Ento Industries Ltd": (1.4150, 103.7620),                 # Sungei Kadut
    "Envcares Pte Ltd": (1.3250, 103.6550),                    # Tuas
    "Life Lab Resources Pte Ltd": (1.3480, 103.7170),          # Jurong West
    "Tiong Lam Supplies Pte Ltd": (1.3580, 103.7500),          # Bukit Batok
    "Zero Waste Solution Pte Ltd": (1.4460, 103.8150),         # Senoko
}

# Simulated pickup terms per waste type: (minimum load per pickup in kg, fee per pickup in SGD)
BASE_TERMS = {
    "coffee_grounds": (100, 90),
    "bread": (100, 80),
    "okara": (150, 100),
    "spent_grain": (200, 120),
    "fruit_veg": (80, 85),
    "cooked_mixed": (150, 110),
}

# ---------------------------------------------------------------------------
# Outlets: 25 FICTIONAL small F&B outlets, named after the Tanjong Pagar
# street they sit on. Coordinates are approximate points on those streets.
# ---------------------------------------------------------------------------
OUTLETS = [
    # id,   name,                         type,        area,            lat,     lon
    ("O01", "Duxton Road Cafe",           "cafe",       "Duxton",        1.27935, 103.84345),
    ("O02", "Craig Road Cafe",            "cafe",       "Duxton",        1.27790, 103.84270),
    ("O03", "Keong Saik Cafe",            "cafe",       "Keong Saik",    1.28050, 103.84130),
    ("O04", "Bukit Pasoh Cafe",           "cafe",       "Keong Saik",    1.27975, 103.84010),
    ("O05", "Amoy Street Cafe",           "cafe",       "Telok Ayer",    1.28045, 103.84660),
    ("O06", "Telok Ayer Cafe",            "cafe",       "Telok Ayer",    1.28100, 103.84780),
    ("O07", "Maxwell Road Cafe",          "cafe",       "Tanjong Pagar", 1.27855, 103.84550),
    ("O08", "Wallich Street Cafe",        "cafe",       "Tanjong Pagar", 1.27650, 103.84600),
    ("O09", "Tras Street Cafe",           "cafe",       "Tanjong Pagar", 1.27620, 103.84360),
    ("O10", "Anson Road Cafe",            "cafe",       "Anson",         1.27500, 103.84570),
    ("O11", "Tanjong Pagar Road Bakery",  "bakery",     "Tanjong Pagar", 1.27700, 103.84360),
    ("O12", "Neil Road Bakery",           "bakery",     "Duxton",        1.27970, 103.84150),
    ("O13", "Telok Ayer Bakery",          "bakery",     "Telok Ayer",    1.28150, 103.84800),
    ("O14", "Peck Seah Street Bakery",    "bakery",     "Tanjong Pagar", 1.27680, 103.84490),
    ("O15", "Enggor Street Bakery",       "bakery",     "Anson",         1.27470, 103.84450),
    ("O16", "Jiak Chuan Soya House",      "soy_shop",   "Keong Saik",    1.28080, 103.84200),
    ("O17", "Cantonment Beancurd",        "soy_shop",   "Tanjong Pagar", 1.27680, 103.84100),
    ("O18", "Duxton Hill Brewpub",        "brewpub",    "Duxton",        1.27880, 103.84300),
    ("O19", "Amoy Street Brewpub",        "brewpub",    "Telok Ayer",    1.28000, 103.84640),
    ("O20", "Teck Lim Juice Bar",         "juice_bar",  "Keong Saik",    1.28110, 103.84250),
    ("O21", "Shenton Way Juice Bar",      "juice_bar",  "Anson",         1.27560, 103.84720),
    ("O22", "Keong Saik Eating House",    "restaurant", "Keong Saik",    1.28020, 103.84160),
    ("O23", "Tanjong Pagar Eating House", "restaurant", "Tanjong Pagar", 1.27730, 103.84400),
    ("O24", "Telok Ayer Eating House",    "restaurant", "Telok Ayer",    1.28130, 103.84740),
    ("O25", "Anson Road Eating House",    "restaurant", "Anson",         1.27530, 103.84520),
]

# Simulated daily waste per outlet type:
# (waste_type, low kg, high kg, chance a day's bin is clean, days it produces waste)
PROFILES = {
    "cafe":       ("coffee_grounds", 2.0, 5.0, 0.92, "daily"),
    "bakery":     ("bread", 3.0, 8.0, 0.95, "daily"),
    "soy_shop":   ("okara", 8.0, 15.0, 0.95, "daily"),
    "brewpub":    ("spent_grain", 60.0, 110.0, 0.98, "brew_days"),
    "juice_bar":  ("fruit_veg", 4.0, 10.0, 0.85, "daily"),
    "restaurant": ("cooked_mixed", 5.0, 12.0, 0.80, "daily"),
}
BREW_DAYS = {1, 4}  # Tuesday and Friday


def recycler_rows(rng):
    rows = []
    for company, types in NEA_RECYCLERS.items():
        lat, lon = RECYCLER_PINS[company]
        for waste_type in types:
            base_min, base_fee = BASE_TERMS[waste_type]
            # Small per-company variation (+/- 10%) so recyclers are not identical
            min_load = round(base_min * rng.uniform(0.9, 1.1) / 10) * 10
            fee = round(base_fee * rng.uniform(0.9, 1.1) / 5) * 5
            rows.append({
                "company": company, "waste_type": waste_type,
                "min_load_kg": min_load, "pickup_fee_sgd": fee,
                "lat": lat, "lon": lon,
            })
    return rows


def log_rows(rng):
    rows = []
    for day in range(DAYS):
        current = START + timedelta(days=day)
        for outlet_id, _name, outlet_type, *_ in OUTLETS:
            waste_type, low, high, clean_chance, schedule = PROFILES[outlet_type]
            if schedule == "brew_days" and current.weekday() not in BREW_DAYS:
                continue
            rows.append({
                "date": current.isoformat(),
                "outlet_id": outlet_id,
                "waste_type": waste_type,
                "kg": round(rng.uniform(low, high), 1),
                "clean": rng.random() < clean_chance,
            })
    return rows


def write_csv(path, fieldnames, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {path.relative_to(DATA_DIR.parent.parent)} ({len(rows)} rows)")


def main():
    rng = random.Random(SEED)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    write_csv(DATA_DIR / "recyclers.csv",
              ["company", "waste_type", "min_load_kg", "pickup_fee_sgd", "lat", "lon"],
              recycler_rows(rng))
    write_csv(DATA_DIR / "outlets.csv",
              ["outlet_id", "name", "outlet_type", "area", "lat", "lon"],
              [dict(zip(["outlet_id", "name", "outlet_type", "area", "lat", "lon"], o))
               for o in OUTLETS])
    write_csv(DATA_DIR / "logs.csv",
              ["date", "outlet_id", "waste_type", "kg", "clean"],
              log_rows(rng))


if __name__ == "__main__":
    main()