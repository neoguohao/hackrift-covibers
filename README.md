# WasteMatch

See the [shared feature interfaces](docs/shared-interfaces.md) for output shapes, team responsibilities and integration conventions.

WasteMatch is a Hackrift 2026 proof of concept for Singapore’s food and beverage businesses. The landing page previews Snap for simulated AI-assisted waste identification, Match for finding recyclers by waste category and Pool for sharing collection with nearby businesses. The available guest demo uses bundled sample data and simulated recognition without an external AI API.

## Run locally

The public landing page runs without environment configuration. To use the guest demo, copy `.env.example` to `.env` and set `FLASK_SECRET_KEY` to a securely generated random value. For signup, login and other registered-user features, also set `SUPABASE_URL` and `SUPABASE_PUBLISHABLE_KEY` as described in [Configure Supabase](#configure-supabase). Keep `.env` local.

In PowerShell, run these commands from the project folder with Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -m flask --app app run
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. Press Ctrl+C in the terminal to stop the server.

Gunicorn is installed on Linux for deployment. On Windows, pip skips it and the Flask CLI serves the app locally.

Use **Log in** or **Sign up** on the landing page. Successful login opens **My account**, which shows the identity verified by Supabase and a **Log out** button.

## Try the demo

Choose **Try Demo** on the home, login or signup page to start a guest session. Choose **Open Snap** to try the bundled sample photo. Choose **Exit Demo** to return to the public home page before logging in or signing up. If a registered session expires, start demo access from a fresh page. Demo access uses the existing `FLASK_SECRET_KEY` and needs no Supabase account, additional environment variables or database setup.

Demo sessions expire one hour after creation. Each has its own opaque handle in the existing server-side session store and carries no Supabase token. Demo entry and logout are CSRF-protected POST requests. Registered account routes still require a Supabase-verified identity. The app can use the server-side `is_demo_session()` check in future demo routes to select fixture data and keep guest access separate from registered users' data.

For the judge walkthrough, select the bundled fruit and vegetables photo in Snap, enter a weight and choose **Analyse waste**. Follow **Find matching recyclers**, **Explore collection pools**, **View analytics**, and **View weekly impact**. The selected produce group illustrates a below-minimum collection opportunity. The weekly dashboard shows qualifying groups across the bundled dataset. Entered weight stays separate from both simulations. The walkthrough works with the map and chart text summaries when external assets are unavailable.

The bundled fruit and vegetables photo is the available recognition fixture. The independent coffee collection scenario starts from sample logs and does not require a coffee photo.

Choose **Try a qualifying collection sample** from the demo page or the below-minimum produce pool. The independent coffee-grounds scenario uses the first eligible group from the bundled logs. Confirm the simulated booking to open tracking. Each fictional outlet is visited in outlet-ID order, with five simulated minutes between stops. Playback takes four seconds per stop. Pause or restart the simulation at any time. Refreshing restores progress paused in the same tab when browser storage is available. The illustrative path joins outlet coordinates directly, and the schedule and pickup statuses remain available when map assets fail. The simulation has no effect on Snap results, weekly totals or real collections.

## Log waste with Snap

Open **Snap** from **My Account** or the demo page. Registered users can choose the bundled sample photo. An operator can enable JPEG and PNG uploads after the release checks below. Demo guests use the bundled sample. Enter a weight greater than 0 kg and up to 1,000 kg, then choose **Analyse waste**.

Arbitrary uploads are disabled by default. Guests and registered users can use the bundled sample with local, simulated recognition. If an operator enables uploads, the app accepts JPEG and single-frame PNG or the first frame of a supported two-frame MPO, up to 5 MiB of image data plus 64 KiB of multipart overhead. Authentication requests remain capped at 64 KiB. Avoid photographs containing identifiable people, confidential information or other unnecessary personal data.

After analysis, Snap opens the **Recognition results** page. Check the source, reported contaminants, assessment and recommendation. A recognised non-food photo must be replaced. If recognition is unavailable, confirm the photo shows food waste before choosing a category. Your category is labelled user-provided and unverified, and contamination and cleanliness remain undetermined. Use **Retake or replace photo** to return to Snap. A successful replacement clears the previous selection and confirmation.

Choose **Find matching recyclers** to explore recyclers for the selected category. The bundled produce photo normally returns fruit and vegetables. Use **Confirm category** to correct a recognised food category while keeping the original result and contamination assessment on record. Changing the category does not establish collection eligibility. Pool uses fictional outlet data and excludes your submitted waste.

Snap processes uploaded photo bytes during the request and does not save photos in the session database or keep a permanent application copy. The private server-side SQLite store holds only the latest draft per session, including the weight, recognition result and any personal simulation state. Refreshing the results page uses that draft without submitting another analysis. If submissions overlap from the same draft and outlet state, the first result saved wins. If the stored draft, personal collection state or outlet no longer matches when analysis finishes, Snap discards the outdated result and offers a link to review the current result. To analyse again, submit a new request. Enter weights whose decimal value can be stored without rounding. Snap asks for fewer digits if storing the value would change it. See [session expiry and cleanup](#session-expiry-and-cleanup).

## Configure photo recognition

Snap uses `app.wastematch.ai.analyse_photo(image_bytes, mime_type="image/jpeg")` for registered uploads inside a Flask application context. Set these values in the local `.env` or in Render's Environment settings. Process settings take precedence.

| Setting | Purpose |
| --- | --- |
| `ALLOW_PHOTO_UPLOADS` | Defaults to `false`. Set explicitly to `true` to allow registered uploads after security and provider checks. The bundled sample remains available. |
| `RECOGNITION_MODE` | Defaults to `mock` for offline demos. Use `gemini` for real recognition or `auto` for real recognition with controlled demo fallback. |
| `GEMINI_API_KEY` | Server-side Gemini API key for `gemini` and `auto`. Leave blank in mock mode. |
| `GEMINI_MODEL` | Defaults to `gemini-3.5-flash-lite`. Select an image-capable model available to your project. |
| `GEMINI_MODELS` | Optional comma-separated list of model IDs, primary first. A nonempty list takes precedence over `GEMINI_MODEL`. Process environment overrides the local file for each setting. |

Spaces, empty entries and duplicate IDs are ignored. An optional `models/` prefix is removed. Invalid IDs disable provider recognition for the request. An empty list uses the single-model setting. Verify each selected model supports image input and is available to the deployed API key before relying on it.

PNG is limited to 4096 pixels on either edge and 12 megapixels. JPEG input is limited to 10,000 pixels per edge and 50 megapixels at inspection, then to 12 megapixels for decoding. Native HEIC is unsupported. Snap applies EXIF orientation, flattens transparency and re-encodes the image as a JPEG without the original metadata, at up to 1600 pixels on the longest edge. It uses the original bytes locally for exact-photo matching. In `gemini` and `auto` modes with working provider configuration, WasteMatch sends the processed JPEG to Google Gemini for external analysis. Metadata removal does not remove identifying details visible in the image. Google’s processing and retention depend on the applicable service terms and project settings. In `mock` mode, recognition uses approved fixtures locally. All models share a 24-second budget measured from before photo preparation. Each attempt requires a full 11 seconds of remaining budget, with up to three attempts. The Google server timeout header is 11 seconds. SDK and transport retries are disabled. Async cancellation limits provider awaits but cannot interrupt synchronous preparation or SDK work. Responses received after an attempt deadline are discarded.

A timeout, transport failure or HTTP 408, 429, 500, 502, 503 or 504 permits another attempt after a one-second pause, on the next model in turn (or the same model when configured alone). The pause and a full call must fit in the remaining time. An HTTP 404 on the first attempt drops that model and moves straight to an available alternative if one is configured. A later HTTP 404 ends recognition. Credential, permission and other request errors, and malformed recognition answers, stop recognition.

`mock` uses the bundled produce fixture locally. `gemini` returns a genuine validated result or reports that recognition is unavailable. `auto` uses genuine recognition first and may replay a validated answer after transient failures or exhaustion of the attempt budget. A missing key, model rejection in the failure sequence or invalid response prevents replay. Replay keys are SHA-256 hashes of the original file bytes, before image processing. Renaming an unsupported file does not make it uploadable, and re-encoding changes its hash. One saved answer is included for the reviewed produce JPEG containing plastic and a metal can. Its exact original file must be supplied separately. This replay is labelled simulated and requires a registered upload with uploads enabled. Uploaded saved answers are ineligible for personal contributions. The fixture-only guest flow uses the bundled produce sample independently and never replays uploaded answers. If recognition is unavailable and no replay applies, use the unverified manual classification flow or replace the photo.

Every result contains `waste_type`, `contaminants`, `clean_enough`, `tip`, `ai_ok` and `source`. Only validated Gemini results have `source=gemini` and `ai_ok=True`. Display **Simulated demo result** for `source=mock`. For `source=unavailable`, require food-waste confirmation before accepting a manual category and display contamination and cleanliness as undetermined.

The current labels cover coffee grounds, bread, okara, spent grain, fruit and vegetables, mixed cooked food and a single non-food category. Match uses Divya’s recycler CSV and Wenzhuo’s category matcher to cover the six food categories. Unknown waste needs a confirmed category. Non-food waste is outside these listings.

Snap, Match, Pool and Analytics verify registered or demo access server-side. Snap applies CSRF protection to submissions and category changes. Match and Pool use the current session’s manually confirmed category when available. A category match alone does not establish collection eligibility.

## Explore pooled collection

Use **Sample outlet** to associate the current session with a fictional outlet. Guests start with Teck Lim Juice Bar (O20) and can change it. Pool opens the associated outlet’s group when that outlet participates in the selected category, and lists other compatible groups. The association is temporary and does not verify ownership or add submitted waste to sample quantities.

From Match, choose **Explore collection pools** for any of the six food waste categories. Pool groups clean contributions from fictional outlets in the latest seven days of the bundled logs. Choose a group to see its participating outlets, individual weights, minimum, remaining weight and illustrative fee shares. The weight submitted in Snap stays separate until you apply an eligible simulated contribution. Coffee grounds also offers a **View 12 kg walkthrough** link to the original three-outlet example.

Pool uses pinned Leaflet assets from jsDelivr and interactive OpenStreetMap tiles. If either is unavailable, the page still shows the participating outlets, neighbourhoods, quantities, pool area and sample readiness. The recycler collects waste from each participating outlet in one shared trip. The pool's latitude and longitude mark its geographical centre for display. Pool does not request device location. The browser sends the site origin for tile requests and uses its normal HTTP cache. See the [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/) before expanding beyond demo traffic.

Wenzhuo’s grouping in `collection.py` uses the recycler with the lowest valid collection minimum, with company name breaking ties. This prioritises collection accessibility over the lowest fee. Nearby outlets join within 1 km of the group’s seed. Below-minimum groups show the shortfall. The map centre is weighted by outlet contributions.

## View sample analytics

Choose **View analytics** for the selected group. The dashboard uses Divya’s impact calculations for that group and period. Below-minimum groups contribute no projected diversion or savings. The weekly simulation totals are available through the offline script.

The separate coffee walkthrough retains its own 10 kg minimum and S$85 simulated pickup fee. Its 12 kg corresponds to S$255 in hypothetical separate fees and S$85 pooled. Dataset coffee groups use the original 90 kg minimum.

Pinned Chart.js renders the cost comparison and outlet quantities. The same figures remain readable if charts fail. All fees, potential diversion and savings are simulated.

## Simulate a personal contribution

Select a fictional outlet under **Sample outlet**, submit a clean photo and quantity in Snap, then open Pool from Match. In your associated pool, use **Apply simulated contribution** when the action is available. Confirmation applies the weight to your associated outlet in the personal simulation. This can regroup outlets and change whether the group meets the collection minimum. Weekly totals remain independent. Guests can use the bundled produce photo with the default Teck Lim Juice Bar outlet. A manual category that differs from recognition, an outage classification, and contaminated results remain exploratory.

Confirm a simulated booking once the pool meets the minimum. Tracking and **View booked impact** use the booked quantities and fee shares. Replacing the photo, changing the category or quantity, or switching outlets requires a new confirmation. Personal simulations and bookings stay outside the weekly benchmark.

## View weekly impact

Choose **Weekly impact** in the registered or demo navigation. The dashboard uses the latest complete Monday-to-Sunday period in the bundled logs. It runs Divya’s weekly simulation with Wenzhuo’s lowest-minimum recycler selection, using the same calculation as `scripts/simulate.py`. The overview is available before a Snap submission and its totals exclude session waste and walkthrough fixtures.

The cost comparison uses one hypothetical separate fee per qualifying pooled participant, including those below the minimum on their own. It compares those fees with one fee per qualifying pooled booking. Both per-participant averages use the same qualifying population. These are potential outcomes from historical simulated data.

## Configure Supabase

If you don't already have a local `.env`, copy `.env.example` to `.env`. Fill in `SUPABASE_URL` with the HTTPS project URL, `SUPABASE_PUBLISHABLE_KEY` with the project's publishable key, and `FLASK_SECRET_KEY` with a securely generated random value. Keep the completed file local. Process environment variables take precedence over it.

After installing the current requirements, run the live connectivity check from PowerShell:

```powershell
.\.venv\Scripts\python.exe -B -m flask --app app check-supabase
```

This sends a read-only request to the project's health endpoint. The public landing page can run without Supabase configuration.

## Set up authentication testing (administrator)

Use a dedicated Supabase test project. Enable email/password sign-in and new-user registration. Under **Authentication → URL Configuration**, set the Site URL to the test app's `/login` URL. Use HTTPS on Render. Keep the standard confirmation email link. For the default mail service, use an authorised recipient, or configure SMTP to deliver to the tester's inbox.

Give the tester the test website link, an approved inbox they control and the expected **Confirm email** setting. To check both settings, use separate test projects and provide the matching website link for each.

## Public-release checklist

- The outlets and waste logs are fictional. Sample outlet selection does not verify ownership of a real business. Recycler names and accepted waste categories are sourced from Singapore’s National Environment Agency. Commercial terms, minimum loads and map locations are simulated and do not represent current quotes or premises. See [data assumptions and recycler sources](app/data/ASSUMPTIONS.md).
- Results distinguish genuine Google Gemini recognition from simulated fixture responses and unverified manual classifications. Bookings and truck tracking are simulations. Diversion and savings are hypothetical modelled outcomes. They do not record actual collections, payments or environmental impact.
- Confirm permission and attribution for the [bundled produce photograph](app/static/images/kitchen-produce.jpg) and any future submitted fixtures. Clear any historical or presentation material before publishing its branch or history, including the generated impact chart and simulation output on `d-data`. Confirm rights for any imagery or other third-party material embedded in the presentation assets.
- Obtain explicit team approval for contributor email publication and project licensing before changing repository visibility. Review the intended publication scope, including historical commits and branches, with the team.
- Verify the deployed revision and Pillow 13.0.0 in Render and smoke-test the fixture-only guest flow. Keep uploads disabled while verifying the Gemini project’s applicable data use and retention settings, model access and quota, and the deployment’s access controls.

## Test signup, login and logout (tester)

1. Open the test website your administrator provided and select **Sign up**. Enter a test name, your approved email address and a unique password of at least eight characters. Enter a different password in the confirmation box and submit. You should see a message that the passwords must match. Correct the confirmation and submit again.
2. If email confirmation is **on**, you should reach **Log in**. Try logging in before opening the email. You should be asked to confirm your address. Open the confirmation link in your inbox, then log in with your test password. If confirmation is **off**, signup should take you straight to **My account**.
3. Check the name and email on **My account**. Copy the page address and open it in a different browser while keeping the first browser open. The second browser should ask you to log in. Try an incorrect password there and check that the account stays closed.
4. In the first browser, return to the test website's home page and select **Log out**. Open the copied account address again. You should be asked to log in. You can also log out from the home page if **My account** is temporarily unavailable.
5. Try signing up with the same email again. You should see guidance to check your inbox or log in.

## Authentication sessions

The app verifies the access token with Supabase on each protected request. The browser holds a signed cookie with an opaque session ID, CSRF state and, after a simulated booking, a booking reference. Tracking can also store playback progress in the current browser tab. Workers share encrypted access tokens in SQLite under the private Flask instance directory. Sessions expire at the earlier of the provider's token expiry or one hour. Sign in again after expiry. The app discards refresh tokens.

### Session expiry and cleanup

The app checks expiry before granting access to a session or its draft. Logout or demo exit removes the current session and its draft, including any simulated contribution and booking stored in the draft. Access using an expired session ID is refused and removes that expired session if it is still present. Each new registered or demo session also removes up to 100 expired sessions, starting with the oldest. SQLite deletes their associated drafts through the session foreign key. Unvisited expired rows can remain until a session start cleans them up. This is request-driven row deletion. There is no scheduled deletion or guarantee of immediate removal from storage media.

Active simulated bookings and playback IDs are stored with the server session. Existing personal booking snapshots remain available. An independent sample booking from before this change needs to be confirmed again if it was held only in the browser cookie.

This store supports a single Render instance with multiple workers. A redeploy or loss of ephemeral storage can require users to sign in again. Multiple instances would need a shared session store. Render cookies require HTTPS and use HttpOnly and SameSite=Lax.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider
```

Once the dependencies are installed, the tests use Flask's in-process client, sample configuration and mocked provider responses. The command above runs ordinary Pytest. Release verification runs the suite with external sockets explicitly blocked as a separate check.

## Deploy to Render

In the Render dashboard, configure the **Web Service** connected to the `neoguohao/hackrift-covibers` GitHub repository.

| Setting | Value |
| --- | --- |
| Name | `hackrift-covibers` (or another available name) |
| Branch | `testing` |
| Language | Python 3 |
| Region | Singapore |
| Root Directory | Leave blank to use the repository root |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn --bind "0.0.0.0:$PORT" 'app:create_app()'` |
| Environment Variables | Set `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, and `FLASK_SECRET_KEY` in Render. Render provides `PORT`. |
| Health Check Path | `/` |
| Instance Type | Free for manual testing |
| Auto-Deploy | On Commit |

Merge approved changes into `testing` through a pull request. Render automatically deploys new commits on that branch. Gunicorn calls the Flask application factory and listens on Render's assigned port. After the deploy succeeds, verify the running Python version (3.11 or newer) and Pillow 13.0.0 from the build or runtime. Keep `ALLOW_PHOTO_UPLOADS=false` or leave it unset for the fixture-only demo. Enable uploads only after verifying the patched runtime, applicable Gemini data handling and quota, and the deployment's access controls. Uploads allow six attempts per session and 20 across the instance per minute, with two processing slots shared by workers. These limits use temporary instance-local SQLite and do not replace edge or provider rate limits. The bundled sample does not use a slot. Check that the landing page and guest demonstration load after deployment. For an explicitly approved live test, first confirm the actual Render worker configuration, access controls, provider terms and quota, and photo permissions. Verify the deployed Git revision and Pillow version in the build or runtime. If a 60-second worker timeout is approved, add or update `--timeout 60` in the existing Gunicorn command while preserving its bind, app factory and other arguments. The worker timeout monitors worker silence, and the 120-second lease only recovers a slot left behind by a terminated worker. Enable uploads only on the controlled test deployment and restore `ALLOW_PHOTO_UPLOADS=false` after testing.

Use a separate securely generated `FLASK_SECRET_KEY` for Render. Add the values in the service's **Environment** settings.

Free services spin down after 15 minutes without inbound traffic. The first request after idle can take about a minute. See [Render's Free instance limits](https://render.com/docs/free#spinning-down-on-idle).
