// Camera rep-counter tests with synthetic motion. Run: node --test tests/*.cjs
const test = require('node:test');
const assert = require('node:assert');
const C = require('../app/camreps.js');

// Builds the 33 landmarks of a side-on body (right side facing the camera, so the right
// points are visible) from a knee angle and a hip angle. y grows downwards as in images.
function body(knee, hip, {vis = 0.95, noise = 0, rnd = Math.random} = {}) {
  const rad = (d) => d * Math.PI / 180;
  const ankle = [0.5, 0.9];
  const L = 0.2;
  const shankTilt = (180 - knee) / 2;               // shin leans forward as the knee bends
  const sh = [Math.sin(rad(shankTilt)), -Math.cos(rad(shankTilt))];
  const knee_ = [ankle[0] + L * sh[0], ankle[1] + L * sh[1]];
  const thighDir = rot(sh, -(180 - knee));            // thigh folds back
  const hipP = [knee_[0] + L * thighDir[0], knee_[1] + L * thighDir[1]];
  const trunk = rot(thighDir, 180 - hip);             // trunk folds forward relative to thigh
  const shoulder = [hipP[0] + 0.3 * trunk[0], hipP[1] + 0.3 * trunk[1]];
  const lm = Array.from({length: 33}, () => ({x: 0.5, y: 0.5, visibility: 0.1}));
  const put = (i, p) => { lm[i] = {x: p[0] + (rnd() - 0.5) * noise, y: p[1] + (rnd() - 0.5) * noise, visibility: vis}; };
  put(12, shoulder); put(24, hipP); put(26, knee_); put(28, ankle);
  return lm;
  function rot(v, deg) { const a = rad(deg), c = Math.cos(a), s = Math.sin(a); return [v[0] * c - v[1] * s, v[0] * s + v[1] * c]; }
}

// Plays reps: rest, then each rep = lower over `down` s, hold `hold` s, lift over `up` s.
// path(f) gives [knee, hip] for f from 0 (rest) to 1 (far end).
function play(ex, path, reps, {fps = 30, rest = 1, noise = 0, seed = 1, endRest = 1} = {}) {
  let x = seed; const rnd = () => ((x = (x * 16807) % 2147483647) / 2147483647);
  const c = C.counter(ex);
  const out = [];
  let t = 0; const dt = 1000 / fps;
  const emit = (f) => { const [k, h] = path(f); const r = c.push(t, body(k, h, {noise, rnd}), 1); if (r.rep) out.push(r.rep); t += dt; };
  const hold = (s, f) => { for (let i = 0; i < s * fps; i++) emit(f); };
  const ease = (u) => 0.5 - 0.5 * Math.cos(Math.PI * u);
  hold(rest, 0);
  for (const r of reps) {
    for (let i = 0; i < r.down * fps; i++) emit(ease(i / (r.down * fps)));
    hold(r.hold || 0, 1);
    for (let i = 0; i < r.up * fps; i++) emit(1 - ease(i / (r.up * fps)));
    hold(r.gap ?? 0.8, 0);
  }
  hold(endRest, 0);
  return {reps: out, counter: c};
}

const squat = (f) => [178 - 88 * f, 175 - 85 * f];   // knee 178→90, hip 175→90
const rdl = (f) => [170 - 10 * f, 178 - 83 * f];      // knees soft, hip 178→95 (RDLs follow trunk lean)
const thrust = (f) => [90, 100 + 78 * f];             // far end = hips up at 178 (rest is the bottom)

test('angle helper', () => {
  assert.strictEqual(Math.round(C.angle([0, 0], [1, 0], [1, 1])), 90);
  assert.strictEqual(Math.round(C.angle([0, 0], [1, 0], [2, 0])), 180);
});

test('body builder gives the angles asked for', () => {
  const m = C.measure(body(120, 100), 1);
  assert.ok(Math.abs(m.knee - 120) < 0.5 && Math.abs(m.hip - 100) < 0.5, JSON.stringify(m));
  assert.strictEqual(m.side, 1);
});

test('squat: five reps counted with the right timing', () => {
  const {reps} = play('squat', squat, Array(5).fill({down: 3, hold: 0.5, up: 1}));
  assert.strictEqual(reps.length, 5);
  for (const r of reps) {
    // Squats follow hip height, which in this body moves non-linearly with the eased knee
    // angle, so the timed part of each phase is a little under the full 3 s and 1 s.
    assert.ok(r.lower > 0.9 && r.lower < 2.2, 'lower ' + r.lower);
    assert.ok(r.lift > 0.3 && r.lift < 0.8, 'lift ' + r.lift);
    assert.ok(r.pause > 0.4 && r.pause < 2, 'pause ' + r.pause);
    assert.ok(r.range > 25, 'range ' + r.range);
    assert.ok(Math.abs(r.kneeAtFar - 90) < 4, 'knee ' + r.kneeAtFar);
    assert.ok(r.torsoAtFar > 15, 'lean ' + r.torsoAtFar);
  }
});

test('squat: slowing reps show speed loss', () => {
  const ups = [0.8, 0.8, 0.9, 1.1, 1.4, 1.9];
  const {reps} = play('squat', squat, ups.map((u) => ({down: 2.5, hold: 0.3, up: u})));
  assert.strictEqual(reps.length, 6);
  assert.ok(reps[0].loss <= 2);
  assert.ok(reps[5].loss > 45 && reps[5].loss < 65, 'loss ' + reps[5].loss);
  for (let i = 3; i < 6; i++) assert.ok(reps[i].speed < reps[i - 1].speed);
});

test('squat: shallow dips are not reps', () => {
  const half = (f) => squat(f * 0.3);                // only ~26° of knee bend
  const {reps} = play('squat', half, Array(4).fill({down: 1, up: 1}));
  assert.strictEqual(reps.length, 0);
});

test('squat: survives landmark jitter', () => {
  const {reps} = play('squat', squat, Array(6).fill({down: 2.5, hold: 0.3, up: 1}), {noise: 0.01, seed: 7});
  assert.strictEqual(reps.length, 6);
});

test('squat at 15 frames a second still counts', () => {
  const {reps} = play('squat', squat, Array(4).fill({down: 2, up: 1}), {fps: 15});
  assert.strictEqual(reps.length, 4);
});

test('RDL follows the hip', () => {
  const {reps} = play('rdl', rdl, Array(5).fill({down: 3, hold: 0.2, up: 1.2}));
  assert.strictEqual(reps.length, 5);
  assert.ok(reps[0].torsoAtFar > 50, 'torso ' + reps[0].torsoAtFar);
  assert.ok(reps[0].kneeAtFar > 150);
});

test('hip thrust: rest is the bottom, the lift is leaving it', () => {
  const {reps} = play('hipthrust', thrust, Array(5).fill({down: 1, hold: 1, up: 2.5}));
  assert.strictEqual(reps.length, 5);
  assert.ok(reps[0].lift > 0.5 && reps[0].lift < 1.1, 'lift ' + reps[0].lift);
  assert.ok(Math.abs(reps[0].lower - 1.47) < 0.2, 'lower ' + reps[0].lower);
  assert.ok(reps[0].farAngle > 170, 'top ' + reps[0].farAngle);
});

test('losing the body mid-rep drops that rep and recovers', () => {
  const c = C.counter('squat');
  let t = 0; const step = (lm) => { const r = c.push(t, lm, 1); t += 33; return r; };
  for (let i = 0; i < 30; i++) step(body(178, 175));
  for (let i = 0; i < 30; i++) step(body(178 - 3 * i, 175 - 3 * i));
  for (let i = 0; i < 60; i++) step(body(120, 120, {vis: 0.1}));   // walked out of frame
  let n = 0;
  for (let i = 0; i < 30; i++) step(body(178, 175));
  for (let k = 0; k < 2; k++) {
    for (let i = 0; i < 30; i++) step(body(178 - 3 * i, 175 - 3 * i));
    for (let i = 0; i < 30; i++) { const r = step(body(88 + 3 * i, 85 + 3 * i)); if (r.rep) n++; }
    for (let i = 0; i < 20; i++) { const r = step(body(178, 175)); if (r.rep) n++; }
  }
  assert.strictEqual(n, 2);
  assert.strictEqual(c.reps.length, 2);
});

test('summary', () => {
  const {reps} = play('squat', squat, [{down: 2, up: 0.8}, {down: 2, up: 1.6}]);
  const s = C.summary(reps);
  assert.strictEqual(s.reps, 2);
  assert.ok(s.lastLoss > 30);
  assert.strictEqual(C.summary([]), null);
});

test('squat: feet out of the picture still counts, but reports no knee angle or depth', () => {
  const c = C.counter('squat'); let t = 0, n = 0, last = null;
  const ease = (u) => 0.5 - 0.5 * Math.cos(Math.PI * u);
  const push = (k, h) => {
    const lm = body(k, h);
    lm[28] = {x: lm[28].x, y: 1.12, visibility: 0.1};      // ankle below the frame, as in the first gym test
    const r = c.push(t, lm, 1); t += 33; if (r.rep) { n++; last = r.rep; }
  };
  for (let i = 0; i < 30; i++) push(178, 175);
  for (let k = 0; k < 3; k++) {
    for (let i = 0; i <= 60; i++) { const f = ease(i / 60); push(178 - 88 * f, 175 - 85 * f); }
    for (let i = 0; i <= 30; i++) { const f = 1 - ease(i / 30); push(178 - 88 * f, 175 - 85 * f); }
    for (let i = 0; i < 25; i++) push(178, 175);
  }
  assert.strictEqual(n, 3);
  assert.strictEqual(last.kneeAtFar, null);
  assert.strictEqual(last.hipOverKnee, null);
});

test('squat: stepping about upright is not a rep', () => {
  const c = C.counter('squat'); let t = 0, n = 0;
  // hips drop and rise (stepping towards the phone) with the trunk upright
  const push = (dy) => { const lm = body(178, 178); for (const i of [12, 24, 26]) lm[i] = {...lm[i], y: lm[i].y + dy};
    const r = c.push(t, lm, 1); t += 33; if (r.rep) n++; };
  for (let i = 0; i < 30; i++) push(0);
  for (let k = 0; k < 3; k++) { for (let i = 0; i < 30; i++) push(0.004 * i); for (let i = 30; i >= 0; i--) push(0.004 * i); for (let i = 0; i < 20; i++) push(0); }
  assert.strictEqual(n, 0);
});
