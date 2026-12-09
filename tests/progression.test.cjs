// Rule-engine tests. Run: node --test tests/
const test = require('node:test');
const assert = require('node:assert');
const P = require('../app/progression.js');

const BAR = [45, 65, 75, 95, 115, 125, 145];
const DB = [5, 7.5, 10, 12.5, 15, 17.5, 20, 22.5, 25, 30, 35, 40, 45, 50, 52.5];
const step = (L) => (d, w, dir) => {
  if (dir > 0) { const n = L.find((x) => x > w + 0.01); return n == null ? L[L.length - 1] : n; }
  const p = [...L].reverse().find((x) => x < w - 0.01); return p == null ? L[0] : p;
};
const opts = (today, L = BAR, baseline = null) => ({today, baseline, stepW: step(L), hasW: () => true, isTime: () => false});
const bar = {kind: 'bar', rep: [4, 8]};
const s = (date, ex, sets) => ({date, sets: sets.map(([w, reps, rir, pain]) => ({ex, w, reps, rir, pain}))});

test('first time: starts from the Fitbod top set', () => {
  const r = P.advise('bench', bar, [], opts('2026-12-10', BAR, {w: 95, reps: 7, date: '2026-10-19'}));
  assert.deepStrictEqual([r.kind, r.w], ['start', 95]);
});

test('every set at the top with 2 left: one step up', () => {
  const r = P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 8, 2], [95, 8, 2]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.w], ['up', 115]);
});

test('top of range but only 1 left: no step', () => {
  assert.strictEqual(P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 8, 1], [95, 8, 2]])], opts('2026-12-10')), null);
});

test('spine-loaded lifts wait 14 days between steps, others 7', () => {
  // Up to 95 on Dec 5, then every set at the top on Dec 12.
  const hist = (ex) => [s('2026-12-01', ex, [[75, 8, 2]]), s('2026-12-05', ex, [[95, 6, 2]]), s('2026-12-12', ex, [[95, 8, 2], [95, 8, 2]])];
  assert.strictEqual(P.advise('squat', bar, hist('squat'), opts('2026-12-15')).kind, 'hold');  // 10 days at 95
  assert.strictEqual(P.advise('squat', bar, hist('squat'), opts('2026-12-19')).kind, 'up');    // 14 days
  assert.strictEqual(P.advise('bench', bar, hist('bench'), opts('2026-12-15')).kind, 'up');
});

test('pain on the lift holds it', () => {
  const r = P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 8, 2, {site: 'shoulder_left', score: 2}]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.w], ['hold', 95]);
});

test('low-back pain on any lift holds spine-loaded lifts for a week', () => {
  const hist = [s('2026-12-06', 'squat', [[95, 8, 2], [95, 8, 2]]), s('2026-12-08', 'curl', [[25, 8, 2, {site: 'low_back', score: 1}]]),
    s('2026-12-13', 'squat', [[95, 8, 2], [95, 8, 2]])];
  assert.strictEqual(P.advise('squat', bar, hist.slice(0, 2), opts('2026-12-10')).kind, 'hold');  // 2 days after
  assert.strictEqual(P.advise('squat', bar, hist, opts('2026-12-16')).kind, 'up');                // 8 days after
});

test('ten days off: one step lighter', () => {
  const r = P.advise('bench', bar, [s('2026-11-28', 'bench', [[95, 6, 2]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.w], ['restart', 75]);
});

test('below the range twice: one step lighter', () => {
  const r = P.advise('bench', bar, [s('2026-12-04', 'bench', [[95, 3, 0]]), s('2026-12-08', 'bench', [[95, 4, 1], [95, 3, 0]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.w], ['down', 75]);
});

test('at the equipment ceiling: flagged, not invented', () => {
  const r = P.advise('dbrow', {kind: 'db', rep: [6, 10]}, [s('2026-12-08', 'dbrow', [[52.5, 10, 2], [52.5, 10, 3]])], opts('2026-12-10', DB));
  assert.deepStrictEqual([r.kind, r.w], ['ceiling', 52.5]);
});

test('three sessions stuck: flagged for review', () => {
  const hist = ['2026-12-01', '2026-12-04', '2026-12-08'].map((d) => s(d, 'bench', [[95, 6, 2], [95, 5, 2]]));
  assert.strictEqual(P.advise('bench', bar, hist, opts('2026-12-10')).kind, 'stall');
});

test('spine-loaded lifts always target 2 in reserve', () => {
  assert.strictEqual(P.rirTarget('squat', '2027-02-01'), 2);
  assert.strictEqual(P.rirTarget('curl', '2027-02-01'), 1);
});
