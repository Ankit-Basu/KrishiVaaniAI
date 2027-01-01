"""Backend tests. External services (Groq/Gemini, OpenWeatherMap, AGMARKNET) are mocked,
so these run offline and need no API keys. Run with:  python -m pytest -q"""
import io
import os
import sys
import threading
import time

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as server  # noqa: E402


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')

    # streaming interface used by the relay download
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size=1):
        import json
        body = json.dumps(self._payload).encode()
        for i in range(0, len(body), chunk_size):
            yield body[i:i + chunk_size]


WEATHER_JSON = {
    'name': 'Pune',
    'weather': [{'description': 'light rain', 'icon': '10d'}],
    'main': {'temp': 24.3, 'feels_like': 25.0, 'humidity': 88},
    'wind': {'speed': 3.0},
}
def mandi_row(state, market, commodity, modal, district='Dist'):
    return {'state': state, 'district': district, 'market': market, 'commodity': commodity, 'variety': 'Other',
            'grade': 'FAQ', 'arrival_date': '29/11/2026', 'min_price': modal - 100, 'max_price': modal + 100,
            'modal_price': modal}


# 2,500 rows -> the API is paged (1,000 per page): 3 requests
MANDI_ROWS = (
    [mandi_row('Punjab', f'Mkt{i}', 'Wheat', 2400 + i) for i in range(30)]
    + [mandi_row('Punjab', 'Khanna', 'Potato', 900), mandi_row('Punjab', 'Khanna', 'Potato', 950)]  # two varieties
    + [mandi_row('Punjab', 'Patti', 'Carrot', 1)]  # data-entry slip: must be dropped
    + [mandi_row('Keralam', 'Mukkom', 'Banana', 4000)]
    + [mandi_row('Uttar Pradesh', f'Up{i}', 'Paddy(Common)', 2200) for i in range(2468)]
)


def fake_mandi_api(calls):
    def get(url, params=None, headers=None, **k):
        calls.append((params.get('offset'), headers.get('User-Agent', '')))
        off, lim = params['offset'], params['limit']
        return FakeResponse({'total': len(MANDI_ROWS), 'records': MANDI_ROWS[off:off + lim]})
    return get


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    for cache in (server.weather_cache, server.translation_cache):
        cache.clear()
    reset_mandi()
    server._hits.clear()
    monkeypatch.setattr(server, 'RATE_LIMIT_PER_MIN', 30)
    monkeypatch.setattr(server, 'MANDI_RELAY_URL', '')
    yield
    server._mandi['done'].wait(10)  # let any background download finish before the next test


def reset_mandi():
    server._mandi['done'].wait(10)
    server._mandi.update(at=0.0, records=[], loading=False, retry_at=0.0)


@pytest.fixture
def client():
    server.app.config['TESTING'] = True
    return server.app.test_client()


def leaf_jpeg():
    img = Image.new('RGB', (300, 300), (60, 140, 60))
    for x in range(100, 200):
        for y in range(120, 180):
            img.putpixel((x, y), (120, 90, 40))
    buf = io.BytesIO()
    img.save(buf, 'JPEG')
    buf.seek(0)
    return buf


# ---------------------------------------------------------------- site + security
def test_healthz_reports_model_and_key_booleans(client):
    data = client.get('/healthz').get_json()
    assert data['ok'] is True
    assert data['model']['classes'] == 15
    assert set(data['configured']) == {'llm', 'openweather', 'mandi'}
    assert all(isinstance(v, bool) for v in data['configured'].values())


def test_index_and_assets_served(client):
    res = client.get('/')
    assert res.status_code == 200 and b'KrishiVaani' in res.data
    assert res.headers['X-Content-Type-Options'] == 'nosniff'
    assert client.get('/main.js').status_code == 200
    manifest = client.get('/manifest.webmanifest')
    assert manifest.status_code == 200 and 'manifest+json' in manifest.content_type


@pytest.mark.parametrize('path', ['/.env', '/app.py', '/requirements.txt', '/model/index_to_name.json'])
def test_private_files_are_never_served(client, path):
    res = client.get(path)
    # Unknown paths fall back to the SPA page, never the file itself
    assert b'<!DOCTYPE html>' in res.data
    assert b'_API_KEY' not in res.data and b'import torch' not in res.data


def test_path_traversal_blocked(client):
    res = client.get('/..%2fapp.py')
    assert b'import torch' not in res.data


def test_unknown_api_route_is_json_404(client):
    res = client.get('/api/nope')
    assert res.status_code == 404 and res.get_json() == {'error': 'not found'}


# ---------------------------------------------------------------- analyze
def test_analyze_requires_image(client):
    assert client.post('/api/analyze').status_code == 400


def test_analyze_rejects_non_image(client):
    res = client.post('/api/analyze', data={'image': (io.BytesIO(b'not an image'), 'x.jpg')})
    assert res.status_code == 400
    assert 'Traceback' not in res.get_json()['error']


def test_analyze_returns_top3_and_remedy(client):
    res = client.post('/api/analyze', data={'image': (leaf_jpeg(), 'leaf.jpg'), 'lang': 'en'})
    assert res.status_code == 200
    data = res.get_json()
    assert data['class'] in server.idx_to_class.values()
    assert len(data['top']) == 3
    probs = [t['confidence'] for t in data['top']]
    assert probs == sorted(probs, reverse=True) and abs(probs[0] - data['confidence']) < 1e-9
    assert data['confident'] == (data['confidence'] >= server.LOW_CONFIDENCE)
    assert data['remedy'] == server.REMEDY_MAP[data['class']]
    assert isinstance(data['inference_ms'], int)


def test_remedy_translation_is_cached(client, monkeypatch):
    calls = []
    monkeypatch.setattr(server, 'llm', lambda prompt, **kw: calls.append(prompt) or 'अनुवादित उपाय')
    for _ in range(2):
        data = client.post('/api/analyze', data={'image': (leaf_jpeg(), 'leaf.jpg'), 'lang': 'hi'}).get_json()
        assert data['remedy'] == 'अनुवादित उपाय' and data['lang'] == 'hi'
    assert len(calls) == 1


def test_every_class_has_a_remedy():
    assert set(server.idx_to_class.values()) == set(server.REMEDY_MAP)


# ---------------------------------------------------------------- chat
def test_chat_requires_query(client):
    assert client.post('/api/chat', json={}).status_code == 400


def test_chat_sends_history_and_sanitises_lang(client, monkeypatch):
    seen = {}
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: {'weather': 'Clear, 30°C in Pune.'})
    monkeypatch.setattr(server, 'llm', lambda prompt, **kw: seen.setdefault('prompt', prompt) and 'Spray at dawn.')
    res = client.post('/api/chat', json={
        'query': 'And for potatoes?', 'lang': 'xx<script>',
        'history': [{'role': 'user', 'text': 'When should I spray tomatoes?'}, {'role': 'bot', 'text': 'Early morning.'}],
    })
    assert res.get_json()['reply'] == 'Spray at dawn.'
    prompt = seen['prompt']
    assert 'Farmer: When should I spray tomatoes?' in prompt and 'KrishiVaani: Early morning.' in prompt
    assert 'PreferredLanguage: en' in prompt and '<script>' not in prompt
    assert 'Clear, 30°C in Pune.' in prompt


def test_chat_failure_does_not_leak_details(client, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError('https://generativelanguage.googleapis.com/...?key=SECRET')
    monkeypatch.setattr(server, 'llm', boom)
    monkeypatch.setattr(server, 'get_weather', boom)
    reply = client.post('/api/chat', json={'query': 'hello'}).get_json()['reply']
    assert 'SECRET' not in reply and 'unavailable' in reply


# ---------------------------------------------------------------- weather + mandi
def test_weather_is_parsed_cached_and_has_state(client, monkeypatch):
    calls = []

    def get(url, params=None, **k):
        calls.append(url)
        if 'geo/1.0/reverse' in url:
            return FakeResponse([{'name': 'Pune', 'state': 'Maharashtra'}])
        return FakeResponse(WEATHER_JSON)
    monkeypatch.setattr(server.requests, 'get', get)
    for lat in ('18.5204', '18.5211'):  # same ~1 km cell -> served from cache
        data = client.get(f'/api/weather?lat={lat}&lon=73.8567').get_json()
    assert data['city'] == 'Pune' and data['humidity'] == 88 and data['wind_kmh'] == 10.8
    assert data['state'] == 'Maharashtra'
    assert len(calls) == 2  # one weather call + one reverse-geocode call


def test_weather_failure_returns_friendly_message(client, monkeypatch):
    monkeypatch.setattr(server.requests, 'get', lambda *a, **k: FakeResponse({'cod': 401}, status=401))
    assert client.get('/api/weather?city=Pune').get_json() == {'weather': 'Weather unavailable right now.'}


def test_mandi_downloads_all_pages_once_with_user_agent(client, monkeypatch):
    calls = []
    monkeypatch.setattr(server, 'MANDI_PAGE', 1000)
    monkeypatch.setattr(server.requests, 'get', fake_mandi_api(calls))
    for _ in range(3):
        client.get('/api/mandi?state=Punjab&commodity=Wheat')
    assert sorted(c[0] for c in calls) == [0, 1000, 2000]  # one day download, then cached
    assert all(ua.startswith('KrishiVaani/') for _, ua in calls)  # data.gov.in stalls python-requests' UA


def test_mandi_best_price_first_with_summary(client, monkeypatch):
    monkeypatch.setattr(server.requests, 'get', fake_mandi_api([]))
    data = client.get('/api/mandi?state=punjab&commodity=wheat').get_json()
    assert data['state'] == 'Punjab' and data['commodity'] == 'Wheat'
    prices = [r['modal_price'] for r in data['records']]
    assert prices == sorted(prices, reverse=True) and prices[0] == 2429 and len(prices) == 12
    assert data['summary']['markets'] == 30 and data['summary']['best'] == 'Mkt29'
    assert data['commodities'] == ['Wheat', 'Potato']  # only crops with prices in Punjab today
    assert data['states'] == ['Keralam', 'Punjab', 'Uttar Pradesh']
    assert 'Wheat in Punjab' in data['prices'] and 'Mkt29 ₹2429' in data['prices']
    assert set(data['records'][0]) == set(server.MANDI_FIELDS)


@pytest.mark.parametrize('asked, expected_state, crop, expected_crop', [
    ('Kerala', 'Keralam', '', 'Banana'),            # geocoder spelling -> dataset spelling
    ('Uttar Pradesh', 'Uttar Pradesh', 'Paddy', 'Paddy(Common)'),  # prefix match
    ('Atlantis', 'Uttar Pradesh', 'Wheat', 'Paddy(Common)'),       # unknown -> default state, its top crop
])
def test_mandi_state_and_crop_matching(client, monkeypatch, asked, expected_state, crop, expected_crop):
    monkeypatch.setattr(server.requests, 'get', fake_mandi_api([]))
    data = client.get('/api/mandi', query_string={'state': asked, 'commodity': crop}).get_json()
    assert (data['state'], data['commodity']) == (expected_state, expected_crop)


def test_mandi_failure_serves_last_good_copy(client, monkeypatch):
    monkeypatch.setattr(server.requests, 'get', lambda *a, **k: FakeResponse({}, status=500))
    data = client.get('/api/mandi').get_json()
    assert data['records'] == [] and 'unavailable' in data['prices']  # nothing cached yet -> friendly empty
    # a failed download backs off instead of hammering data.gov.in on every request
    assert server._mandi['retry_at'] > time.monotonic()
    reset_mandi()
    monkeypatch.setattr(server.requests, 'get', fake_mandi_api([]))
    assert client.get('/api/mandi?state=Punjab').get_json()['records']
    server._mandi['at'] = 0.0  # expire, then the API goes down
    monkeypatch.setattr(server.requests, 'get', lambda *a, **k: FakeResponse({}, status=503))
    assert client.get('/api/mandi?state=Punjab').get_json()['commodity'] == 'Wheat'  # stale copy served


def test_slow_mandi_source_never_blocks_the_server(client, monkeypatch):
    release = threading.Event()

    def stuck(*a, **k):
        release.wait(5)  # data.gov.in hanging
        return FakeResponse({}, status=504)
    monkeypatch.setattr(server.requests, 'get', stuck)
    monkeypatch.setattr(server, 'mandi_records', lambda wait=0.3, _f=server.mandi_records: _f(wait=wait))
    t = time.monotonic()
    data = client.get('/api/mandi?state=Punjab').get_json()
    assert data['loading'] is True and data['retry_after'] == 5 and time.monotonic() - t < 2
    t = time.monotonic()
    assert client.get('/healthz').status_code == 200 and time.monotonic() - t < 0.5
    release.set()


def test_mandi_uses_relay_when_configured(client, monkeypatch):
    seen = []
    monkeypatch.setattr(server, 'MANDI_RELAY_URL', 'https://relay.example/api/mandi-day')

    def get(url, **k):
        seen.append(url)
        fields = list(server.MANDI_FIELDS)
        return FakeResponse({'fields': fields, 'records': [[r[f] for f in fields] for r in MANDI_ROWS]})
    monkeypatch.setattr(server.requests, 'get', get)
    data = client.get('/api/mandi?state=Punjab&commodity=Wheat').get_json()
    assert data['summary']['markets'] == 30 and seen == ['https://relay.example/api/mandi-day']
    assert client.get('/healthz').get_json()['mandi']['via'] == 'relay'


def test_relay_download_has_a_total_deadline(monkeypatch):
    class Trickle(FakeResponse):
        def iter_content(self, chunk_size=1):
            while True:  # a server that keeps sending a byte now and then, forever
                time.sleep(0.05)
                yield b' '
    monkeypatch.setattr(server.requests, 'get', lambda *a, **k: Trickle({}))
    t = time.monotonic()
    with pytest.raises(TimeoutError):
        server._get_json_with_deadline('https://relay.example/x', deadline=0.3)
    assert time.monotonic() - t < 2


def test_chat_reply_markdown_is_stripped(client, monkeypatch):
    md = '## Steps\n1. **Inspect** the plant  \n- Spray *neem oil* `3 ml/L`\n\n\n\nDone'
    monkeypatch.setattr(server, 'llm', lambda *a, **k: md)
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: {'weather': 'x'})
    reply = client.post('/api/chat', json={'query': 'hi'}).get_json()['reply']
    assert reply == 'Steps\n1. Inspect the plant\n• Spray neem oil 3 ml/L\n\nDone'


# ---------------------------------------------------------------- Groq key rotation
def groq_ok(text='hello'):
    return FakeResponse({'choices': [{'message': {'content': f' {text} '}}]})


def test_groq_rotates_keys_across_calls(monkeypatch):
    used = []
    monkeypatch.setattr(server, 'GROQ_API_KEYS', ['k1', 'k2', 'k3'])
    monkeypatch.setattr(server, '_groq_turn', __import__('itertools').count())
    monkeypatch.setattr(server.requests, 'post',
                        lambda url, headers, **k: used.append(headers['Authorization']) or groq_ok())
    assert [server.llm('hi') for _ in range(4)] == ['hello'] * 4
    assert used == ['Bearer k1', 'Bearer k2', 'Bearer k3', 'Bearer k1']


def test_groq_falls_through_to_next_key_on_429(monkeypatch):
    used = []
    monkeypatch.setattr(server, 'GROQ_API_KEYS', ['k1', 'k2', 'k3'])
    monkeypatch.setattr(server, '_groq_turn', __import__('itertools').count())

    def post(url, headers, **k):
        used.append(headers['Authorization'])
        return FakeResponse({}, status=429) if headers['Authorization'] != 'Bearer k3' else groq_ok('from k3')
    monkeypatch.setattr(server.requests, 'post', post)
    assert server.llm('hi') == 'from k3'
    assert used == ['Bearer k1', 'Bearer k2', 'Bearer k3']


def test_groq_all_keys_limited_gives_polite_chat_reply(client, monkeypatch):
    monkeypatch.setattr(server, 'GROQ_API_KEYS', ['k1', 'k2'])
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: {'weather': 'x'})
    monkeypatch.setattr(server.requests, 'post', lambda *a, **k: FakeResponse({}, status=429))
    reply = client.post('/api/chat', json={'query': 'hi'}).get_json()['reply']
    assert 'unavailable' in reply and 'k1' not in reply


# ---------------------------------------------------------------- tts + rate limit
def test_stalled_model_call_is_dropped_and_retried(client, monkeypatch):
    calls = []

    def ask(prompt, **k):
        calls.append(1)
        if len(calls) == 1:
            time.sleep(2)  # stalls past every requests timeout
        return 'second try'
    monkeypatch.setattr(server, 'GROQ_API_KEYS', ['k1'])
    monkeypatch.setattr(server, 'groq', ask)
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: {'weather': 'x'})
    monkeypatch.setattr(server, 'LLM_DEADLINE', 0.2)
    assert client.post('/api/chat', json={'query': 'hi'}).get_json()['reply'] == 'second try'
    assert len(calls) == 2


def test_chat_answers_even_if_weather_stalls(client, monkeypatch):
    prompts = []
    monkeypatch.setattr(server, 'llm', lambda p, **k: prompts.append(p) or 'ok')
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: time.sleep(2))
    monkeypatch.setattr(server, 'CHAT_WEATHER_DEADLINE', 0.1)
    assert client.post('/api/chat', json={'query': 'hi'}).get_json()['reply'] == 'ok'
    assert 'Weather data unavailable' in prompts[0]


def test_tts_requires_text(client):
    assert client.post('/api/tts', json={}).status_code == 400


def test_rate_limit_returns_429(client, monkeypatch):
    monkeypatch.setattr(server, 'RATE_LIMIT_PER_MIN', 2)
    monkeypatch.setattr(server, 'llm', lambda *a, **k: 'ok')
    monkeypatch.setattr(server, 'get_weather', lambda *a, **k: {'weather': 'x'})
    codes = [client.post('/api/chat', json={'query': 'hi'}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    # a different client IP has its own budget
    res = client.post('/api/chat', json={'query': 'hi'}, headers={'X-Forwarded-For': '10.0.0.9'})
    assert res.status_code == 200


def test_mandi_counts_a_market_once_even_with_several_varieties(client, monkeypatch):
    monkeypatch.setattr(server.requests, 'get', fake_mandi_api([]))
    data = client.get('/api/mandi?state=Punjab&commodity=Potato').get_json()
    assert len(data['records']) == 2 and data['summary']['markets'] == 1
