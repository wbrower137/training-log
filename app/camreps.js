/* Rep counting from body landmarks, for the camera test page (cam.html).
   Pure logic, no camera: feed it one frame of landmarks at a time and it reports reps.
   The same input always gives the same output, so it is tested with synthetic motion
   in tests/camreps.test.cjs.

   Landmark numbering is MediaPipe Pose's (33 points, x and y as fractions of the image).

   How a rep is found. Each exercise is followed by one signal:
     squat      hip height, in % of trunk length (shoulder to hip) — needs only shoulder and hip
     RDL        trunk lean from vertical, in degrees — needs only shoulder and hip
     hip thrust hip angle (shoulder–hip–knee), smallest at the bottom — needs the knee too
   Shoulders and hips are almost always seen; ankles often aren't (feet out of the picture,
   plates in front of the shins), so knee angles and squat depth are reported only on frames
   where the knee and ankle are seen and inside the picture. The first real-gym test
   (27 Dec 2026) counted phantom reps when the knee angle was followed with the feet cut off.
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
    squat: {name: 'Squat', signal: 'hipHeight', unit: '%/s', rest: 'high', lift: 'back', minRange: 25, minLean: 15},
    rdl: {name: 'Romanian deadlift', signal: 'leanNeg', unit: '°/s', rest: 'high', lift: 'back', minRange: 25},
    hipthrust: {name: 'Single-leg hip thrust', signal: 'hip', unit: '°/s', rest: 'low', lift: 'away', minRange: 30, needsLeg: 'knee'},
  };

  const VIS_MIN = 0.5;          // a side counts as seen when its points average at least this
  const LOST_MS = 1000;         // no usable body this long: the rep in progress is dropped
  const STUCK_MS = 12000;       // away from rest this long: assume they walked off, start over
  const SMOOTH_MS = 60;         // time constant of the smoothing on the followed signal
  const MIN_PHASE_S = 0.25;     // a lowering or lift quicker than this is a tracking glitch, not a rep
  const MAX_PHASE_S = 6;        // one slower than this is walking about, not a rep

  function angle(a, b, c) {     // angle at b, degrees, 0–180
    const v1x = a[0] - b[0], v1y = a[1] - b[1], v2x = c[0] - b[0], v2y = c[1] - b[1];
    const n = Math.hypot(v1x, v1y) * Math.hypot(v2x, v2y);
    if (!n) return NaN;
    return Math.acos(Math.max(-1, Math.min(1, (v1x * v2x + v1y * v2y) / n))) * 180 / Math.PI;
  }

  // One frame → the measurements this page uses. aspect = image width / height, so angles
  // come out right in a portrait or landscape picture. Returns null if the body isn't seen.
  // ok: shoulder and hip seen (enough to count squats and RDLs). knee: also the knee seen and
  // in the picture. leg: also the ankle, so the knee angle and squat depth mean something.
  function measure(lm, aspect, side) {
    if (!lm || lm.length < 29) return null;
    const vis = (i) => (lm[i].visibility == null ? 1 : lm[i].visibility);
    const inPic = (i) => lm[i].y <= 1 && lm[i].y >= 0 && lm[i].x >= 0 && lm[i].x <= 1;
    const sideVis = (s) => (vis(LM.shoulder[s]) + vis(LM.hip[s]) + vis(LM.knee[s]) + vis(LM.ankle[s])) / 4;
    const v = [sideVis(0), sideVis(1)];
    const s = side == null ? (v[0] >= v[1] ? 0 : 1) : side;
    const core = Math.min(vis(LM.shoulder[s]), vis(LM.hip[s]));
    if (core < VIS_MIN) return {side: s, vis: core, ok: false};
    const kneeOk = vis(LM.knee[s]) >= VIS_MIN && inPic(LM.knee[s]);
    const legOk = kneeOk && vis(LM.ankle[s]) >= VIS_MIN && inPic(LM.ankle[s]);
    const p = (i) => [lm[i].x * aspect, lm[i].y];
    const sh = p(LM.shoulder[s]), hp = p(LM.hip[s]), kn = p(LM.knee[s]), an = p(LM.ankle[s]);
    const trunk = Math.hypot(sh[0] - hp[0], sh[1] - hp[1]);
    const thigh = Math.hypot(hp[0] - kn[0], hp[1] - kn[1]);
    const torso = Math.abs(Math.atan2(sh[0] - hp[0], hp[1] - sh[1]) * 180 / Math.PI);
    return {
      side: s, vis: core, ok: true, kneeOk, legOk,
      knee: legOk ? angle(hp, kn, an) : NaN,
      hip: kneeOk ? angle(sh, hp, kn) : NaN,
      torso,                      // trunk lean from vertical, 0 = upright, 90 = horizontal
      leanNeg: -torso,
      trunk, hipY: hp[1],         // hip height is worked out by the counter, which knows the trunk length
      // hip height relative to the knee, in thigh lengths: + hip above knee, 0 = parallel
      hipOverKnee: legOk && thigh ? (kn[1] - hp[1]) / thigh : NaN,
    };
  }

  const tol = (R) => Math.max(5, 0.15 * R);   // how close to rest counts as back at rest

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
    const top = restV - tol(R), bot = lo + 0.1 * R;   // same top level the counter completes at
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
      kneeAtFar: far && isFinite(far.knee) ? +far.knee.toFixed(1) : null,
      hipAtFar: far && isFinite(far.hip) ? +far.hip.toFixed(1) : null,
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
    let side = null, sm = null, lastT = null, lastSeen = null, ref = null;
    let state = 'init', restV = null, initBuf = [], buf = [], since = null;
    const reps = [];

    function reset(keepSide) {
      state = 'init'; restV = null; initBuf = []; buf = []; since = null; sm = null; ref = null;
      if (!keepSide) side = null;
    }

    function push(t, lm, aspect) {
      const m = measure(lm, aspect || 1, side);
      if (!m || !m.ok || (cfg.needsLeg && !m.kneeOk)) {
        if (lastSeen != null && t - lastSeen > LOST_MS && state !== 'init') reset(true);
        return {state: 'lost', angle: null, m, rep: null};
      }
      if (side == null) side = m.side;       // keep the first good side for the whole set
      lastSeen = t;
      const dt = lastT == null ? 0 : Math.max(0, t - lastT);
      lastT = t;
      // Hip height is the drop below the standing hip, in % of the standing trunk length. Both
      // are taken only while standing between reps: mid-rep the trunk looks shorter whenever the
      // lean has any part towards the camera, and the lifter may step nearer between sets.
      if (isFinite(m.trunk) && m.trunk > 0 && (state === 'init' || state === 'rest') && m.torso < 20) {
        if (!ref) ref = {hipY: m.hipY, trunk: m.trunk};
        else { const k = 1 - Math.exp(-dt / 700); ref.hipY += (m.hipY - ref.hipY) * k; ref.trunk += (m.trunk - ref.trunk) * k; }
      }
      m.hipHeight = ref ? -100 * (m.hipY - ref.hipY) / ref.trunk : NaN;
      const raw = turn(m[cfg.signal]);
      if (!isFinite(raw)) return {state, angle: null, m, rep: null};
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
        // follow the rest position: up quickly but not on one frame's spike, down slowly when
        // close (a lazier lockout), not at all on the way into a rep
        if (v > restV) restV += (v - restV) * (1 - Math.exp(-dt / 250));
        else if (restV - v < 6) restV += (v - restV) * (1 - Math.exp(-dt / 1500));
        buf.push(frame);
        while (buf.length > 2 && t - buf[0].t > 400) buf.shift();   // keep a little run-up
        if (v < restV - Math.max(8, cfg.minRange * 0.3)) { state = 'away'; since = t; }
      } else if (state === 'away') {
        buf.push(frame);
        let iLo = 0;
        for (let i = 1; i < buf.length; i++) if (buf[i].v < buf[iLo].v) iLo = i;
        const lo = buf[iLo].v;
        const R = restV - lo;
        let peak = -Infinity;                  // highest point since the bottom
        for (let i = iLo; i < buf.length; i++) peak = Math.max(peak, buf[i].v);
        // Back at rest; or most of the way back and heading down again (the rest level was
        // set too high, e.g. by a shuffle while unracking): then the peak is the real top.
        const backAtRest = R >= cfg.minRange && v >= restV - tol(R);
        const turned = R >= cfg.minRange && peak - lo >= 0.75 * R && v < peak - Math.max(4, 0.1 * R);
        if (backAtRest || turned) {
          if (turned && !backAtRest) {
            restV = peak;
            let iPk = iLo; for (let i = iLo; i < buf.length; i++) if (buf[i].v === peak) { iPk = i; break; }
            buf = buf.slice(0, iPk + 1);
          }
          rep = analyse(buf, restV, cfg);
          const bad = rep.away < MIN_PHASE_S || rep.back < MIN_PHASE_S || rep.away > MAX_PHASE_S || rep.back > MAX_PHASE_S ||
            (cfg.minLean && rep.torsoAtFar != null && rep.torsoAtFar < cfg.minLean);
          if (bad) {                          // a jump in the tracking, or walking about: not a rep
            rep = null; state = turned && !backAtRest ? 'away' : 'rest';
            buf = state === 'away' ? buf.slice(-1).concat([frame]) : [frame]; since = t;
            return {state, angle: cfg.rest === 'low' ? -v : v, m, rep: null};
          }
          rep.n = reps.length + 1;
          const first = reps.concat([rep]).slice(0, 3).map((r) => r.speed || 0);
          const best = Math.max(...first);
          rep.loss = best > 0 && rep.speed != null ? +Math.max(0, 100 * (1 - rep.speed / best)).toFixed(0) : null;
          reps.push(rep);
          if (turned && !backAtRest) { state = 'away'; since = t; buf = buf.slice(-1).concat([frame]); }   // already on the way into the next rep
          else { state = 'rest'; buf = [frame]; }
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
