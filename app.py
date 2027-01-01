"""KrishiVaani AI — Flask backend.

Serves the static site in web/ and these JSON endpoints:
  POST /api/analyze  leaf photo -> disease class, confidence, top-3, remedy
  POST /api/chat     farmer question (+ recent turns) -> LLM answer (Groq, or Gemini), grounded in weather + mandi prices
  GET  /api/weather  current weather by lat/lon or city (cached 10 min)
  GET  /api/mandi    AGMARKNET prices for a market + commodity (cached 30 min)
  POST /api/tts      text -> base64 MP3 (gTTS), used when the browser has no voice
  GET  /healthz      liveness + which API keys are configured
"""
import base64
import difflib
import io
import itertools
import json
import mimetypes
import os
import re
import sys
import threading
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from functools import wraps

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
from gtts import gTTS

from leaf_model import LeafModel

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, 'web')
MODEL_DIR = os.path.join(BASE_DIR, 'model')

load_dotenv(os.path.join(BASE_DIR, '.env'))
mimetypes.add_type('application/manifest+json', '.webmanifest')

# LLM: Groq is used when GROQ_API_KEYS is set (comma-separated keys, used in rotation); Gemini otherwise.
GROQ_API_KEYS = [k.strip() for k in os.getenv('GROQ_API_KEYS', os.getenv('GROQ_API_KEY', '')).split(',') if k.strip()]
GROQ_MODEL = os.getenv('GROQ_MODEL', 'openai/gpt-oss-120b')
GROQ_URL = 'https://api.groq.com/openai/v1/chat/completions'
GEMINI_API_KEY = os.getenv('GEMINI_API_KEY')
GEMINI_MODEL = os.getenv('GEMINI_MODEL', 'gemini-2.5-flash')
OPENWEATHER_API_KEY = os.getenv('OPENWEATHER_API_KEY')
MANDI_API_KEY = os.getenv('MANDI_API_KEY')
RATE_LIMIT_PER_MIN = int(os.getenv('RATE_LIMIT_PER_MIN', '30'))  # per IP, per endpoint; 0 disables

LOW_CONFIDENCE = 0.6  # below this the UI warns that the photo may not be a supported leaf
SUPPORTED_LANGS = {'en', 'hi', 'bn', 'ta', 'te', 'mr', 'gu', 'kn', 'ml', 'pa', 'ur', 'or', 'as'}

OPENWEATHER_URL = 'https://api.openweathermap.org/data/2.5/weather'
OPENWEATHER_GEO_URL = 'https://api.openweathermap.org/geo/1.0/reverse'
MANDI_URL = 'https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070'


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------
# MobileNetV2 trained in PyTorch, exported to ONNX (training/export_onnx.py) and run with
# onnxruntime: same predictions, ~150 MB RAM instead of ~700 MB with PyTorch.
leaf_model = LeafModel(MODEL_DIR)
idx_to_class = leaf_model.classes


def predict_image(image_bytes, k=3):
    """Return the top-k [(class_name, probability 0..1), ...] for a leaf photo, best first."""
    return leaf_model.predict(image_bytes, k=k)


# Field-level remedies for the model's 15 classes (PlantVillage subset)
REMEDY_MAP = {
    'Pepper__bell___Bacterial_spot': 'Remove spotted leaves, avoid overhead watering, and spray a copper-based bactericide every 7-10 days. Use certified disease-free seed next season.',
    'Pepper__bell___healthy': 'Your pepper plant looks healthy. Keep watering at the base and check the underside of leaves weekly.',
    'Potato___Early_blight': 'Remove lower infected leaves and spray mancozeb or chlorothalonil every 7-10 days. Rotate with non-solanaceous crops next season.',
    'Potato___Late_blight': 'Act fast: remove and destroy infected plants, then spray metalaxyl + mancozeb. Avoid irrigation late in the day.',
    'Potato___healthy': 'Your potato plant looks healthy. Keep earthing up and watch for dark leaf patches after cool, wet weather.',
    'Tomato_Bacterial_spot': 'Remove infected leaves, avoid working in the field when plants are wet, and spray copper oxychloride with streptocycline.',
    'Tomato_Early_blight': 'Prune lower leaves touching the soil, mulch, and spray mancozeb or chlorothalonil every 7-10 days.',
    'Tomato_Late_blight': 'Remove infected plants immediately and spray metalaxyl + mancozeb. Improve spacing for airflow.',
    'Tomato_Leaf_Mold': 'Improve ventilation, reduce humidity, remove affected leaves, and spray a copper fungicide or chlorothalonil.',
    'Tomato_Septoria_leaf_spot': 'Remove spotted lower leaves, mulch to stop soil splash, and spray mancozeb or chlorothalonil.',
    'Tomato_Spider_mites_Two_spotted_spider_mite': 'Spray water on leaf undersides, then neem oil (3-5 ml per litre) or a miticide such as abamectin if severe.',
    'Tomato__Target_Spot': 'Remove infected leaves, improve airflow, and spray azoxystrobin or chlorothalonil.',
    'Tomato__Tomato_YellowLeaf__Curl_Virus': 'There is no cure: uproot infected plants, control whiteflies with yellow sticky traps and neem oil or imidacloprid, and use resistant varieties.',
    'Tomato__Tomato_mosaic_virus': 'Uproot infected plants, wash hands and tools with soap, avoid tobacco near plants, and use resistant seed.',
    'Tomato_healthy': 'Your tomato plant looks healthy. Stake the plant, water at the base, and inspect leaves weekly.',
}


# ---------------------------------------------------------------------------
# Small in-process helpers: TTL cache and per-IP rate limit (no extra services needed)
# ---------------------------------------------------------------------------
class TTLCache:
    """Thread-safe dict whose entries expire after `ttl` seconds."""

    def __init__(self, ttl, maxsize=512):
        self.ttl, self.maxsize = ttl, maxsize
        self._data, self._lock = {}, threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._data.get(key)
            if hit and hit[0] > time.monotonic():
                return hit[1]
            self._data.pop(key, None)
            return None

    def set(self, key, value):
        with self._lock:
            if len(self._data) >= self.maxsize:
                self._data.clear()
            self._data[key] = (time.monotonic() + self.ttl, value)

    def clear(self):
        with self._lock:
            self._data.clear()


weather_cache = TTLCache(ttl=600)          # 10 min
translation_cache = TTLCache(ttl=86400)    # remedy texts are fixed

_hits = defaultdict(deque)
_hits_lock = threading.Lock()


def client_ip():
    # Hugging Face / Render sit behind a proxy that sets X-Forwarded-For
    return (request.headers.get('X-Forwarded-For') or request.remote_addr or '?').split(',')[0].strip()


def rate_limited(fn):
    """Allow RATE_LIMIT_PER_MIN calls per minute per client IP; protects the free API quotas."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if RATE_LIMIT_PER_MIN > 0:
            now = time.monotonic()
            with _hits_lock:
                if len(_hits) > 10000:
                    _hits.clear()
                q = _hits[(fn.__name__, client_ip())]
                while q and now - q[0] > 60:
                    q.popleft()
                if len(q) >= RATE_LIMIT_PER_MIN:
                    return jsonify({'error': 'rate_limited',
                                    'reply': 'Too many requests. Please wait a minute and try again.'}), 429
                q.append(now)
        return fn(*args, **kwargs)
    return wrapper


def clean_lang(value):
    return value if value in SUPPORTED_LANGS else 'en'


# ---------------------------------------------------------------------------
# External services
# ---------------------------------------------------------------------------
_groq_turn = itertools.count()
RETRY_NEXT_KEY = {401, 403, 429}  # bad/over-limit key -> try the next one


def groq(prompt, timeout=30, temperature=0.4, max_tokens=1024):
    """Call Groq, starting from the next key in rotation and falling through to the
    other keys if one is rate-limited, rejected or the server errors. Raises if all fail."""
    n = len(GROQ_API_KEYS)
    start = next(_groq_turn)
    payload = {
        'model': GROQ_MODEL,
        'messages': [{'role': 'user', 'content': prompt}],
        'temperature': temperature,
        'max_completion_tokens': max_tokens,
    }
    if GROQ_MODEL.startswith('openai/gpt-oss'):
        payload['reasoning_effort'] = 'low'  # quicker answers; plenty for farm advice
    last_status = None
    for i in range(n):
        key = GROQ_API_KEYS[(start + i) % n]
        try:
            resp = requests.post(GROQ_URL, headers={'Authorization': f'Bearer {key}'}, json=payload, timeout=timeout)
        except requests.RequestException:
            last_status = 'network'
            continue
        if resp.status_code in RETRY_NEXT_KEY or resp.status_code >= 500:
            last_status = resp.status_code
            app.logger.warning('Groq key %d/%d returned HTTP %s, trying next', (start + i) % n + 1, n, resp.status_code)
            continue
        resp.raise_for_status()
        return resp.json()['choices'][0]['message']['content'].strip()
    raise RuntimeError(f'All {n} Groq keys failed (last: {last_status})')


def gemini(prompt, timeout=30, temperature=0.4, max_tokens=1024):
    """Call Gemini and return the text reply (raises on failure)."""
    url = f'https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent'
    payload = {'contents': [{'parts': [{'text': prompt}]}],
               'generationConfig': {'temperature': temperature, 'maxOutputTokens': max_tokens}}
    resp = requests.post(url, params={'key': GEMINI_API_KEY}, json=payload, timeout=timeout)
    resp.raise_for_status()
    return resp.json()['candidates'][0]['content']['parts'][0]['text'].strip()


def plain_text(text):
    """The chat UI shows plain text; strip the Markdown some models add anyway."""
    text = re.sub(r'\*\*(.+?)\*\*|__(.+?)__', lambda m: m.group(1) or m.group(2), text)
    text = re.sub(r'^#{1,6}\s*', '', text, flags=re.M)               # headings
    text = re.sub(r'^(\s*)[*\-+]\s+', r'\1• ', text, flags=re.M)     # bullets
    text = re.sub(r'(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])', r'\1', text)  # *italic*
    text = re.sub(r'`([^`]+)`', r'\1', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def with_deadline(fn, seconds):
    """Run fn() and return its result, or raise TimeoutError after `seconds` in total. requests'
    own timeouts don't cover everything (a DNS lookup, for one), so a stalled call could otherwise
    hang the visitor's request. The stalled thread is a daemon and is simply left behind."""
    box, done = {}, threading.Event()

    def run():
        try:
            box['value'] = fn()
        except Exception as exc:
            box['error'] = exc
        finally:
            done.set()

    threading.Thread(target=run, daemon=True).start()
    if not done.wait(seconds):
        raise TimeoutError(f'no answer within {seconds}s')
    if 'error' in box:
        raise box['error']
    return box['value']


LLM_DEADLINE = 12  # seconds per try; answers normally take 1-2 s
LLM_TRIES = 2


def llm(prompt, **kwargs):
    """Ask the configured model (Groq if keys are set, else Gemini). A stalled call is dropped
    after LLM_DEADLINE seconds and tried once more. Raises on failure."""
    if GROQ_API_KEYS:
        ask = groq
    elif GEMINI_API_KEY:
        ask = gemini
    else:
        raise RuntimeError('No LLM API key configured')
    for attempt in range(1, LLM_TRIES + 1):
        try:
            return with_deadline(lambda: ask(prompt, **kwargs), LLM_DEADLINE)
        except TimeoutError:
            app.logger.warning('llm call stalled (try %d/%d)', attempt, LLM_TRIES)
    raise TimeoutError('The model did not answer in time')


def translate_text(text, target_lang):
    """Translate advice into target_lang (ISO code); returns the original on failure."""
    if target_lang == 'en' or not text:
        return text
    cached = translation_cache.get((text, target_lang))
    if cached:
        return cached
    try:
        out = llm(
            f'Translate the following agricultural advice into the language with ISO code "{target_lang}". '
            f'Keep scientific names and pesticide ingredient names untranslated. Reply with the translation only.\n\n{text}',
            timeout=15,
        )
        translation_cache.set((text, target_lang), out)
        return out
    except Exception:
        return text


def generate_remedy(disease_name, lang='en'):
    try:
        return llm(
            'You are an expert plant pathologist. In one or two sentences, give a practical field-level remedy '
            'for this crop disease that an Indian farmer can follow. Plain text, no bullet points or asterisks. '
            'Do not state pesticide doses; say to follow the product label.\n'
            f'Language: {lang}\nDisease: {disease_name}',
            timeout=15, temperature=0.6, max_tokens=600,
        )
    except Exception:
        return 'Consult your local Krishi Vigyan Kendra for specific treatment options.'


def get_weather(lat=None, lon=None, city=None):
    """Return a dict with current weather (cached 10 min); defaults to Delhi. Raises on failure."""
    try:
        params = {'lat': round(float(lat), 2), 'lon': round(float(lon), 2)}  # ~1 km, better cache hits
    except (TypeError, ValueError):
        params = {'q': (city or 'Delhi')[:80]}
    key = tuple(sorted(params.items()))
    cached = weather_cache.get(key)
    if cached:
        return cached
    params.update(appid=OPENWEATHER_API_KEY, units='metric')
    resp = requests.get(OPENWEATHER_URL, params=params, timeout=10)
    resp.raise_for_status()
    data = resp.json()
    city_name = data.get('name') or city or 'your area'
    desc = data['weather'][0]['description']
    temp = data['main']['temp']
    wind_ms = (data.get('wind') or {}).get('speed')
    result = {
        'weather': f'{desc.capitalize()}, {temp}°C in {city_name}.',
        'city': city_name,
        'description': desc,
        'temp': temp,
        'feels_like': data['main'].get('feels_like'),
        'humidity': data['main'].get('humidity'),
        'wind_kmh': round(wind_ms * 3.6, 1) if wind_ms is not None else None,
        'icon': data['weather'][0].get('icon'),
        'state': reverse_state(params.get('lat'), params.get('lon')),
    }
    weather_cache.set(key, result)
    return result


def reverse_state(lat, lon):
    """Indian state for a lat/lon via OpenWeather reverse geocoding (used to pick the mandi state)."""
    if lat is None or lon is None:
        return None
    try:
        resp = requests.get(OPENWEATHER_GEO_URL, params={'lat': lat, 'lon': lon, 'limit': 1, 'appid': OPENWEATHER_API_KEY},
                            timeout=8)
        resp.raise_for_status()
        places = resp.json()
        return (places[0].get('state') if places else None) or None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Mandi prices: AGMARKNET publishes one dataset of the day's prices (~5-10k rows).
# Fetch it all once an hour and filter locally, so the UI can offer only the
# states and crops that actually have prices today.
# ---------------------------------------------------------------------------
MANDI_FIELDS = ('state', 'district', 'market', 'commodity', 'variety', 'arrival_date',
                'min_price', 'max_price', 'modal_price')
MANDI_TTL = 3600
MANDI_PAGE = 10000  # few big pages; many small ones get HTTP 429
MIN_PLAUSIBLE_PRICE = 100  # ₹ per quintal
# data.gov.in stalls requests that use the default python-requests User-Agent
HTTP_HEADERS = {'User-Agent': 'KrishiVaani/1.0 (+https://github.com/Ankit-Basu/KrishiVaaniAI)',
                'Accept': 'application/json'}
# data.gov.in often stalls requests from servers outside India (Render's nearest region is
# Singapore). MANDI_RELAY_URL points at web/api/mandi-day.js running on Vercel in Mumbai,
# which fetches the day's data from an Indian IP. Without it we call data.gov.in directly.
MANDI_RELAY_URL = os.getenv('MANDI_RELAY_URL', '').strip()
MANDI_RETRY_AFTER = 120  # seconds to wait after a failed download before trying again
_mandi = {'at': 0.0, 'records': [], 'loading': False, 'retry_at': 0.0, 'done': threading.Event(), 'source': None,
          'started': 0.0, 'attempts': 0, 'last_error': None, 'last_seconds': None}
_mandi['done'].set()
_mandi_lock = threading.Lock()


class MandiLoading(Exception):
    """Today's prices are still downloading in the background."""


class MandiUnavailable(Exception):
    """The last download failed and there is no earlier copy to serve."""


def _to_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def _mandi_page(offset):
    params = {'api-key': MANDI_API_KEY, 'format': 'json', 'limit': MANDI_PAGE, 'offset': offset}
    resp = requests.get(MANDI_URL, params=params, headers=HTTP_HEADERS, timeout=(5, 20))
    resp.raise_for_status()
    return resp.json()


MANDI_DOWNLOAD_DEADLINE = 40  # seconds for the whole relay download, not per read


def _get_json_with_deadline(url, deadline=MANDI_DOWNLOAD_DEADLINE):
    """GET a JSON document, giving up after `deadline` seconds in total. requests' own timeout is
    per socket read, so a server that trickles bytes slowly could otherwise keep us waiting forever."""
    started = time.monotonic()
    _mandi['phase'] = 'connecting'
    with requests.get(url, headers=HTTP_HEADERS, timeout=(5, 15), stream=True) as resp:
        resp.raise_for_status()
        chunks, size = [], 0
        for chunk in resp.iter_content(chunk_size=64 * 1024):
            chunks.append(chunk)
            size += len(chunk)
            _mandi['phase'] = f'downloading {size // 1024} KB'
            if time.monotonic() - started > deadline:
                raise TimeoutError(f'download exceeded {deadline}s ({size // 1024} KB received)')
    _mandi['phase'] = f'parsing {size // 1024} KB'
    return json.loads(b''.join(chunks))


def _download_rows():
    """Raw rows of today's AGMARKNET dataset, via the Mumbai relay or directly (pages in parallel)."""
    if MANDI_RELAY_URL:
        day = _get_json_with_deadline(MANDI_RELAY_URL)
        rows = day.get('records', [])
        if day.get('fields'):  # compact form: each row is a list in `fields` order
            rows = [dict(zip(day['fields'], row)) for row in rows]
        return rows, 'relay'
    first = _mandi_page(0)
    rows = list(first.get('records', []))
    total = int(first.get('total') or len(rows))
    offsets = range(MANDI_PAGE, min(total, 6 * MANDI_PAGE), MANDI_PAGE)
    with ThreadPoolExecutor(max_workers=2) as pool:
        for page in pool.map(_mandi_page, offsets):
            rows.extend(page.get('records', []))
    return rows, 'direct'


def fetch_mandi_day():
    """Today's records, cleaned: numeric prices, trimmed names, implausible prices dropped."""
    rows, source = _download_rows()
    _mandi['source'] = source
    _mandi['phase'] = f'cleaning {len(rows)} rows'
    out = []
    for r in rows:
        rec = {k: r.get(k) for k in MANDI_FIELDS}
        for k in ('min_price', 'max_price', 'modal_price'):
            rec[k] = _to_int(rec[k])
        # Below ₹100/quintal is a data-entry slip or a per-bunch price (leafy greens): skip it
        if rec['state'] and rec['commodity'] and (rec['modal_price'] or 0) >= MIN_PLAUSIBLE_PRICE:
            for k in ('state', 'district', 'market', 'commodity', 'variety'):
                rec[k] = (rec[k] or '').strip()
            out.append(rec)
    return out


MANDI_STUCK_AFTER = 90  # a download running longer than this is considered hung; start a new one


def _mandi_error(exc):
    """Short, key-free description of a download error (URLs can carry the api-key)."""
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    return f'{type(exc).__name__}' + (f' HTTP {status}' if status else '')


def _refresh_mandi(done):
    started = time.monotonic()
    try:
        fresh = fetch_mandi_day()
        if not fresh:
            raise RuntimeError('AGMARKNET returned no usable records')
        with _mandi_lock:
            _mandi.update(at=time.monotonic(), records=fresh, retry_at=0.0, last_error=None)
        app.logger.info('mandi prices loaded: %d records via %s in %.1fs',
                        len(fresh), _mandi['source'], time.monotonic() - started)
    except Exception as exc:
        err = _mandi_error(exc) + (f' ({exc})' if isinstance(exc, TimeoutError) else '') + f" during {_mandi.get('phase')}"
        app.logger.warning('mandi download failed (%s); retrying in %ss', err, MANDI_RETRY_AFTER)
        with _mandi_lock:
            _mandi.update(retry_at=time.monotonic() + MANDI_RETRY_AFTER, last_error=err)
    finally:
        with _mandi_lock:
            if _mandi['done'] is done:  # a newer attempt may have replaced a hung one
                _mandi['loading'] = False
            _mandi['last_seconds'] = round(time.monotonic() - started, 1)
        done.set()


def mandi_records(wait=8.0):
    """Today's records. Downloads happen in a background thread, so a slow or blocked
    data.gov.in can never tie up the web server: callers get the cached copy (even if stale)
    straight away, or wait at most `wait` seconds for the first download."""
    now = time.monotonic()
    with _mandi_lock:
        records = _mandi['records']
        if records and now - _mandi['at'] < MANDI_TTL:
            return records
        hung = _mandi['loading'] and now - _mandi['started'] > MANDI_STUCK_AFTER
        if hung or (not _mandi['loading'] and now >= _mandi['retry_at']):
            if hung:
                _mandi['last_error'] = f'previous download hung for over {MANDI_STUCK_AFTER}s'
            _mandi.update(loading=True, done=threading.Event(), started=now, attempts=_mandi['attempts'] + 1)
            threading.Thread(target=_refresh_mandi, args=(_mandi['done'],), daemon=True).start()
        if records:
            return records  # stale copy while a refresh runs
        done, loading = _mandi['done'], _mandi['loading']
    if loading and wait:
        done.wait(wait)
    with _mandi_lock:
        if _mandi['records']:
            return _mandi['records']
        if _mandi['loading']:
            raise MandiLoading()
    raise MandiUnavailable()


def _norm(s):
    return re.sub(r'[^a-z]', '', (s or '').lower())


STATE_ALIASES = {'kerala': 'keralam', 'chhattisgarh': 'chattisgarh', 'delhi': 'nctofdelhi',
                 'orissa': 'odisha', 'pondicherry': 'puducherry', 'jammuandkashmir': 'jammuandkashmir'}


def match_state(wanted, states):
    """Map a user/geocoder state name (e.g. 'Kerala', 'Delhi') to the dataset's spelling."""
    if not wanted:
        return None
    w = _norm(wanted)
    w = STATE_ALIASES.get(w, w)
    by_norm = {_norm(s): s for s in states}
    if w in by_norm:
        return by_norm[w]
    close = difflib.get_close_matches(w, by_norm, n=1, cutoff=0.8)
    return by_norm[close[0]] if close else None


def mandi_view(state=None, commodity=None, limit=12):
    """Prices for one crop in one state, best price first, plus what else is available today."""
    records = mandi_records()
    states = sorted({r['state'] for r in records})
    chosen_state = match_state(state, states) or match_state('Uttar Pradesh', states) or (states[0] if states else None)
    in_state = [r for r in records if r['state'] == chosen_state]
    crops = [c for c, _ in Counter(r['commodity'] for r in in_state).most_common()]
    chosen_crop = next((c for c in crops if _norm(c) == _norm(commodity)), None)
    if not chosen_crop and commodity:  # e.g. "Paddy" -> "Paddy(Common)"
        chosen_crop = next((c for c in crops if _norm(c).startswith(_norm(commodity))), None)
    chosen_crop = chosen_crop or (crops[0] if crops else None)
    rows = sorted((r for r in in_state if r['commodity'] == chosen_crop), key=lambda r: -r['modal_price'])
    modal = [r['modal_price'] for r in rows]
    return {
        'state': chosen_state,
        'commodity': chosen_crop,
        'requested_state_found': bool(state) and match_state(state, states) is not None,
        # False when the farmer asked for a crop that has no prices in this state today
        'requested_commodity_found': not commodity or (chosen_crop is not None and
                                                       _norm(chosen_crop).startswith(_norm(commodity))),
        'states': states,
        'commodities': crops,
        'records': rows[:limit],
        'summary': {
            'markets': len({(r['district'], r['market']) for r in rows}),  # a market can list several varieties
            'avg_modal': round(sum(modal) / len(modal)) if modal else None,
            'best': rows[0]['market'] if rows else None,
            'date': rows[0]['arrival_date'] if rows else None,
        },
    }


# ---------------------------------------------------------------------------
# App + static site
# ---------------------------------------------------------------------------
app = Flask(__name__, static_folder=None)
CORS(app)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16 MB uploads
app.config['SEND_FILE_MAX_AGE_DEFAULT'] = 3600

# Revalidated on every load (cheap 304s via ETag) so a new deploy is picked up immediately
NO_CACHE_FILES = {'index.html', 'sw.js', 'manifest.webmanifest', 'main.js', 'css/style.css'}


@app.after_request
def security_headers(resp):
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if request.path.startswith('/api/'):
        resp.headers.setdefault('Cache-Control', 'no-store')
    return resp


@app.errorhandler(413)
def too_large(_):
    return jsonify({'error': 'That file is too large (16 MB max).'}), 413


@app.route('/healthz')
def healthz():
    return jsonify({
        'ok': True,
        'model': {'arch': 'mobilenet_v2', 'runtime': 'onnxruntime', 'classes': len(idx_to_class)},
        'configured': {  # booleans only, never the keys
            'llm': bool(GROQ_API_KEYS or GEMINI_API_KEY),
            'openweather': bool(OPENWEATHER_API_KEY),
            'mandi': bool(MANDI_API_KEY or MANDI_RELAY_URL),
        },
        'mandi': {'via': 'relay' if MANDI_RELAY_URL else 'direct', 'records': len(_mandi['records']),
                  'loading': _mandi['loading'],
                  'age_min': round((time.monotonic() - _mandi['at']) / 60) if _mandi['records'] else None,
                  'attempts': _mandi['attempts'], 'last_error': _mandi['last_error'],
                  'last_seconds': _mandi['last_seconds'],
                  'running_s': round(time.monotonic() - _mandi['started']) if _mandi['loading'] else None,
                  'phase': _mandi.get('phase') if _mandi['loading'] else None},
        'llm': {'provider': 'groq' if GROQ_API_KEYS else 'gemini' if GEMINI_API_KEY else None,
                'model': GROQ_MODEL if GROQ_API_KEYS else GEMINI_MODEL,
                'keys': len(GROQ_API_KEYS) if GROQ_API_KEYS else int(bool(GEMINI_API_KEY))},
    })


@app.route('/')
@app.route('/<path:path>')
def site(path='index.html'):
    """Serve files from web/; unknown paths fall back to index.html.
    send_from_directory refuses paths outside web/, so .env and source stay private."""
    if path.startswith('api/'):
        return jsonify({'error': 'not found'}), 404
    if not os.path.isfile(os.path.join(WEB_DIR, path)):
        path = 'index.html'
    # HTML and the service worker must revalidate so new deploys show up immediately
    return send_from_directory(WEB_DIR, path, max_age=0 if path in NO_CACHE_FILES else None)


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.route('/api/analyze', methods=['POST'])
@rate_limited
def analyze():
    if 'image' not in request.files:
        return jsonify({'error': 'No image uploaded'}), 400
    lang = clean_lang(request.form.get('lang', 'en'))
    started = time.perf_counter()
    try:
        top = predict_image(request.files['image'].read())
    except Exception:
        return jsonify({'error': 'Could not read that file as an image.'}), 400
    elapsed_ms = round((time.perf_counter() - started) * 1000)

    predicted_class, confidence = top[0]
    remedy = REMEDY_MAP.get(predicted_class)
    remedy = translate_text(remedy, lang) if remedy else generate_remedy(predicted_class, lang)
    return jsonify({
        'class': predicted_class,
        'confidence': confidence,
        'confident': confidence >= LOW_CONFIDENCE,
        'top': [{'class': c, 'confidence': p} for c, p in top],
        'remedy': remedy,
        'lang': lang,
        'inference_ms': elapsed_ms,
    })


WEATHER_DEADLINE = 15        # the weather card
CHAT_WEATHER_DEADLINE = 5    # chat can answer without weather, so don't wait long


@app.route('/api/weather', methods=['GET'])
def weather():  # cached, so not rate limited
    try:
        lat, lon, city = (request.args.get(k) for k in ('lat', 'lon', 'city'))
        return jsonify(with_deadline(lambda: get_weather(lat, lon, city), WEATHER_DEADLINE))
    except Exception:
        app.logger.exception('weather lookup failed')
        return jsonify({'weather': 'Weather unavailable right now.'})


@app.route('/api/mandi', methods=['GET'])
def mandi():
    """?state=Punjab&commodity=Wheat (both optional). Returns today's prices for that crop
    in that state, best price first, plus the states/crops that have data today."""
    state = request.args.get('state', '').strip()[:60]
    commodity = request.args.get('commodity', '').strip()[:60]
    try:
        view = mandi_view(state, commodity)
    except MandiLoading:
        # First download still running: the page shows "loading" and asks again shortly
        return jsonify({'loading': True, 'retry_after': 5, 'prices': '', 'records': [], 'states': [], 'commodities': []})
    except MandiUnavailable:
        return jsonify({'prices': 'Mandi prices unavailable right now.', 'records': [], 'states': [], 'commodities': []})
    except Exception:
        app.logger.exception('mandi lookup failed')
        return jsonify({'prices': 'Mandi prices unavailable right now.', 'records': [], 'states': [], 'commodities': []})
    rows, s = view['records'], view['summary']
    if rows:
        view['prices'] = (
            f"{view['commodity']} in {view['state']} on {s['date']}: average modal price ₹{s['avg_modal']}/quintal "
            f"across {s['markets']} markets. " +
            '; '.join(f"{r['market']} ₹{r['modal_price']}" for r in rows[:5])
        )
    else:
        view['prices'] = 'No mandi price data found.'
    return jsonify(view)


@app.route('/api/tts', methods=['POST'])
@rate_limited
def tts():
    data = request.get_json(silent=True) or {}
    text, lang = str(data.get('text', ''))[:1500], clean_lang(data.get('lang', 'en'))
    if not text:
        return jsonify({'error': 'No text'}), 400
    try:
        fp = io.BytesIO()
        gTTS(text=text, lang=lang).write_to_fp(fp)
        return jsonify({'audio': base64.b64encode(fp.getvalue()).decode('utf-8')})
    except ValueError:
        return jsonify({'error': 'unsupported_lang'}), 400
    except Exception:
        app.logger.exception('tts failed')
        return jsonify({'error': 'tts_unavailable'}), 502


CHAT_PROMPT = """You are KrishiVaani AI, an Indian agriculture assistant.
- Only introduce yourself when the farmer greets you or asks who you are; otherwise answer directly.
- You may answer questions about crops, diseases, pests, weather, mandi prices and selling decisions, storage, or general agriculture.

Weather: {weather}
MandiPrices: {mandi}
PreferredLanguage: {lang}

### CropFacts
- Wheat: first irrigation about 21 days after sowing (20-25 days, crown root initiation stage). This is the
  most important one; do not advise it earlier. Later ones are usually at tillering, jointing, flowering and
  grain filling, depending on soil and rain.
- Hindi names: माहू, माहो, चेपा = aphids (an insect, not a disease); सफेद मक्खी = whitefly; झुलसा = blight.

### ConversationSoFar
{history}

### FarmerQuestion
{query}

### Guidelines
- Reply in the preferred language, in plain text: no Markdown, no asterisks, no headings, no tables.
- Keep it short and practical: at most about 120 words, or up to 5 short numbered steps.
- Pesticides (insecticide, fungicide, herbicide): suggest non-chemical steps and neem-based products first.
  Do not recommend a chemical by name, since some are banned or restricted in India; say the local Krishi Vigyan
  Kendra (KVK) can name one approved for that crop and pest. You may discuss a chemical the farmer names.
  NEVER state a dose, dilution, strength, spray volume or waiting period for any pesticide, neem included, even
  if asked or if one appears earlier in the conversation: tell the farmer to follow the product label, and to
  wear gloves and a mask.
- Use the crop facts below when they apply. If you are not sure of a number, say so instead of guessing.
- Only quote mandi prices that appear in MandiPrices above. Never invent prices, trends or percentages;
  if the needed prices are missing, say so and suggest picking the state and crop in the Mandi prices card.

### YourResponse
"""


def format_history(history, max_turns=6):
    """Last few chat turns as plain text, so follow-up questions keep their context."""
    if not isinstance(history, list):
        return '(none)'
    lines = []
    for turn in history[-max_turns:]:
        if isinstance(turn, dict) and turn.get('text'):
            who = 'Farmer' if turn.get('role') == 'user' else 'KrishiVaani'
            lines.append(f"{who}: {str(turn['text'])[:600]}")
    return '\n'.join(lines) or '(none)'


@app.route('/api/chat', methods=['POST'])
@rate_limited
def chat():
    data = request.get_json(silent=True) or {}
    query = str(data.get('query') or '').strip()[:1000]
    if not query:
        return jsonify({'reply': 'Please type a question.'}), 400
    try:
        current = with_deadline(lambda: get_weather(data.get('lat'), data.get('lon')), CHAT_WEATHER_DEADLINE)
        weather_context = 'Current weather: ' + current['weather']
    except Exception:
        weather_context = 'Weather data unavailable.'
    prompt = CHAT_PROMPT.format(
        weather=weather_context, mandi=str(data.get('mandi', ''))[:2000],
        lang=clean_lang(data.get('lang', 'en')), history=format_history(data.get('history')), query=query,
    )
    try:
        return jsonify({'reply': plain_text(llm(prompt))})
    except Exception:
        # Don't echo the exception: request errors can include API keys.
        app.logger.exception('llm chat failed')
        return jsonify({'reply': 'Sorry, the assistant is unavailable right now. Please try again.'})


# Start downloading today's prices at startup (in the background) so the first visitor doesn't wait
if (MANDI_API_KEY or MANDI_RELAY_URL) and 'pytest' not in sys.modules:
    try:
        mandi_records(wait=0)
    except (MandiLoading, MandiUnavailable):
        pass


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.getenv('PORT', 5000)), debug=os.getenv('FLASK_DEBUG') == '1')
