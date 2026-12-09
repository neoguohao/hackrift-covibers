# WasteMatch data: what is real and what is simulated

Owner: d. Everything below that says **simulated** is a made-up number for the demo. Show "Simulated data" next to any number taken from these files.

Regenerate the CSVs with `python scripts/make_data.py` and the results with `python scripts/simulate.py`. Both use a fixed seed, so they give the same files every run.

## What is real

| Item | Source |
| --- | --- |
| The 10 recycler company names and the waste each one accepts | NEA, [Food Distribution Organisations, Local Recycling Facilities and Suppliers](https://www.nea.gov.sg/our-services/waste-management/3r-programmes-and-resources/food-waste-management/food-distribution-organisations-local-recycling-facilities-and-suppliers) |
| Street names used for the outlets (Duxton Rd, Keong Saik Rd, Amoy St and others) | Real Tanjong Pagar streets |
| The 7 waste labels | Team agreement (`app/wastematch/contracts.py`) |

How NEA's wording was mapped to our labels:

| Our label | NEA wording | Recyclers |
| --- | --- | --- |
| `coffee_grounds` | used coffee grounds | A1 Environment |
| `bread` | bread waste, bakery products | Bee Joo, Chuan Huat Poultry Farm, Life Lab, Tiong Lam |
| `okara` | soya bean waste (okara), soya waste | 800 Super, Bee Joo, Ento, Envcares |
| `spent_grain` | spent grains | 800 Super, Bee Joo, Ento, Envcares, Life Lab |
| `fruit_veg` | fruits and vegetables | Envcares |
| `cooked_mixed` | mixed food waste | Bee Joo, BioEnergy, Ento, Life Lab, Zero Waste Solution |
| `not_food` | (none) | No recycler. It is never matched or pooled. |

Lam Tak Pte Ltd is on NEA's list but only takes dried food, milk powder and raw materials. None of our 7 labels fits, so it is left out.

## What is simulated, and why

### recyclers.csv

| Column | Simulated value | Why |
| --- | --- | --- |
| `min_load_kg` | coffee 100, bread 100, okara 150, spent grain 200, fruit/veg 80, cooked mixed 150 kg per pickup, then ±10% per company | NEA publishes no minimum loads. A truck trip is only worth it above a minimum weight, which is the problem we are solving. |
| `pickup_fee_sgd` | S$80 to S$120 per pickup by waste type, then ±10% per company | No public price data. t is asking cafés for real quotes; replace these when quotes arrive. |
| `lat`, `lon` | A point in an industrial area (Tuas, Jurong, Woodlands, Sungei Kadut and others) | NEA lists no addresses. **These are not the companies' real locations.** Pooling does not use them. |

### outlets.csv

- 25 **fictional** small F&B outlets, named after the street they are on: 10 cafés, 5 bakeries, 2 soya/beancurd shops, 2 brewpubs, 2 juice bars, 4 eating houses.
- Coordinates are approximate points on those streets, all within about 1 km of Tanjong Pagar MRT.
- `outlet_id` (O01 to O25) is the stable ID. `logs.csv` joins on it.

### logs.csv

Two weeks of daily logs: Monday 23 Nov to Sunday 6 Dec 2026. One row per outlet per day.

| Outlet type | Waste type | kg per day (simulated) | Clean bins (simulated) |
| --- | --- | --- | --- |
| Café | coffee_grounds | 2 to 5 | 92% |
| Bakery | bread | 3 to 8 | 95% |
| Soya shop | okara | 8 to 15 | 95% |
| Brewpub | spent_grain | 60 to 110, brew days only (Tue and Fri) | 98% |
| Juice bar | fruit_veg | 4 to 10 | 85% |
| Eating house | cooked_mixed | 5 to 12 | 80% |

`clean` is `True` or `False`. Only clean logs join a pooled pickup, matching the app's photo check.

## How the simulation works (`scripts/simulate.py`)

These rules are the same in the app (wz's `build_pools`) and in the simulation:

- **Waste counted:** clean logs only, summed per outlet and waste type, one week at a time. `not_food` and `unknown` are skipped.
- **Recycler:** the one with the smallest minimum load for that waste type (cheaper fee breaks ties). The Match page, the pools and the "alone" baseline all use this same rule.
- **Grouping:** the outlet with the most kg starts a pool. Others within 1 km join, nearest first, until the minimum load is reached.
- **Leftovers:** a group still under the minimum joins the nearest ready pool of the same waste type within 1 km.
- **"Alone" (the before number):** each outlet books its own pickup and **pays one full pickup fee by itself**. The recycler only collects if that outlet alone reaches the minimum load.
- **"Pooled" (the after number):** one pickup per ready pool. The one fee is shared by kg (`cost_split` in `app/wastematch/impact.py`), rounded to cents, with any leftover cent going to the biggest contributor.
- **Not counted:** pools below the minimum, and pools whose recycler has no price. A missing price is never treated as zero.

### How the saving is worked out (the week the app shows, 30 Nov to 6 Dec)

- 23 outlets are in ready pools. Alone, they would book 23 separate pickups: **S$2,165**.
- Pooled, they share **6** pickups: **S$585**.
- Saving: S$2,165 − S$585 = S$1,580, which is **73%**. Per outlet that is S$94.13 → S$25.43.
- Over both simulated weeks the saving is 72.2%.

## Not modelled

- Real prices (waiting for café quotes)
- Distance from outlet to recycler, and truck routes
- Seasonal changes and public holidays
- Bins that are cleaned after a retake (counted as not clean)