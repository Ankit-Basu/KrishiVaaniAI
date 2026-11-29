// Vercel serverless function, deployed in Mumbai (bom1, see web/vercel.json).
// data.gov.in often stalls requests from servers outside India, so the Flask backend on Render
// fetches the day's AGMARKNET prices through this relay (set MANDI_RELAY_URL on Render).
// Needs the MANDI_API_KEY environment variable in the Vercel project.
// Vercel's CDN caches the result for 30 minutes, so data.gov.in is called rarely.
const URL = 'https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070';
const PAGE = 1000;
const FIELDS = ['state', 'district', 'market', 'commodity', 'variety', 'arrival_date',
  'min_price', 'max_price', 'modal_price'];

async function getPage(key, offset) {
  const qs = new URLSearchParams({ 'api-key': key, format: 'json', limit: String(PAGE), offset: String(offset) });
  const res = await fetch(`${URL}?${qs}`, {
    headers: { 'User-Agent': 'KrishiVaani/1.0 (+https://github.com/Ankit-Basu/KrishiVaaniAI)', Accept: 'application/json' },
    signal: AbortSignal.timeout(25000),
  });
  if (!res.ok) throw new Error(`data.gov.in HTTP ${res.status}`);
  return res.json();
}

module.exports = async (req, res) => {
  const key = process.env.MANDI_API_KEY;
  if (!key) {
    res.status(500).json({ error: 'MANDI_API_KEY is not set in this Vercel project' });
    return;
  }
  try {
    const first = await getPage(key, 0);
    const total = Number(first.total) || 0;
    const offsets = [];
    for (let o = PAGE; o < Math.min(total, 30 * PAGE); o += PAGE) offsets.push(o);
    const rest = await Promise.all(offsets.map((o) => getPage(key, o)));
    const records = [first, ...rest]
      .flatMap((p) => p.records || [])
      .map((r) => Object.fromEntries(FIELDS.map((f) => [f, r[f]])));
    res.setHeader('Cache-Control', 'public, s-maxage=1800, stale-while-revalidate=3600');
    res.status(200).json({ total: records.length, updated: first.updated_date || null, records });
  } catch (err) {
    res.setHeader('Cache-Control', 'no-store');
    res.status(502).json({ error: String((err && err.message) || err) });
  }
};
