/* Rep counting from body landmarks, for the camera test page (cam.html).
   Pure logic, no camera: feed it one frame of landmarks at a time and it reports reps.
   The same input always gives the same output, so it is tested with synthetic motion
   in tests/camreps.test.cjs.

   Landmark numbering is MediaPipe Pose's (33 points, x and y as fractions of the image).

   How a rep is found. Each exercise is followed by one joint angle:
     squat      knee angle (hip–knee–ankle), 180° standing
     RDL        hip angle (shoulder–hip–knee), 180° standing
     hip thrust hip angle, smallest at the bottom
   "Rest" is the position between reps: standing for squat and RDL, the bottom for the
   hip thrust. A rep is leaving rest by at least the exercise's minimum range and coming
   back. Phase timing uses the 10 % and 90 % points of that rep's own range, so a slow
   start or a wobble at the top doesn't count as movement.
     away       rest → far end   (the lowering for squat and RDL, the lift for hip thrust)
     pause      time held at the far end (within 10 % of it)
     back       far end → rest
   Speed is the mean angular speed between those two points in the lifting phase, in °/s.
   Speed loss compares each rep with the fastest of the set's first three reps. */
(function (root) {
  const LM = {shoulder: [11, 12], hip: [23, 24], knee: [25, 26], ankle: [27, 28]};

  const EXERCISES = {
    squat: {name: 'Squat', signal: 'knee', rest: 'high', lift: 'back', minRange: 40},
    rdl: {name: 'Romanian deadlift', signal: 'hip', rest: 'high', lift: 'back', minRange: 35},
    hipthrust: {name: 'Hip thrust', signal: 'hip', rest: 'low', lift: 'away', minRange: 30},
  };

  const VIS_MIN = 0.5;          // a side counts as seen when its points average at least this
  const LOST_MS = 1000;         // no usable body this long: the rep in progress is dropped
  const STUCK_MS = 12000;       // away from rest this long: assume they walked off, start over
  const SMOOTH_MS = 60;         // time constant of the smoothing on the followed angle

  function angle(a, b, c) {     // angle at b, degrees, 0–180
    const v1x = a[0] - b[0], v1y = a[1] - b[1], v2x = c[0] - b[0], v2y = c[1] - b[1];
    const n = Math.hypot(v1x, v1y) * Math.hypot(v2x, v2y);
    if (!n) return NaN;
    return Math.acos(Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / n))) * 180 / Math.PI;
  }

  // One frame → the measurements this page uses. aspect = image width / height, so angles
  // come out right in a portrait or landscape picture. Returns null if the body isn't seen.
  function measure(lm, aspect, side) {
    if (!lm || lm.length < 29) return null;
    const vis = (i) => (lm[i].visibility == null ? 1 : lm[i].visibility);
    const sideVis = (s) => (vis(LM.shoulder[s]) + vis(LM.hip[s]) + vis(LM.knee[s]) + vis(LM.ankle[s])) / 4;
    const v = [sideVis(0), sideVis(1)];
    const s = side == null ? (v[0] >= v[1] ? 0 : 1) : side;
    if (v[s] < VIS_MIN) return {side: s, vis: v[s], ok: false};
    const p = (i) => [lm[i].x * aspect, lm[i].y];
    const sh = p(LM.shoulder[s]), hp = p(LM.hip[s]), kn = p(LM.knee[s]), an = p(LM.ankle[s]);
    const thigh = Math.hypot(hp[0] - kn[0], hp[1] - kn[1]);
    return {
      side: s, vis: v[s], ok: true,
      knee: angle(hp, kn, an),
      hip: angle(sh, hp, kn),
      // trunk lean from vertical, 0 = upright, 90 = horizontal
      torso: Math.abs(Math.atan2(sh[0] - hp[0], hp[1] - sh[1]) * 180 / Math.PI),
      // hip height relative to the knee, in thigh lengths: + hip above knee, 0 = parallel
      hipOverKnee: thigh ? (kn[1] - hp[1]) / thigh : NaN,
    };
  }

  function crossTime(buf, i0, i1, level, rising) {  // first crossing in buf[i0..i1], interpolated
    for (let i = Math.max(i0, 1); i <= i1; i++) {
      const a = buf[i - 1].v, b = buf[i].v;
      if (rising ? (a < level && b >= level) : (a > level && b <= level)) {
        const f = (level - a) / (b - a || 1);
        return buf[i - 1].t + f * (buf[i].t - buf[i - 1].t);
      }
    }
    return null;
  }

  // Works out one rep's numbers from the frames since it left rest.
  // buf entries: {t, v, m} where v is the followed angle turned so that rest is the high end.
  function analyse(buf, restV, cfg) {
    let iMin = 0;
    for (let i = 1; i < buf.length; i++) if (buf[i].v < buf[iMin].v) iMin = i;
    const lo = buf[iMin].v, R = restV - lo;
    const top = restV - Math.max(5, 0.1 * R), bot = lo + 0.1 * R;   // same top level the counter completes at
    const tAwayStart = crossTime(buf, 0, iMin, top, false) ?? buf[0].t;
    const tAwayEnd = crossTime(buf, 0, iMin, bot, false) ?? buf[iMin].t;
    let iLeave = iMin;                       // last frame still in the far-end zone
    for (let i = iMin; i < buf.length; i++) if (buf[i].v <= bot) iLeave = i;
    const tBackStart = crossTime(buf, iLeave, buf.length - 1, bot, true) ?? buf[iLeave].t;
    const tBackEnd = crossTime(buf, iLeave, buf.length - 1, top, true) ?? buf[buf.length - 1].t;
    const away = (tAwayEnd - tAwayStart) / 1000, pause = (tBackStart - tAwayEnd) / 1000, back = (tBackEnd - tBackStart) / 1000;
    const liftS = cfg.lift === 'back' ? back : away;
    const far = buf[iMin].m;                 // measurements at the far end of the rep
    const real = (x) => (cfg.rest === 'low' ? -x : x);   // undo the turn for display
    return {
      away: +away.toFixed(2), pause: +Math.max(0, pause).toFixed(2), back: +back.toFixed(2),
      lower: +(cfg.lift === 'back' ? away : back).toFixed(2),
      lift: +liftS.toFixed(2),
      range: +R.toFixed(1),
      restAngle: +real(restV).toFixed(1),
      farAngle: +real(lo).toFixed(1),
      speed: liftS > 0 ? +((top - bot) / liftS).toFixed(1) : null,
      kneeAtFar: far ? +far.knee.toFixed(1) : null,
      hipAtFar: far ? +far.hip.toFixed(1) : null,
      torsoAtFar: far ? +far.torso.toFixed(1) : null,
      hipOverKnee: far && isFinite(far.hipOverKnee) ? +far.hipOverKnee.toFixed(2) : null,
      t: Math.round(tBackEnd),
    };
  }

  // A counter for one exercise. push(t_ms, landmarks, aspect) once per frame; it returns
  // {state, angle, m, rep} where rep is set on the frame a rep completes.
  function counter(exKey, opts) {
    const cfg = Object.assign({}, EXERCISES[exKey], opts || {});
    const turn = (a) => (cfg.rest === 'low' ? -a : a);
    let side = null, sm = null, lastT = null, lastSeen = null;
    let state = 'init', restV = null, initBuf = [], buf = [], since = null;
    const reps = [];

    function reset(keepSide) {
      state = 'init'; restV = null; initBuf = []; buf = []; since = null; sm = null;
      if (!keepSide) side = null;
    }

    function push(t, lm, aspect) {
      const m = measure(lm, aspect || 1, side);
      if (!m || !m.ok) {
        if (lastSeen != null && t - lastSeen > LOST_MS && state !== 'init') reset(true);
        return {state: 'lost', angle: null, m, rep: null};
      }
      if (side == null) side = m.side;       // keep the first good side for the whole set
      lastSeen = t;
      const raw = turn(m[cfg.signal]);
      if (!isFinite(raw)) return {state, angle: null, m, rep: null};
      const dt = lastT == null ? 0 : Math.max(0, t - lastT);
      lastT = t;
      sm = sm == null ? raw : sm + (raw - sm) * (1 - Math.exp(-dt / SMOOTH_MS));
      const v = sm, frame = {t, v, m};
      let rep = null;

      if (state === 'init') {
        // wait for half a second of steady rest-like position before counting
        initBuf.push(frame);
        while (initBuf.length && t - initBuf[0].t > 500) initBuf.shift();
        const vs = initBuf.map((f) => f.v);
        if (initBuf.length >= 5 && t - initBuf[0].t >= 400 && Math.max(...vs) - Math.min(...vs) < 8) {
          restV = Math.max(...vs); state = 'rest';
        }
      } else if (state === 'rest') {
        // follow the rest position: rise at once, drift down slowly (a lazier lockout)
        restV = v > restV ? v : restV + (v - restV) * (1 - Math.exp(-dt / 1500)) * (restV - v < 6 ? 1 : 0);
        buf.push(frame);
        while (buf.length > 2 && t - buf[0].t > 400) buf.shift();   // keep a little run-up
        if (v < restV - Math.max(8, cfg.minRange * 0.3)) { state = 'away'; since = t; }
      } else if (state === 'away') {
        buf.push(frame);
        const lo = Math.min(...buf.map((f) => f.v));
        const R = restV - lo;
        if (R >= cfg.minRange && v >= restV - Math.max(5, 0.1 * R)) {
          rep = analyse(buf, restV, cfg);
          rep.n = reps.length + 1;
          const first = reps.concat([rep]).slice(0, 3).map((r) => r.speed || 0);
          const best = Math.max(...first);
          rep.loss = best > 0 && rep.speed != null ? +Math.max(0, 100 * (1 - rep.speed / best)).toFixed(0) : null;
          reps.push(rep);
          state = 'rest'; buf = [frame];
        } else if (R < cfg.minRange && v >= restV - 4) {
          state = 'rest'; buf = [frame];      // a partial dip: not a rep
        } else if (t - since > STUCK_MS) {
          reset(true);
        }
      }
      return {state, angle: cfg.rest === 'low' ? -v : v, m, rep};
    }

    return {push, reps, reset: () => reset(false), get side() { return side; }, cfg};
  }

  function summary(reps) {
    if (!reps.length) return null;
    const mean = (k) => +(reps.reduce((a, r) => a + (r[k] || 0), 0) / reps.length).toFixed(2);
    const sp = reps.map((r) => r.speed).filter((x) => x != null);
    return {
      reps: reps.length, lowerMean: mean('lower'), liftMean: mean('lift'), pauseMean: mean('pause'),
      firstSpeed: sp[0] ?? null, lastSpeed: sp[sp.length - 1] ?? null,
      lastLoss: reps[reps.length - 1].loss, rangeMean: mean('range'),
    };
  }

  const api = {EXERCISES, counter, measure, angle, summary, LM};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.CamReps = api;
})(this);
