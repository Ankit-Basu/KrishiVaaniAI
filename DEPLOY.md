# Hosting KrishiVaani AI for free

The app is a single Flask server that serves both the website and the `/api/*` endpoints. The leaf model
runs on **onnxruntime** (no PyTorch), so the whole app needs only about **150 MB of RAM** and fits the
free tier of ordinary Python hosts. **Render** is the recommended host: free, deploys from GitHub, HTTPS included.

> Hugging Face now needs a paid plan for Docker Spaces, and a free *Static* Space can't run the Python server,
> so it isn't used here.

## 0. Get the free API keys

| Key | Where | Used for |
|---|---|---|
| `GROQ_API_KEYS` | https://console.groq.com/keys (one or more keys, comma-separated) | Chat answers and translated remedies |
| `OPENWEATHER_API_KEY` | https://home.openweathermap.org/api_keys (free "Current weather" plan; new keys can take ~2 h to activate) | Weather card, and the state used for mandi prices |
| `MANDI_API_KEY` | https://data.gov.in → sign in → your name → *My Account* → API key | Mandi prices (AGMARKNET) |

Optional: `GROQ_MODEL` (default `openai/gpt-oss-120b`) if Groq retires the model. You can use `GEMINI_API_KEY`
instead of Groq; it is used only when `GROQ_API_KEYS` is empty.

## 1. Recommended: Render (free web service)

1. Sign in at https://render.com with your GitHub account.
2. Click **New → Blueprint**, connect GitHub if asked, and pick the `KrishiVaaniAI` repository.
   Render reads `render.yaml` and shows one web service called `krishivaani` on the **Free** plan.
3. It asks for the three secrets: paste `GROQ_API_KEYS` (all keys on one line, separated by commas),
   `OPENWEATHER_API_KEY` and `MANDI_API_KEY`. Click **Apply** / **Deploy Blueprint**.
4. The first build takes about 3–5 minutes. Your app is live at `https://krishivaani.onrender.com`
   (Render adds a suffix if that name is taken; the dashboard shows the real URL).
5. Open `https://<your-app>.onrender.com/healthz`. All three `configured` values should be `true`.
   A `false` means that key is missing or misspelled: fix it under **Environment** and the service redeploys.

Prefer clicking instead of the Blueprint? **New → Web Service** → pick the repo, then:
Runtime **Python 3**, Build command `pip install -r requirements.txt`,
Start command `gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120`,
Instance type **Free**, add the three keys under *Environment Variables*, and set
`PYTHON_VERSION` = `3.11.9`.

Every push to `main` redeploys automatically.

Notes:
- Free services **sleep after 15 minutes** without visitors. The next visit wakes it (about 30–60 s), then it's fast.
- Geolocation and the microphone need HTTPS; `*.onrender.com` is HTTPS, so both work.

## 2. Vercel: front-end + Mumbai relay for mandi prices (free)

data.gov.in often stalls requests from servers outside India, and Render's nearest region is Singapore.
The Vercel project fixes that: it serves the site from `web/`, forwards `/api/*` to Render, and serves mandi
prices itself from two small functions **in Mumbai (`bom1`)**: `web/api/mandi-day.js` downloads the day's data
(CDN-cached 30 min) and `web/api/mandi.js` returns the prices for a state and crop. The Render-hosted page
calls the same Vercel function, so mandi prices work on both URLs.

1. https://vercel.com → **Continue with GitHub** → **Add New… → Project** → **Import** `KrishiVaaniAI`.
2. **Root Directory** → **Edit** → choose **`web`** → **Continue**. (Not `./`: at the repo root Vercel
   detects the Flask app and asks for "Services", which isn't needed.)
3. **Application / Framework Preset** → **Other**. Leave the build settings empty.
4. **Environment Variables** → add `MANDI_API_KEY` (same value as on Render). No other keys go on Vercel.
5. **Deploy** (under a minute). Note the URL, e.g. `https://krishivaaniai.vercel.app`.
6. Check: open `https://<vercel-url>/api/mandi?state=Uttar%20Pradesh&commodity=Wheat`. You should get
   JSON with today's markets, best price first (the first call takes a few seconds; then it's cached).
7. If your Vercel URL is not `krishivaaniai.vercel.app`, update `MANDI_API` at the top of `web/main.js`
   (the Render-hosted page uses it) and push.

`web/vercel.json` holds the Render URL for the `/api` forwarding and pins functions to Mumbai.
If your Render URL ever changes, update it there and push. `MANDI_RELAY_URL` on Render is optional and can be
removed: the page no longer asks Render for mandi prices.

**Netlify** (alternative static host): `netlify.toml` publishes `web/` and forwards `/api/*` to Render.
It doesn't run the Mumbai relay, so keep the Vercel project for that.

## 3. Other hosts

The `Dockerfile` runs anywhere that takes a container (Koyeb, Fly.io, Railway, Google Cloud Run,
or a paid Hugging Face Docker Space). It listens on `$PORT` (default 7860) and needs the same three keys.

## Run locally

See [README.md](README.md#run-it-locally).

## Check a deployment

```bash
python scripts/smoke_test.py https://<your-app>.onrender.com path/to/leaf.jpg
```

## Before a demo

- Open the site a minute or two early so a sleeping free service has woken up.
- Keep 2–3 real tomato / potato / pepper leaf photos on your phone. PlantVillage-style photos (one leaf,
  plain background) give the most confident results; anything else shows the "Not sure" warning, by design.
- Try one question in Hindi (or another language) and tap **Listen** to show voice output.
- Ask "Should I sell my wheat now?" with a state that has wheat prices today (e.g. Uttar Pradesh):
  the answer quotes that day's real mandi prices.
- On Android Chrome, use **Install app** to show it running as an installed app.
- `RATE_LIMIT_PER_MIN` (default 30 per IP per endpoint) protects your free Groq quota if the link is shared.
