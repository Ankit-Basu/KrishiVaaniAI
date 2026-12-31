// GET /api/mandi?state=Punjab&commodity=Wheat  (both optional)
// Vercel function in Mumbai (bom1). Today's prices for one crop in one state, best price first,
// plus the states/crops that have data today. Same response shape as the Flask /api/mandi.
// The raw day dataset comes from /api/mandi-day, which Vercel's CDN caches for 30 minutes,
// so this function is fast and data.gov.in is called rarely.
const MIN_PLAUSIBLE_PRICE = 100; // ₹/quintal; below this is a data-entry slip or a per-bunch price
const STATE_ALIASES = {
  kerala: 'keralam', chhattisgarh: 'chattisgarh', delhi: 'nctofdelhi', orissa: 'odisha', pondicherry: 'puducherry',
};
const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z]/g, '');
const toInt = (v) => { const n = Math.trunc(Number(v)); return Number.isFinite(n) ? n : null; };

let memo = { at: 0, rows: null }; // warm instances reuse the cleaned rows for 10 minutes

async function dayRows(req) {
  if (memo.rows && Date.now() - memo.at < 10 * 60 * 1000) return memo.rows;
  const url = process.env.MANDI_DAY_URL || `https://${req.headers.host}/api/mandi-day`;
  let day;
  try {
    const res = await fetch(url, { signal: AbortSignal.timeout(50000) });
    if (!res.ok) throw new Error(`mandi-day HTTP ${res.status}`);
    day = await res.json();
  } catch (err) {
    if (memo.rows) return memo.rows; // an older copy beats no prices
    throw err;
  }
  const records = (day.records || []).map((row) => Object.fromEntries(day.fields.map((f, i) => [f, row[i]])));
  const rows = [];
  for (const r of records) {
    const rec = {
      state: (r.state || '').trim(), district: (r.district || '').trim(), market: (r.market || '').trim(),
      commodity: (r.commodity || '').trim(), variety: (r.variety || '').trim(), arrival_date: r.arrival_date,
      min_price: toInt(r.min_price), max_price: toInt(r.max_price), modal_price: toInt(r.modal_price),
    };
    if (rec.state && rec.commodity && (rec.modal_price || 0) >= MIN_PLAUSIBLE_PRICE) rows.push(rec);
  }
  if (rows.length) memo = { at: Date.now(), rows };
  return rows;
}

function matchState(wanted, states) {
  if (!wanted) return null;
  let w = norm(wanted);
  w = STATE_ALIASES[w] || w;
  return states.find((s) => norm(s) === w)
    || states.find((s) => norm(s).startsWith(w) || w.startsWith(norm(s)))
    || null;
}

function view(rows, state, commodity, limit = 12) {
  const states = [...new Set(rows.map((r) => r.state))].sort();
  const chosenState = matchState(state, states) || matchState('Uttar Pradesh', states) || states[0] || null;
  const inState = rows.filter((r) => r.state === chosenState);
  const counts = new Map();
  for (const r of inState) counts.set(r.commodity, (counts.get(r.commodity) || 0) + 1);
  const crops = [...counts.entries()].sort((a, b) => b[1] - a[1]).map(([c]) => c);
  let crop = crops.find((c) => norm(c) === norm(commodity));
  if (!crop && commodity) crop = crops.find((c) => norm(c).startsWith(norm(commodity)));
  const found = !commodity || Boolean(crop);
  crop = crop || crops[0] || null;
  const list = inState.filter((r) => r.commodity === crop).sort((a, b) => b.modal_price - a.modal_price);
  const modal = list.map((r) => r.modal_price);
  const summary = {
    markets: new Set(list.map((r) => `${r.district}|${r.market}`)).size, // a market can list several varieties
    avg_modal: modal.length ? Math.round(modal.reduce((a, b) => a + b, 0) / modal.length) : null,
    best: list[0] ? list[0].market : null,
    date: list[0] ? list[0].arrival_date : null,
  };
  const top = list.slice(0, limit);
  const prices = top.length
    ? `${crop} in ${chosenState} on ${summary.date}: average modal price ₹${summary.avg_modal}/quintal across ` +
      `${summary.markets} markets. ` + top.slice(0, 5).map((r) => `${r.market} ₹${r.modal_price}`).join('; ')
    : 'No mandi price data found.';
  return {
    state: chosenState, commodity: crop, states, commodities: crops, records: top, summary, prices,
    requested_state_found: Boolean(state) && matchState(state, states) !== null,
    requested_commodity_found: found,
  };
}

module.exports = async (req, res) => {
  res.setHeader('Access-Control-Allow-Origin', '*'); // the Render-hosted page calls this too
  const q = new URL(req.url, 'http://x').searchParams;
  const state = (q.get('state') || '').slice(0, 60);
  const commodity = (q.get('commodity') || '').slice(0, 60);
  try {
    const rows = await dayRows(req);
    res.setHeader('Cache-Control', 'public, s-maxage=900, stale-while-revalidate=1800');
    res.status(200).json(view(rows, state, commodity));
  } catch (err) {
    console.error('mandi failed:', err.message);
    res.setHeader('Cache-Control', 'no-store');
    res.status(200).json({ prices: 'Mandi prices unavailable right now.', records: [], states: [], commodities: [] });
  }
};

module.exports.view = view; // for local tests
