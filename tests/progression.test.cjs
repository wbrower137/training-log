// Rule-engine tests. Run: node --test tests/*.cjs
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

test('top of range but only 1 left: build, and say what earns the step', () => {
  const r = P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 8, 1], [95, 8, 2]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.w, r.title], ['build', 95, 'Building reps']);
  assert.match(r.why, /only 1, 2 left\. 8 on every set with 2\+ left earns 115\./);
});

test('reps left not recorded: does not count toward a step', () => {
  const r = P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 8, null], [95, 8, null]])], opts('2026-12-10'));
  assert.strictEqual(r.kind, 'build');
  assert.match(r.why, /wasn’t recorded/);
});

test('short of the top: build, with the reps to beat', () => {
  const r = P.advise('bench', bar, [s('2026-12-08', 'bench', [[95, 6, 3], [95, 6, 2]])], opts('2026-12-10'));
  assert.deepStrictEqual([r.kind, r.why], ['build', 'Last time 6, 6 reps. Get 8 on every set with 2+ left, then 115.']);
});

test('after Dec 20 the step needs only the 1–2 target for lifts that spare the spine', () => {
  const at1 = (ex, d) => [s(d, ex, [[95, 8, 1], [95, 8, 1]])];
  assert.strictEqual(P.advise('bench', bar, at1('bench', '2026-12-19'), opts('2026-12-21')).kind, 'build'); // logged under the 2 target
  assert.strictEqual(P.advise('bench', bar, at1('bench', '2026-12-22'), opts('2026-12-24')).kind, 'up');
  assert.strictEqual(P.advise('squat', bar, at1('squat', '2026-12-22'), opts('2026-12-24')).kind, 'build'); // spine: still 2
});

test('suggestions are rounded down to a load the gear makes', () => {
  const snap = (d, w) => [...BAR].reverse().find((x) => x <= w) || BAR[0];
  const o = Object.assign(opts('2026-12-10', BAR, {w: 100, reps: 6, date: '2026-12-06'}), {snap});
  const r = P.advise('bench', bar, [], o);
  assert.deepStrictEqual([r.kind, r.w], ['start', 95]);
  assert.match(r.why, /Rounded down to 95/);
});

test('spine-loaded lifts wait 14 days between steps, others 7', () => {
  // Up to 95 on Dec 5, then every set at the top on Dec 12.
  const hist = (ex) => [s('2026-12-01', ex, [[75, 8, 2]]), s('2026-12-05', ex, [[95, 6, 2]]), s('2026-12-12', ex, [[95, 8, 2], [95, 8, 2]])];
  assert.strictEqual(P.advise('squat', bar, hist('squat'), opts('2026-12-15')).kind, 'settle');  // 10 days at 95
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

test('speed work never climbs by itself', () => {
  const sp = {kind: 'db', speed: true, rep: [5, 5]};
  const r = P.advise('speedsquat', sp, [s('2026-12-20', 'speedsquat', [[20, 5, 4], [20, 5, 4]])], opts('2026-12-27', DB));
  assert.deepStrictEqual([r.kind, r.w], ['hold', 20]);
});
