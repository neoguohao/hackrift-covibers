# WasteMatch shared feature interfaces

Stage 2C compares `origin/testing` at `72b757b` with `origin/wz-ai` at `50ad7a6`. The WZ branch contains the original Gemini implementation and fixed Match and Pool examples. Testing already integrates that work with validated recognition, source labelling and a mock mode. No separate D branch was visible in the fetched refs. The reachable Git history contains no tracked CSV additions, so CSV filenames, headers, column types, identifiers and joins remain pending.

## Function contracts

| Function | Owner | Minimum output and current status |
| --- | --- | --- |
| `analyse_photo(image_bytes, mime_type="image/jpeg")` | WZ | Implemented. Accepts photo bytes in a Flask app context and detects actual JPEG or PNG format. The MIME argument remains accepted for compatibility. Returns `waste_type` (category or `unknown`), `contaminants` (list of strings), `clean_enough` (bool), `tip` (string), `ai_ok` (bool), and `source` (string literal). |
| `match_recyclers(waste_type)` | WZ | Returns a list of matches with `company` and `reason` (strings). The current stub ignores its input and returns one fixed example. |
| `build_pools(outlets, logs, recyclers)` | WZ | Returns a list of pools with `recycler` (string), `outlets` (list of strings), `total_kg` (number), and `lat` and `lon` (numeric latitude and longitude). The stub uses display names, ignores its inputs, and also returns `waste_type`, `min_load_kg`, and `ready`. Consumers can rely on the minimum fields. How the additional fields are used remains pending. |
| `impact_summary(pools, recyclers=None)` | D | Returns the agreed `kg_diverted`, `cost_alone`, and `cost_pooled` fields plus savings and simulation counts. The optional recycler rows override the bundled fee table. A pool's explicit `ready` value takes precedence over the threshold. |
| `explain_match` | WZ to confirm | No implementation or signature agreement found. Confirm what explanation callers need beyond `match_recyclers(...)` returning `reason`. |
| `cost_split(pool, recyclers=None)` | D | Returns `outlet`, `kg`, `share`, `cost_sgd`, and `basis` per outlet. Uses `outlet_kg` when provided and splits equally otherwise. |

The agreed waste categories are `coffee_grounds`, `bread`, `okara`, `spent_grain`, `fruit_veg`, `cooked_mixed`, and `not_food`. `unknown` is reserved for recognition failure. Prompt for a manual category before matching it. Output definitions in `app/wastematch/contracts.py` describe the shared shapes. Input rows and persistent data schemas remain pending.

### Units and failure states

- Waste quantities use kilograms. Cost totals use Singapore dollars (SGD). The cost basis, allocation, rounding and representation for calculations remain pending.
- Recognition uses three source labels. `gemini` is a validated genuine result with `ai_ok=True`. `mock` is simulated with `ai_ok=False` and must display **Simulated demo result**. `unavailable` uses `unknown`, `clean_enough=False` and `ai_ok=False`. Show manual-selection guidance and treat cleanliness as undetermined.
- Invalid photos raise `ValueError`. Handle the validation error at the upload boundary. An invalid photo does not enter any recognition mode or fallback.
- Match, Pool and Impact have no agreed failure or empty-data semantics yet. Confirm how providers distinguish a legitimate empty result from missing inputs or failure. The existing fixed examples are fixture data. Do not turn missing cost or impact information into zero-valued estimates.

## Stage 2H integration

D published `origin/d-data` at `b2e1a50d6a1b2ce45adae775b61ea0af1e541038`. The dashboard reuses D's unchanged `impact.py` and simulated `recyclers.csv`. The CSV contains company and waste-category strings, plus numeric minimum load, pickup fee and coordinates. D's branch also includes `outlets.csv` keyed by `outlet_id`, daily `logs.csv` joined on the same key, weekly simulation totals and an assumptions sheet. The existing Pool walkthrough remains the source of dashboard outlet quantities. Its 10 kg minimum differs from the 90 kg minimum in D's coffee-grounds row. Stage 2H uses the walkthrough's threshold with D's S$85 simulated fee and presents `kg_diverted` as potential diversion. Integrating the full dataset requires WZ's pool records and agreement on readiness and per-outlet weights.

## Feature integration

| Owner | Integration work |
| --- | --- |
| GH | Flask routes, frontend, authentication, database infrastructure where needed, Leaflet and Chart.js views, and deployment. Route registered users through the existing Supabase-verified `login_required` path. Route guests through the server-side demo-session check and use mock fixtures only. Keep guest data isolated from users' private records and writes. |
| WZ | Gemini recognition, recycler matching, and pooled collection. Confirm Match and Pool inputs, identity references, empty/error semantics and whether `explain_match` is needed. Preserve recognition source labels through the UI. |
| D | Provide sample CSVs, cost calculations and environmental impact calculations. Supply headers, column types, stable IDs, joins, units, and example calculations. Agree on cost and impact assumptions with WZ and GH. |
| T | Manually verify registered and guest routes, empty and failure states, and visible mock labels. Report unexpected behaviour with reproduction steps. |

Use separate registered and demo flows at the route boundary or apply explicit checks for each mode. `session_kind()` supports navigation and does not replace Supabase verification. Keep state-changing requests CSRF-protected. The current CSRF guard only applies to the auth blueprint. A future Snap upload route needs its own request limit set before parsing multipart data and must preserve the existing 64 KiB global cap. Match and Pool cannot be wired to real data until the team agrees on stable identifiers for outlets and recyclers and how waste logs reference them. Treat display names in the current stubs as examples.
