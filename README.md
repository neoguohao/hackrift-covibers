# PrepCast + WasteMatch

A Flask landing page introducing food waste prevention, redistribution and recovery for Singapore’s food and beverage businesses.

## Run locally

In PowerShell, run these commands from the project folder with Python 3.10 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B -m flask --app app run
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) in your browser. Press Ctrl+C in the terminal to stop the server.

Gunicorn is installed on Linux for deployment. On Windows, pip skips it and the Flask CLI serves the app locally.

## Run tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider
```

Once the dependencies are installed, the tests use Flask's in-process client and can run offline.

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
| Environment Variables | Leave empty. Render provides `PORT`. |
| Health Check Path | `/` |
| Instance Type | Free for manual testing |
| Auto-Deploy | On Commit |

Merge approved changes into `testing` through a pull request. Render automatically deploys new commits on that branch. Gunicorn calls the Flask application factory and listens on Render's assigned port. After the deploy succeeds, open the service URL and check that the landing page, stylesheet, and hero image load.

Free services spin down after 15 minutes without inbound traffic. The first request after idle can take about a minute. See [Render's Free instance limits](https://render.com/docs/free#spinning-down-on-idle).
