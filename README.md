# WasteMatch

WasteMatch is a Hackrift 2026 proof of concept for Singapore’s food and beverage businesses. The landing page previews Snap for simulated AI-assisted waste identification, Match for finding recyclers by waste category and Pool for sharing collection with nearby businesses. The planned demo uses sample data and requires no external AI API.

## Run locally

In PowerShell, run these commands from the project folder with Python 3.11 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -m flask --app app run
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. Press Ctrl+C in the terminal to stop the server.

Gunicorn is installed on Linux for deployment. On Windows, pip skips it and the Flask CLI serves the app locally.

Use **Log in** or **Sign up** on the landing page. Successful login opens **My account**, which shows the identity verified by Supabase and a **Log out** button.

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

## Test signup, login and logout (tester)

1. Open the test website your administrator provided and select **Sign up**. Enter a test name, your approved email address and a unique password of at least eight characters. Enter a different password in the confirmation box and submit. You should see a message that the passwords must match. Correct the confirmation and submit again.
2. If email confirmation is **on**, you should reach **Log in**. Try logging in before opening the email. You should be asked to confirm your address. Open the confirmation link in your inbox, then log in with your test password. If confirmation is **off**, signup should take you straight to **My account**.
3. Check the name and email on **My account**. Copy the page address and open it in a different browser while keeping the first browser open. The second browser should ask you to log in. Try an incorrect password there and check that the account stays closed.
4. In the first browser, return to the test website's home page and select **Log out**. Open the copied account address again. You should be asked to log in. You can also log out from the home page if **My account** is temporarily unavailable.
5. Try signing up with the same email again. You should see guidance to check your inbox or log in.

## Authentication sessions

The app verifies the access token with Supabase on each protected request. The browser holds a signed cookie with an opaque session ID and a CSRF token. Workers share encrypted access tokens in SQLite under the private Flask instance directory. Sessions expire at the earlier of the provider's token expiry or one hour. Sign in again after expiry. The app discards refresh tokens.

This store supports a single Render instance with multiple workers. A redeploy or loss of ephemeral storage can require users to sign in again. Multiple instances would need a shared session store. Render cookies require HTTPS and use HttpOnly and SameSite=Lax.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider
```

Once the dependencies are installed, the tests use Flask's in-process client and mocked Supabase responses. They run offline with sample configuration.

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

Merge approved changes into `testing` through a pull request. Render automatically deploys new commits on that branch. Gunicorn calls the Flask application factory and listens on Render's assigned port. After the deploy succeeds, open the service URL and check that the landing page, stylesheet, and hero image load.

Use a separate securely generated `FLASK_SECRET_KEY` for Render. Add the values in the service's **Environment** settings.

Free services spin down after 15 minutes without inbound traffic. The first request after idle can take about a minute. See [Render's Free instance limits](https://render.com/docs/free#spinning-down-on-idle).
