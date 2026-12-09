# WasteMatch shared feature interfaces

**Historical Stage 2C snapshot.** This comparison predates the CSV and simulation integration documented below. Stage 2C compared `origin/testing` at `72b757b` with `origin/wz-ai` at `50ad7a6`. The WZ branch contains the original Gemini implementation and fixed Match and Pool examples. Testing already integrates that work with validated recognition, source labelling and a mock mode. The refs available at that stage did not include D’s CSVs.

## Function contracts

| Function | Owner | Minimum output and current status |
| --- | --- | --- |
| `analyse_photo(image_bytes, mime_type="image/jpeg")` | WZ | Implemented. Accepts photo bytes in a Flask app context and detects actual JPEG or PNG format. The MIME argument remains accepted for compatibility. Returns `waste_type` (category or `unknown`), `contaminants` (list of strings), `clean_enough` (bool), `tip` (string), `ai_ok` (bool), and `source` (string literal). |
| `match_recyclers(waste_type)` | WZ | The Match page calls `matching.match_recyclers`. It adapts Wenzhuo’s matcher from `38fb8ba` and adds simulated `min_load_kg` and `pickup_fee_sgd` alongside `company` and `reason`. Like Impact, it requires one normalized company and exact category row with positive finite terms. The Pool walkthrough still uses the original fixed match. |
| `build_pools(outlets, logs, recyclers, radius_km=1.0, window_days=7, extra=None)` | WZ | Groups clean contributions from the window ending on the latest log date. Optional `extra` adds `{(outlet_id, waste_type): kg}` before grouping and is never saved. Returns stable outlet IDs in `outlets`, display names in `outlet_names`, weights in `outlet_kg`, plus recycler, category, total, geographical centre, minimum, simulated fee and readiness. |
| `pool_view(waste_type, my_outlet_id=None, extra_kg=0.0, radius_km=1.0, window_days=7)` | WZ | For the Pool and Impact pages. Reads the bundled CSVs once (cached) and runs `build_pools`, adding `extra_kg` to `my_outlet_id` for this call only. Returns `waste_type`, `recycler` (`company`, `min_load_kg`, `pickup_fee_sgd`), `pools`, `my_pool`, `before` and `after`. Each pool adds `outlets_detail` (`id`, `name`, `area`, `lat`, `lon`, `kg`), `kg_to_go` (0 when ready), `is_mine` and `costs` (`outlet_id`, `name`, `kg`, `pooled_sgd` from `cost_split`, `alone_sgd` = the full fee, as in `impact_summary`). `before`/`after` are `{total_kg, ready}` for the pool holding the user's outlet without and with `extra_kg`, or `None`. Types with no recycler return `recycler: None`, empty `pools` and `None` for the rest. Invalid `extra_kg` or an unknown outlet raises `ValueError`. `DEMO_OUTLET_ID` (`O20`, Teck Lim Juice Bar) and `outlet_options()` (`[(id, name)]`) live beside it in `collection.py`. |
| `impact_summary(pools, recyclers=None)` | D | Returns the agreed `kg_diverted`, `cost_alone`, and `cost_pooled` fields plus savings and simulation counts. The optional recycler rows override the bundled fee table. Eligibility uses the validated total and the minimum from the matched terms. |
| `explain_match` | WZ to confirm | No implementation or signature agreement found. Confirm what explanation callers need beyond `match_recyclers(...)` returning `reason`. |
| `cost_split(pool, recyclers=None)` | D | Returns `outlet`, `kg`, `share`, `cost_sgd`, and `basis` per outlet. Uses `outlet_kg` when provided and splits equally otherwise. |

The agreed waste categories are `coffee_grounds`, `bread`, `okara`, `spent_grain`, `fruit_veg`, `cooked_mixed`, and `not_food`. `unknown` is reserved for recognition failure. Prompt for a manual category before matching it. Output definitions in `app/wastematch/contracts.py` describe the shared shapes. The sample CSV input rows are documented below. Persistent data schemas remain pending.

### Units and failure states

- Waste quantities use kilograms. Cost totals use Singapore dollars (SGD). The implemented `cost_split` allocates the shared fee by weight when outlet weights are supplied. It rounds to cents and assigns any rounding remainder to the largest contributor. See the [weekly simulation contract](#weekly-simulation-contract) for the cost baseline confirmed in PR #10.
- Recognition uses three source labels. `gemini` is a validated genuine result with `ai_ok=True`. `mock` is simulated with `ai_ok=False` and must display **Simulated demo result**. `unavailable` uses `unknown`, `clean_enough=False` and `ai_ok=False`. Show manual-selection guidance and treat cleanliness as undetermined.
- Invalid photos raise `ValueError`. Handle the validation error at the upload boundary. An invalid photo does not enter any recognition mode or fallback.
- Match and Pool exclude unsupported categories and recycler/category pairs with ambiguous or invalid terms. Empty datasets yield no groups. Invalid outlet joins, duplicate daily contributions and invalid clean weights raise a validation error. Pool displays an unavailable state for invalid data. Below-minimum groups remain visible with their shortfall.

## Stage 2H integration

Divya published the original datasets and Impact interfaces in `origin/d-data` at `b2e1a50`. The website joins fictional outlets to clean daily logs using stable outlet IDs and uses recycler terms for the exact category. The walkthrough remains a separate example.

## Stage 3A.2a sample data and simulation tools

The source fixtures, assumptions, scripts and five impact tests come from Divya's reviewed `origin/d-data` commit `b2e1a50d6a1b2ce45adae775b61ea0af1e541038`. [D's assumptions sheet](../app/data/ASSUMPTIONS.md) documents the generator and the simulated quantities, fees, minimums and locations.

| Source | Parsed columns and keys |
| --- | --- |
| `app/data/outlets.csv` | `outlet_id`, `name`, `outlet_type` and `area` are strings. `lat` and `lon` are decimal coordinates. The 25 fictional outlets use unique IDs `O01`–`O25`. |
| `app/data/logs.csv` | `date` is an ISO date, `kg` a positive finite number, `clean` a boolean encoded as `True` or `False`, and `outlet_id` and `waste_type` are strings. The 330 rows are unique by date and outlet. Join them to outlets by `outlet_id`. |
| `app/data/recyclers.csv` | `company` and `waste_type` form the key. Parse `min_load_kg`, `pickup_fee_sgd`, `lat` and `lon` as numbers. The 20 rows cover six food categories across 10 companies. |

### Keep the two scenarios independent

- **Website walkthrough** uses the existing 12 kg coffee-grounds sample, a 10 kg demonstration minimum and the S$85 simulated pickup fee. The fee comes from D's recycler data and the minimum is scoped to the walkthrough. Analytics shows potential diversion and illustrative costs.
- **Weekly simulation** uses D's 25 fictional outlets and two weeks of logs from 23 November to 6 December 2026. It uses the category-specific terms in the CSV, including A1 Environment's original 90 kg coffee-grounds minimum and S$85 fee. Keep its quantities and costs separate from the walkthrough and session uploads. The Weekly Impact page shows these simulated figures independently of personal contributions and bookings.

In a temporary copy, run `python scripts/make_data.py` and `python scripts/simulate.py` to regenerate source fixtures and optional presentation outputs. The script explicitly calls Wenzhuo’s grouping for each ISO week. Both separate and shared bookings select the lowest valid collection minimum, with company name breaking ties. Divya’s reference grouping is retained for historical comparison.

### Weekly simulation contract

Call `impact_summary` separately for each period. Supply the recycler, waste category, distinct outlet IDs and positive finite total weight. Terms require one matching normalized company name and exact category. Missing or ambiguous terms increment `unpriced_pools`. The weekly report stops if any pool is unpriced. Invalid weights and overlapping qualifying contributions raise `ValueError`.

Weekly pools also require `outlet_kg` keyed by stable outlet ID. Each weight must equal that outlet's entire clean contribution for the category and week. The sum must equal the pool total. Only the website walkthrough supplies a local minimum override via the terms argument.

The weekly export distinguishes all attempted standalone bookings, independently qualifying loads, participants in qualifying pools and potential pooled pickups. Both weekly cost scenarios use the same qualifying pooled participants (23 in Week 49). Separate collection assumes one hypothetical full fee per qualifying participant. Pooled collection uses one fee per qualifying shared pickup, split proportionally by weight. Divya confirmed this baseline in [PR #10](https://github.com/neoguohao/hackrift-covibers/pull/10). See [the simulation assumptions](../app/data/ASSUMPTIONS.md).

## Feature integration

| Owner | Integration work |
| --- | --- |
| GH | Flask routes, frontend, authentication, database infrastructure where needed, Leaflet and Chart.js views, and deployment. Route registered users through the existing Supabase-verified `login_required` path. Route guests through the server-side demo-session check and use mock fixtures only. Keep guest data isolated from users' private records and writes. |
| WZ | Gemini recognition, recycler matching, and pooled collection. Confirm Match and Pool inputs, identity references, empty/error semantics and whether `explain_match` is needed. Preserve recognition source labels through the UI. |
| D | Provide sample CSVs, cost calculations and environmental impact calculations. Supply headers, column types, stable IDs, joins, units, and example calculations. Agree on cost and impact assumptions with WZ and GH. |
| T | Manually verify registered and guest routes, empty and failure states, and visible mock labels. Report unexpected behaviour with reproduction steps. |

Snap, Match, Pool and Analytics check registered or demo access at the route boundary. Pool and Analytics derive the category from the session draft and share the selected group. Group selection reads only simulated records. Snap keeps its route-specific upload limit and CSRF protection.
