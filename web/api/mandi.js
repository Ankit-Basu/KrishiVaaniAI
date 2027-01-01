// GET /api/mandi?state=Punjab&commodity=Wheat  (both optional)
// Vercel function in Mumbai (bom1). Today's prices for one crop in one state, best price first,
// plus the states/crops that have data today. Same response shape as the Flask /api/mandi.
// The raw day dataset comes from /api/mandi-day, which Vercel's CDN caches for 30 minutes,
// so this function is fast and data.gov.in is called rarely.
const { indiaDate } = require('./mandi-day.js');

const MIN_PLAUSIBLE_PRICE = 100; // ₹/quintal; below this is a data-entry slip or a per-bunch price
const STATE_ALIASES = {
  kerala: 'keralam', chhattisgarh: 'chattisgarh', delhi: 'nctofdelhi', orissa: 'odisha', pondicherry: 'puducherry',
};
const norm = (s) => String(s || '').toLowerCase().replace(/[^a-z]/g, '');
const toInt = (v) => { const n = Math.trunc(Number(v)); return Number.isFinite(n) ? n : null; };

// Markets report through the day, so in the morning today's list is nearly empty. Until a state has
// today's prices for a crop, show that crop's prices from the previous day (clearly dated).
let memo = { at: 0, ttl: 0, rows: null, complete: false }; // warm instances reuse the cleaned rows
let memoPrev = { day: '', rows: null };

async function fetchDay(url, timeoutMs) {
  const res = await fetch(url, { signal: AbortSignal.timeout(timeoutMs) });
  if (!res.ok) throw new Error(`mandi-day HTTP ${res.status}`);
  return cleanRows(await res.json());
}

function cleanRows(day) {
  const rows = [];
  for (const row of day.records || []) {
    const r = Object.fromEntries(day.fields.map((f, i) => [f, row[i]]));
    const rec = {
      state: (r.state || '').trim(), district: (r.district || '').trim(), market: (r.market || '').trim(),
      commodity: (r.commodity || '').trim(), variety: (r.variety || '').trim(), arrival_date: r.arrival_date,
      min_price: toInt(r.min_price), max_price: toInt(r.max_price), modal_price: toInt(r.modal_price),
    };
    if (rec.state && rec.commodity && (rec.modal_price || 0) >= MIN_PLAUSIBLE_PRICE) rows.push(rec);
  }
  return rows;
}

// Today's rows, plus the previous day's rows for each state + crop with nothing today.
// A state + crop therefore never mixes prices from two days.
function mergeDays(today, previous) {
  const key = (r) => `${norm(r.state)}|${r.commodity.toLowerCase()}`;
  const have = new Set(today.map(key));
  return [...today, ...previous.filter((r) => !have.has(key(r)))];
}

async function dayRows(req) {
  if (memo.rows && Date.now() - memo.at < memo.ttl) return memo;
  const url = process.env.MANDI_DAY_URL || `https://${req.headers.host}/api/mandi-day`;
  const day = indiaDate();
  const [now, prev] = await Promise.allSettled([
    fetchDay(url, 50000),
    // `for` only gives the CDN a new cache entry each day
    memoPrev.day === day ? memoPrev.rows : fetchDay(`${url}?day=previous&for=${encodeURIComponent(day)}`, 50000),
  ]);
  for (const r of [now, prev]) if (r.status === 'rejected') console.error('mandi day failed:', r.reason.message);
  const today = now.status === 'fulfilled' ? now.value : [];
  const previous = prev.status === 'fulfilled' ? prev.value : [];
  if (previous.length) memoPrev = { day, rows: previous };
  const rows = mergeDays(today, previous);
  const complete = now.status === 'fulfilled' && previous.length > 0;
  if (!complete && memo.rows) return memo; // an older full copy beats a partial one
  if (!rows.length) throw new Error('no prices from either day');
  memo = { at: Date.now(), ttl: complete ? 10 * 60 * 1000 : 60 * 1000, rows, complete };
  return memo;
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
    previous_day: Boolean(summary.date) && summary.date !== indiaDate(), // today's prices aren't in yet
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
    const { rows, complete } = await dayRows(req);
    res.setHeader('Cache-Control', complete ? 'public, s-maxage=900, stale-while-revalidate=1800' : 'public, s-maxage=60');
    res.status(200).json(view(rows, state, commodity));
  } catch (err) {
    console.error('mandi failed:', err.message);
    res.setHeader('Cache-Control', 'no-store');
    res.status(200).json({ prices: 'Mandi prices unavailable right now.', records: [], states: [], commodities: [] });
  }
};

module.exports.view = view; // for tests
module.exports.mergeDays = mergeDays;
