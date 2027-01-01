// Run with: node --test tests/mandi.test.js
const test = require('node:test');
const assert = require('node:assert');
const { view, mergeDays } = require('../web/api/mandi.js');
const { indiaDate, toRow } = require('../web/api/mandi-day.js');

const row = (state, commodity, market, modal, date) => ({
  state, commodity, market, district: 'D', variety: 'Other', arrival_date: date,
  min_price: modal, max_price: modal, modal_price: modal,
});
const TODAY = indiaDate();
const YESTERDAY = indiaDate(1);

test('a crop with nothing today falls back to the previous day, and says so', () => {
  const rows = mergeDays([row('Telangana', 'Maize', 'A', 2000, TODAY)], [row('Punjab', 'Wheat', 'B', 2500, YESTERDAY)]);
  const v = view(rows, 'Punjab', 'Wheat');
  assert.equal(v.state, 'Punjab');
  assert.equal(v.summary.date, YESTERDAY);
  assert.equal(v.previous_day, true);
});

test("today's prices replace the previous day's and are never mixed with them", () => {
  const rows = mergeDays([row('Punjab', 'Wheat', 'A', 2400, TODAY)], [row('Punjab', 'Wheat', 'B', 9000, YESTERDAY)]);
  const v = view(rows, 'Punjab', 'Wheat');
  assert.deepEqual(v.records.map((r) => r.market), ['A']);
  assert.equal(v.previous_day, false);
});

test('dates follow India time and history columns are mapped', () => {
  const lateUtc = Date.UTC(2026, 11, 31, 20, 0); // 1:30 AM on 1 January in India
  assert.equal(indiaDate(0, lateUtc), '01/01/2027');
  assert.equal(indiaDate(1, lateUtc), '31/12/2026');
  assert.deepEqual(toRow({ State: 'Punjab', Arrival_Date: '31/12/2026', Modal_Price: 2500 }).filter(Boolean),
    ['Punjab', '31/12/2026', 2500]);
});
