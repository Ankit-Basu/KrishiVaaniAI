<div align="center">

<img src="web/images/favicon.svg" width="72" alt="KrishiVaani logo" />

# KrishiVaani AI

**A pocket agronomist for Indian farmers — in their own language.**

Photograph a sick leaf, ask a question by voice, and check today's weather and mandi prices,
in any of 13 Indian languages.

[![CI](https://github.com/Ankit-Basu/KrishiVaaniAI/actions/workflows/ci.yml/badge.svg)](https://github.com/Ankit-Basu/KrishiVaaniAI/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)
![Flask](https://img.shields.io/badge/Flask-3.1-000000?logo=flask)
![PyTorch](https://img.shields.io/badge/PyTorch-MobileNetV2-EE4C2C?logo=pytorch&logoColor=white)
![ONNX Runtime](https://img.shields.io/badge/ONNX_Runtime-inference-005CED?logo=onnx&logoColor=white)
![Groq](https://img.shields.io/badge/LLM-Groq-F55036)

### [▶ Try it live: krishivaaniai.vercel.app](https://krishivaaniai.vercel.app)

[Screenshots](#screenshots) · [How it works](#how-it-works) · [Deploy for free](DEPLOY.md) · [Report a bug](https://github.com/Ankit-Basu/KrishiVaaniAI/issues)

<sub>Free hosting: the backend sleeps when idle, so the first request after a while can take ~50 s.</sub>

</div>

![KrishiVaani AI home page](docs/screenshots/home.png)

---

## The problem

Indian farmers lose crops to disease, guess at the weather, and sell without knowing the going rate.
Most advisory apps are English-first, heavy on data, or ignore local context.

## What KrishiVaani does

| | Feature | How |
|---|---|---|
| 🍃 | **Leaf check** — snap a leaf, get the disease and what to do | MobileNetV2 fine-tuned on PlantVillage, ~50 ms per photo on CPU; shows the top 3 guesses and warns when it isn't sure |
| 💬 | **Ask anything** — by typing or speaking, with follow-up questions | LLM on Groq (`gpt-oss-120b`, ~2 s replies), with your local weather, mandi prices and the last few turns as context |
| 🗣️ | **Hear the answer** | Browser speech, with a gTTS fallback on the server |
| 🌦️ | **Weather near you** — plus a spray/irrigation tip | OpenWeatherMap + browser geolocation |
| 💰 | **Mandi prices** — today's min / max / modal ₹ per quintal, best market first | AGMARKNET via data.gov.in: 500+ markets and 150+ crops a day, best price first, state picked from your location |
| 🌐 | **13 languages** | English, हिन्दी, বাংলা, தமிழ், తెలుగు, मराठी, ગુજરાતી, ಕನ್ನಡ, മലയാളം, ਪੰਜਾਬੀ, اردو, ଓଡ଼ିଆ, অসমীয়া |
| 📲 | **Installable, works offline** | PWA manifest + service worker: the app opens with no signal and shows an offline banner |

The UI is a pixel-art interface built with plain HTML/CSS/JS (no build step): pixel fonts and hand-drawn 12×12 pixel icons for the chrome, a readable body font that covers every Indic script, mobile-first layout, and it remembers the farmer's language. Phone photos are shrunk in the browser before upload, so checks stay quick on slow connections.

## Engineering notes

- **One deployable.** Flask serves the static site and the API, so one free Render web service (or one Docker image) runs everything.
- **Fast and frugal.** Trained in PyTorch, served with ONNX Runtime: identical predictions (checked by `training/export_onnx.py`), ~150 MB RAM instead of ~700 MB, 0.7 s cold start. Weather cached 10 min per ~1 km cell, the day's mandi dataset fetched once an hour and filtered locally, translated remedies cached 24 h.
- **Abuse protection.** Several Groq keys used in rotation, skipping any key that is rate-limited or rejected; per-IP rate limit on the LLM-backed endpoints (`RATE_LIMIT_PER_MIN`), input length caps, a 16 MB upload limit, language codes validated against an allow-list.
- **Safe by default.** The static route can't serve `.env` or source files. Errors never echo upstream exceptions (they can contain API keys), and `/healthz` reports only *whether* keys are set.
- **Honest ML.** Below 60% confidence the UI says "Not sure", explains why and shows the alternatives instead of guessing.
- **Tested.** 36 pytest tests and 3 mandi price tests, with all external APIs mocked; GitHub Actions runs them, then builds the Docker image and checks `/healthz`.

## Screenshots

| Leaf check | Ask KrishiVaani |
|---|---|
| ![Leaf check with diagnosis, confidence meter and remedy](docs/screenshots/leaf-check.png) | ![Chat answer with listen button](docs/screenshots/ask.png) |

| Weather and mandi prices | Mobile, in Hindi |
|---|---|
| ![Weather card with farming tip and mandi price table](docs/screenshots/weather-mandi.png) | <img src="docs/screenshots/mobile-hindi.png" width="300" alt="Mobile layout in Hindi" /> |

<sub>Screenshots use sample weather, mandi and chat data.</sub>

## How it works

```mermaid
flowchart LR
    U[Farmer's phone<br/>PWA: HTML, CSS, JS] --> V[Vercel CDN<br/>krishivaaniai.vercel.app]
    V -->|/api/*| F[Flask on Render<br/>app.py]
    F --> M[MobileNetV2 on ONNX Runtime<br/>model/leaf_disease.onnx]
    F --> G[Groq LLM<br/>chat + translation, 5 keys in rotation]
    F --> W[OpenWeatherMap<br/>weather + state from location]
    F --> T[gTTS]
    V -->|/api/mandi| MV[Vercel functions in Mumbai<br/>web/api/mandi.js + mandi-day.js]
    MV --> A[AGMARKNET<br/>data.gov.in]
```

- **Vercel** serves the static site from its CDN and forwards `/api/*` to Render.
- **Render** (free plan) runs one Flask process: the leaf model, chat, weather, mandi and speech endpoints.
  It can also serve the whole site on its own: https://krishivaani-bluj.onrender.com
- **Mandi prices on the edge:** data.gov.in stalls requests from servers outside India, and Render's nearest
  region is Singapore. So mandi prices are served by two small Vercel functions pinned to Mumbai: `mandi-day`
  downloads the day's ~8,000 prices (CDN-cached 30 min) and `mandi` picks the state, crop and best market from it.
  The Render-hosted page calls the same function cross-origin. Flask keeps its own `/api/mandi` (background
  download, never blocks a request) for local development and hosts inside India.

## Project structure

```
KrishiVaaniAI/
├── app.py                 # Flask server: serves web/ and the /api/* endpoints
├── model/
│   ├── leaf_disease.onnx                    # model the server runs (9 MB)
│   ├── mobilenetv2_leaf_disease_final.pth   # PyTorch weights from training
│   └── index_to_name.json                   # class index → label
├── docs/screenshots/      # images used in this README
├── web/                   # the website (static, no build step)
│   ├── index.html
│   ├── main.js            # UI logic, i18n, voice, API calls
│   ├── sw.js              # service worker: offline shell, never caches /api
│   ├── manifest.webmanifest
│   ├── vercel.json        # Vercel: /api -> Render, functions in Mumbai
│   ├── api/mandi.js       # Vercel function: prices by state/crop, best first (Mumbai)
│   ├── api/mandi-day.js   # Vercel function: the day's AGMARKNET data, CDN-cached
│   ├── css/style.css
│   └── images/            # hero art, app icons, social preview
├── tests/test_app.py      # pytest suite, external APIs mocked
├── .github/workflows/ci.yml  # tests + Docker build on every push
├── training/
│   ├── train_mobilenetv2_leaf_disease.ipynb
│   ├── split_train_val.py # 80/20 train/val split helper
│   ├── export_onnx.py     # .pth -> .onnx, verifies identical output
│   └── requirements.txt   # PyTorch training stack
├── scripts/
│   └── smoke_test.py      # checks a running server end to end
├── leaf_model.py          # ONNX Runtime inference + preprocessing
├── requirements.txt       # server deps (no PyTorch)
├── requirements-dev.txt   # + pytest
├── Dockerfile             # any Docker host
├── render.yaml            # Render blueprint (recommended free host)
├── netlify.toml           # Netlify alternative: static site + /api proxy
├── .env.example
└── DEPLOY.md              # free hosting guide
```

## Run it locally

You need Python 3.11 and three free API keys (see [DEPLOY.md](DEPLOY.md#0-get-the-free-api-keys)).

```bash
git clone https://github.com/Ankit-Basu/KrishiVaaniAI.git
cd KrishiVaaniAI
python -m venv venv
venv\Scripts\activate            # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env           # macOS/Linux: cp .env.example .env — then add your keys
python app.py
```

Open http://localhost:5000. To check every endpoint at once:

```bash
python scripts/smoke_test.py http://localhost:5000 path/to/leaf.jpg
```

Run the test suite (no API keys or network needed):

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

### Environment variables

| Name | Required | Purpose |
|---|---|---|
| `GROQ_API_KEYS` | yes | Chat answers and translated remedies. Comma-separated; used in rotation |
| `OPENWEATHER_API_KEY` | yes | Weather card and chat context |
| `MANDI_API_KEY` | yes | Mandi prices (data.gov.in). On Vercel it powers `/api/mandi`; on Flask it's used when hosted in India or run locally |
| `MANDI_RELAY_URL` | no | Optional for Flask: fetch the day's data through `https://<vercel-app>/api/mandi-day` |
| `GROQ_MODEL` | no | Defaults to `openai/gpt-oss-120b` |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | no | Use Gemini instead; only when `GROQ_API_KEYS` is empty |
| `PORT` | no | Defaults to `5000` |
| `FLASK_DEBUG` | no | Set to `1` for auto-reload while developing |
| `RATE_LIMIT_PER_MIN` | no | Requests per minute per IP for analyze/chat/tts. Defaults to `30`; `0` turns it off |

## API

| Method | Path | Body / query | Returns |
|---|---|---|---|
| `POST` | `/api/analyze` | form-data `image`, `lang` | `class`, `confidence`, `confident`, `top[3]`, `remedy`, `inference_ms` |
| `POST` | `/api/chat` | JSON `query`, `lang`, `lat`, `lon`, `mandi`, `history[]` | `reply` |
| `GET` | `/api/weather` | `lat`&`lon` or `city` | `temp`, `description`, `humidity`, `wind_kmh`, … |
| `GET` | `/api/mandi` | `state`, `commodity` (both optional) | `records[]` best price first, `summary`, today's `states[]` and `commodities[]`; `loading: true` while the day's data downloads |
| `POST` | `/api/tts` | JSON `text`, `lang` | `audio` (base64 MP3) |
| `GET` | `/healthz` | — | `ok`, model info, which keys are `configured` (booleans), mandi data status |

Analyze, chat and TTS return `429` when the per-IP rate limit is hit.

## Deploy for free

This project runs entirely on free tiers:

| Part | Host | Live URL |
|---|---|---|
| Website + mandi relay | Vercel (Hobby), root directory `web/` | https://krishivaaniai.vercel.app |
| API + leaf model | Render (Free), from `render.yaml` | https://krishivaani-bluj.onrender.com |

Short version: on **Render**, *New → Blueprint →* this repo and paste the keys; on **Vercel**, import the repo with
root directory `web` and add `MANDI_API_KEY`. Every push to `main` redeploys both.
Full steps: **[DEPLOY.md](DEPLOY.md)**.

## The model

MobileNetV2 fine-tuned on a 15-class subset of the PlantVillage dataset (pepper, potato, tomato).
Training notebook: [training/train_mobilenetv2_leaf_disease.ipynb](training/train_mobilenetv2_leaf_disease.ipynb).

| | |
|---|---|
| Input | 224 × 224 RGB |
| Training | 5 epochs, batch 32, Adam (lr 1e-4) |
| Test accuracy | **99.44%** on 4,134 images |
| Macro precision / recall / F1 | 99.51% / 99.48% / 99.49% |
| Size / speed | 8.9 MB ONNX, ~50 ms per image on a laptop CPU |

<details>
<summary>Per-class results</summary>

| Class | Precision | Recall | F1 | Samples |
|---|---|---|---|---|
| Pepper — Bacterial spot | 1.0000 | 1.0000 | 1.0000 | 200 |
| Pepper — Healthy | 1.0000 | 1.0000 | 1.0000 | 296 |
| Potato — Early blight | 1.0000 | 0.9950 | 0.9975 | 200 |
| Potato — Late blight | 1.0000 | 0.9950 | 0.9975 | 200 |
| Potato — Healthy | 1.0000 | 1.0000 | 1.0000 | 31 |
| Tomato — Bacterial spot | 0.9953 | 0.9883 | 0.9918 | 426 |
| Tomato — Early blight | 0.9800 | 0.9800 | 0.9800 | 200 |
| Tomato — Late blight | 0.9845 | 0.9974 | 0.9909 | 382 |
| Tomato — Leaf Mold | 1.0000 | 0.9895 | 0.9947 | 191 |
| Tomato — Septoria leaf spot | 0.9916 | 1.0000 | 0.9958 | 355 |
| Tomato — Spider mites | 0.9853 | 0.9940 | 0.9896 | 336 |
| Tomato — Target Spot | 0.9929 | 0.9893 | 0.9911 | 281 |
| Tomato — Yellow Leaf Curl Virus | 1.0000 | 0.9938 | 0.9969 | 642 |
| Tomato — Mosaic Virus | 1.0000 | 1.0000 | 1.0000 | 75 |
| Tomato — Healthy | 0.9969 | 1.0000 | 0.9984 | 319 |

</details>

PlantVillage photos are taken on plain backgrounds, so accuracy on real field photos will be lower.
Photos of a single leaf, close up, in daylight work best.

## Roadmap

- [x] Installable PWA with offline app shell
- [ ] Queue leaf checks taken offline and run them when back online
- [ ] More crops (rice, wheat, cotton) trained on field photos
- [ ] Multi-day forecast and rainfall alerts
- [ ] WhatsApp / SMS bot for feature phones
- [ ] Community Q&A and remedy ratings

## Contributing

Pull requests are welcome. For larger changes, open an issue first to discuss what you'd like to change.
Run `python -m pytest -q` (and `python scripts/smoke_test.py` against your local server) before submitting.

## Credits

- Built by **Ankan Basu** and **Ankit Basu**, Lovely Professional University
- Dataset: [PlantVillage](https://www.kaggle.com/datasets/emmarex/plantdisease)
- Data and AI: OpenWeatherMap, AGMARKNET (data.gov.in), Groq

## License

[MIT](LICENSE) © 2025 Ankan Basu, Ankit Basu
