# WasteMatch shared feature interfaces

Stage 2C compares `origin/testing` at `72b757b` with `origin/wz-ai` at `50ad7a6`. The WZ branch contains the original Gemini implementation and fixed Match and Pool examples. Testing already integrates that work with validated recognition, source labelling and a mock mode. No separate D branch was visible in the fetched refs. The reachable Git history contains no tracked CSV additions, so CSV filenames, headers, column types, identifiers and joins remain pending.

## Function contracts

| Function | Owner | Minimum output and current status |
| --- | --- | --- |
| `analyse_photo(image_bytes, mime_type="image/jpeg")` | WZ | Implemented. Accepts photo bytes in a Flask app context and detects actual JPEG or PNG format. The MIME argument remains accepted for compatibility. Returns `waste_type` (category or `unknown`), `contaminants` (list of strings), `clean_enough` (bool), `tip` (string), `ai_ok` (bool), and `source` (string literal). |
| `match_recyclers(waste_type)` | WZ | Implemented. Reads `app/data/recyclers.csv` (no AI call) and returns `company` and `reason` ("Listed by NEA as accepting <waste>.") for each recycler accepting the category, smallest `min_load_kg` first. A `waste_type` cell may list several categories separated by `;` or `|`. Returns `[]` for `not_food`, `unknown` or a missing CSV. |
| `build_pools(outlets, logs, recyclers, radius_km=1.0, window_days=7)` | WZ | Implemented, deterministic, no AI call. Uses clean logs from the last `window_days` counted back from the latest log date, summed per outlet and category (`not_food` and `unknown` skipped). Each category uses the recycler with the smallest `min_load_kg` from `recyclers` (the same rule as `match_recyclers`); categories without one are skipped. Greedy grouping: the unassigned outlet with the most kg seeds a pool and unassigned outlets within `radius_km` of the seed (haversine) join nearest first until the minimum is reached. Then each not-ready pool joins the nearest ready pool of the same category (seed to seed) if all its outlets are within `radius_km` of that ready pool's seed; the rest stay not ready. Every outlet ends up in exactly one pool, so a pool can be below its minimum. Each pool is a `BuiltPool` (`contracts.py`): `recycler`, `waste_type`, `outlets` (outlet IDs), `outlet_names` (display names, same order), `outlet_kg` (`{outlet_id: kg}`), `total_kg` (sum of `outlet_kg`), `min_load_kg`, `pickup_fee_sgd` (or `null`), `ready` (`total_kg >= min_load_kg`), and `lat`/`lon` marking the **pool area** (kg-weighted centre of the outlets). The pool area is for map display only, not a drop-off point: each pool is one shared booking and the truck collects from every outlet in it, so outlets never transport waste. Label it "Pool area" or "Approximate centre" rather than "pickup" or "collection point". Kg values are rounded to 0.1. Empty logs give `[]`. The Pool page still shows `pooling.sample_pool`. |
| `impact_summary(pools, recyclers=None)` | D | Returns the agreed `kg_diverted`, `cost_alone`, and `cost_pooled` fields plus savings and simulation counts. The optional recycler rows override the bundled fee table. Eligibility uses the validated total and the minimum from the matched terms. |
| `explain_match` | WZ to confirm | No implementation or signature agreement found. Confirm what explanation callers need beyond `match_recyclers(...)` returning `reason`. |
| `cost_split(pool, recyclers=None)` | D | Returns `outlet`, `kg`, `share`, `cost_sgd`, and `basis` per outlet. Uses `outlet_kg` when provided and splits equally otherwise. |

The agreed waste categories are `coffee_grounds`, `bread`, `okara`, `spent_grain`, `fruit_veg`, `cooked_mixed`, and `not_food`. `unknown` is reserved for recognition failure. Prompt for a manual category before matching it. Output definitions in `app/wastematch/contracts.py` describe the shared shapes. The sample CSV input rows are documented below. Persistent data schemas remain pending.

### Units and failure states

- Waste quantities use kilograms. Cost totals use Singapore dollars (SGD). The cost basis, allocation, rounding and representation for calculations remain pending.
- Recognition uses three source labels. `gemini` is a validated genuine result with `ai_ok=True`. `mock` is simulated with `ai_ok=False` and must display **Simulated demo result**. `unavailable` uses `unknown`, `clean_enough=False` and `ai_ok=False`. Show manual-selection guidance and treat cleanliness as undetermined.
- Invalid photos raise `ValueError`. Handle the validation error at the upload boundary. An invalid photo does not enter any recognition mode or fallback.
- Match, Pool and Impact have no agreed failure or empty-data semantics yet. Confirm how providers distinguish a legitimate empty result from missing inputs or failure. The existing fixed examples are fixture data. Do not turn missing cost or impact information into zero-valued estimates.

## Stage 2H integration

D published `origin/d-data` at `b2e1a50d6a1b2ce45adae775b61ea0af1e541038`. Stage 2H originally integrated D's `impact.py` and simulated `recyclers.csv`. The CSV contains company and waste-category strings, plus numeric minimum load, pickup fee and coordinates. D's branch also includes `outlets.csv` keyed by `outlet_id`, daily `logs.csv` joined on the same key, weekly simulation totals and an assumptions sheet. The existing Pool walkthrough remains the source of dashboard outlet quantities. Its 10 kg minimum differs from the 90 kg minimum in D's coffee-grounds row. Stage 2H uses the walkthrough's threshold with D's S$85 simulated fee and presents `kg_diverted` as potential diversion. Integrating the full dataset requires WZ's pool records and agreement on readiness and per-outlet weights.

## Stage 3A.2a sample data and simulation tools

The source fixtures, assumptions, scripts and five impact tests come from Divya's reviewed `origin/d-data` commit `b2e1a50d6a1b2ce45adae775b61ea0af1e541038`. [D's assumptions sheet](../app/data/ASSUMPTIONS.md) documents the generator and the simulated quantities, fees, minimums and locations.

| Source | Parsed columns and keys |
| --- | --- |
| `app/data/outlets.csv` | `outlet_id`, `name`, `outlet_type` and `area` are strings. `lat` and `lon` are decimal coordinates. The 25 fictional outlets use unique IDs `O01`–`O25`. |
| `app/data/logs.csv` | `date` is an ISO date, `kg` a positive finite number, `clean` a boolean encoded as `True` or `False`, and `outlet_id` and `waste_type` are strings. The 330 rows are unique by date and outlet. Join them to outlets by `outlet_id`. |
| `app/data/recyclers.csv` | `company` and `waste_type` form the key. Parse `min_load_kg`, `pickup_fee_sgd`, `lat` and `lon` as numbers. The 20 rows cover six food categories across 10 companies. |

### Keep the two scenarios independent

- **Website walkthrough** uses the existing 12 kg coffee-grounds sample, a 10 kg demonstration minimum and the S$85 simulated pickup fee. The fee comes from D's recycler data and the minimum is scoped to the walkthrough. Analytics shows potential diversion and illustrative costs.
- **Weekly simulation** uses D's 25 fictional outlets and two weeks of logs from 23 November to 6 December 2026. It uses the category-specific terms in the CSV, including A1 Environment's original 90 kg coffee-grounds minimum and S$85 fee. Keep its quantities and costs separate from the walkthrough and session uploads. The weekly figures are simulated and remain outside the website.

From the root of a temporary copy of the repository with the project dependencies available, run `python scripts/make_data.py` and then `python scripts/simulate.py`. The generator rewrites the three source CSVs in that copy. The simulation now uses WZ's `build_pools`; D's reference pooling is only a fallback when it cannot be imported. It writes `app/data/simulation_results.json` and `app/data/simulation_weekly.csv`, and can render `docs/impact_chart.png` if Matplotlib is installed. D tracks these three presentation artifacts on his branch. Generate them on demand from the scripts and fixtures for this integration.

### Weekly simulation contract

Call `impact_summary` separately for each period. Supply the recycler, waste category, distinct outlet IDs and positive finite total weight. Terms require one matching normalized company name and exact category. Missing or ambiguous terms increment `unpriced_pools`. The weekly report stops if any pool is unpriced. Invalid weights and overlapping qualifying contributions raise `ValueError`.

Weekly pools also require `outlet_kg` keyed by stable outlet ID. Each weight must equal that outlet's entire clean contribution for the category and week. The sum must equal the pool total. Only the website walkthrough supplies a local minimum override via the terms argument.

The weekly export distinguishes all attempted standalone bookings, independently qualifying loads, participants in qualifying pools and potential pooled pickups. Both cost scenarios use those same qualifying participants. D's confirmation of the hypothetical separate-fee baseline is pending. See [the simulation assumptions](../app/data/ASSUMPTIONS.md).

## Feature integration

| Owner | Integration work |
| --- | --- |
| GH | Flask routes, frontend, authentication, database infrastructure where needed, Leaflet and Chart.js views, and deployment. Route registered users through the existing Supabase-verified `login_required` path. Route guests through the server-side demo-session check and use mock fixtures only. Keep guest data isolated from users' private records and writes. |
| WZ | Gemini recognition, recycler matching, and pooled collection. Confirm Match and Pool inputs, identity references, empty/error semantics and whether `explain_match` is needed. Preserve recognition source labels through the UI. |
| D | Provide sample CSVs, cost calculations and environmental impact calculations. Supply headers, column types, stable IDs, joins, units, and example calculations. Agree on cost and impact assumptions with WZ and GH. |
| T | Manually verify registered and guest routes, empty and failure states, and visible mock labels. Report unexpected behaviour with reproduction steps. |

Use separate registered and demo flows at the route boundary or apply explicit checks for each mode. `session_kind()` supports navigation and does not replace Supabase verification. Keep state-changing requests CSRF-protected. The current CSRF guard only applies to the auth blueprint. A future Snap upload route needs its own request limit set before parsing multipart data and must preserve the existing 64 KiB global cap. Match and Pool cannot be wired to real data until the team agrees on stable identifiers for outlets and recyclers and how waste logs reference them. Treat display names in the current stubs as examples.
