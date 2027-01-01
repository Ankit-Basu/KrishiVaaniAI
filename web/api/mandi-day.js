// Vercel serverless function, deployed in Mumbai (bom1, see web/vercel.json).
// data.gov.in often stalls requests from servers outside India, so the Flask backend on Render
// fetches the day's AGMARKNET prices through this relay (set MANDI_RELAY_URL on Render).
// Needs the MANDI_API_KEY environment variable in the Vercel project.
// Vercel's CDN caches the result for 30 minutes, so data.gov.in is called rarely.
//
// GET /api/mandi-day                today's prices (few rows in the morning; markets report through the day)
// GET /api/mandi-day?day=previous   the latest earlier day with a full set of prices, from the history dataset
const TODAY_URL = 'https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070';
const HISTORY_URL = 'https://api.data.gov.in/resource/35985678-0d79-46b4-9ed6-6f13308a1d24';
const FULL_DAY_ROWS = 1000; // fewer than this is a holiday or a partial day: look one day further back
const MAX_DAYS_BACK = 4;
// Few big pages: the day can exceed 16,000 rows, and a burst of 1,000-row requests gets HTTP 429.
const PAGE = 10000;
const MAX_ROWS = 60000;
const FIELDS = ['state', 'district', 'market', 'commodity', 'variety', 'arrival_date',
  'min_price', 'max_price', 'modal_price'];

// dd/mm/yyyy in India, `back` days ago
function indiaDate(back = 0, now = Date.now()) {
  const [y, m, d] = new Date(now + 5.5 * 3600e3 - back * 86400e3).toISOString().slice(0, 10).split('-');
  return `${d}/${m}/${y}`;
}

async function getPage(key, offset, date = null, retries = 2) {
  const qs = new URLSearchParams({ 'api-key': key, format: 'json', limit: String(PAGE), offset: String(offset) });
  if (date) qs.set('filters[Arrival_Date]', date);
  const res = await fetch(`${date ? HISTORY_URL : TODAY_URL}?${qs}`, {
    headers: { 'User-Agent': 'KrishiVaani/1.0 (+https://github.com/Ankit-Basu/KrishiVaaniAI)', Accept: 'application/json' },
    signal: AbortSignal.timeout(25000),
  });
  if (res.status === 429 && retries > 0) {
    await new Promise((r) => setTimeout(r, 2000));
    return getPage(key, offset, date, retries - 1);
  }
  if (!res.ok) throw new Error(`data.gov.in HTTP ${res.status}`);
  return res.json();
}

// The history dataset spells its columns State, Arrival_Date, ...
function toRow(r) {
  const lower = Object.fromEntries(Object.entries(r).map(([k, v]) => [k.toLowerCase(), v]));
  return FIELDS.map((f) => lower[f]);
}

module.exports = async (req, res) => {
  const key = process.env.MANDI_API_KEY;
  if (!key) {
    res.status(500).json({ error: 'MANDI_API_KEY is not set in this Vercel project' });
    return;
  }
  try {
    const previous = new URL(req.url, 'http://x').searchParams.get('day') === 'previous';
    let date = previous ? indiaDate(1) : null;
    let first = await getPage(key, 0, date);
    for (let back = 2; previous && back <= MAX_DAYS_BACK && !(Number(first.total) >= FULL_DAY_ROWS); back++) {
      date = indiaDate(back);
      first = await getPage(key, 0, date);
    }
    const total = Number(first.total) || 0;
    const offsets = [];
    for (let o = PAGE; o < Math.min(total, MAX_ROWS); o += PAGE) offsets.push(o);
    const rest = [];
    for (const o of offsets) rest.push(await getPage(key, o, date)); // one at a time, to stay under the rate limit
    // Rows are arrays in FIELDS order: about half the size of objects, well under Vercel's 4.5 MB response limit
    const records = [first, ...rest].flatMap((p) => p.records || []).map(toRow);
    res.setHeader('Cache-Control', 'public, s-maxage=1800, stale-while-revalidate=3600');
    res.status(200).json({ total: records.length, updated: first.updated_date || null, fields: FIELDS, records });
  } catch (err) {
    res.setHeader('Cache-Control', 'no-store');
    res.status(502).json({ error: String((err && err.message) || err) });
  }
};

module.exports.indiaDate = indiaDate;
module.exports.toRow = toRow;
