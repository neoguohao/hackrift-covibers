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

- **Pickups are weekly.** Each week is simulated on its own.
- **Recycler choice:** the cheapest recycler that takes that waste type.
- **Attempted bookings.** Count one standalone booking per outlet, waste category and ISO week with clean food waste. Only loads meeting the category minimum independently contribute to potential standalone diversion.
- **Proposed cost baseline for D's confirmation.** Use only the outlet/category contributions in qualifying pools. Compare one hypothetical separate fee per contribution to one shared fee per qualifying pool at its recycler's category-specific rate. Both cost averages use the same participant count. Some participants could only meet the minimum together. The comparison models potential savings. The dataset records no completed pickups or payments.
- **Week 49.** There are 25 attempted bookings. The two fruit and vegetable outlets contribute 72.9 kg against an 80 kg minimum. The remaining 23 participants account for S$2,050 in hypothetical separate fees and S$560 across six pooled pickups. The S$1,490 difference is simulated.
- **Pooled:** neighbours with the same waste type within 1 km share one pickup once their combined clean kg reaches the minimum (wz's `build_pools`). Until that is merged, the script uses a reference version and prints a warning.
- **Cost split:** one pooled fee is shared by kg (`cost_split` in `app/wastematch/impact.py`). Rounded to cents. Any leftover cent goes to the biggest contributor.
- **Eligibility.** Sum clean daily weights once per outlet and category each week. Compare each pool total to the minimum for its recycler and category. Missing or ambiguous terms stop the weekly report. The separate website walkthrough uses a 12 kg sample with a 10 kg demo minimum. The weekly coffee-grounds simulation uses the original 90 kg minimum and S$85 fee.

## Not modelled

- Real prices (waiting for café quotes)
- Distance from outlet to recycler, and truck routes
- Seasonal changes and public holidays
- Bins that are cleaned after a retake (counted as not clean)

## How the saving is worked out

**"Alone"** means each outlet books its own pickup and **pays one full pickup fee by itself**. **"Pooled"** means outlets in a ready pool share one pickup, and the one fee is split by kg.

For the week the app shows (the last 7 days of logs, 30 Nov to 6 Dec 2026, simulated):

- 23 outlets are in ready pools. Alone, they would book 23 separate pickups: **S$2,165**.
- Pooled, they share **6** pickups: **S$585**.
- Saving: S$2,165 − S$585 = S$1,580, which is **73%**. Over both simulated weeks the saving is 72.2%.