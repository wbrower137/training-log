/* Load suggestions. Deterministic: the same history always gives the same advice.
   The rules, in the order they are checked, are written out in docs/progression.md and on
   the logger's More → Weight rules page; keep the three in step. */
(function (root) {
  // Lifts that load the spine (weight on the back, or a loaded hinge). They progress
  // more slowly and always stop at least 2 reps short of failure.
  const SPINE = new Set(['squat', 'frontsquat', 'rdl', 'dbrdl', 'slrdl', 'goodmorning', 'row', 'landminerow']);
  const GAP_DAYS = 10;          // a break this long restarts one step lighter
  const STEP_DAYS = 7;          // at most one step up per lift per week ...
  const SPINE_STEP_DAYS = 14;   // ... or per two weeks for spine-loaded lifts
  const BACK_PAIN_DAYS = 7;     // low-back pain anywhere holds spine-loaded lifts this long
  const EASE_DATE = '2026-12-20'; // after this, lifts that don't load the spine target 1–2 reps left

  // Effort target, in reps left in the tank: 2, or 1 meaning "1–2". A set counts toward moving
  // up when it reaches the top of the rep range with at least this many left, so "room to spare"
  // means the same thing as the target you're asked to train at.
  const rirTarget = (ex, date) => (SPINE.has(ex) || date <= EASE_DATE ? 2 : 1);

  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const SITE = {low_back: 'Low-back', shoulder_left: 'Left-shoulder', shoulder_right: 'Right-shoulder', knee_left: 'Left-knee', knee_right: 'Right-knee', neck: 'Neck', other: 'Other'};
  const day = (s) => Date.parse(s + 'T12:00:00Z') / 864e5;
  const md = (s) => MONTHS[+s.slice(5, 7) - 1] + ' ' + +s.slice(8, 10);
  const addDays = (s, n) => new Date(Date.parse(s + 'T12:00:00Z') + n * 864e5).toISOString().slice(0, 10);
  const fmt = (w) => (Number.isInteger(w) ? String(w) : w.toFixed(1));
  const working = (sets) => sets.filter((s) => !s.warmup);
  const topW = (sets) => Math.max(0, ...sets.map((s) => s.w || 0));
  const painOf = (s) => s.pain && s.pain.site && (s.pain.score == null || s.pain.score > 0);
  const reps = (ss) => ss.map((x) => (x.reps == null ? '?' : x.reps)).join(', ');
  const left = (ss) => ss.map((x) => (x.rir == null ? '?' : x.rir >= 4 ? '4+' : x.rir)).join(', ');

  /**
   * ex       exercise key
   * d        exercise definition {kind, rep: [lo, hi], ...}
   * sessions past real sessions, any order: [{date, sets: [{ex, w, reps, rir, pain, warmup}]}]
   * opts     {today, baseline: {w, reps, date} | null, stepW(d, w, dir), hasW(d), isTime(d), snap(d, w)?}
   * returns  null, or {kind, w, title, why}
   *          kind: start | restart | hold | down | up | settle | ceiling | stall | build
   *          title: a few words (the verdict); why: one or two sentences (the evidence, and what's next)
   */
  function advise(ex, d, sessions, opts) {
    if (!d || !opts.hasW(d) || opts.isTime(d) || !d.rep) return null;
    const [lo, hi] = d.rep;
    const spine = SPINE.has(ex);
    const snap = opts.snap || ((dd, w) => w);
    const today = day(opts.today);
    const past = sessions.filter((s) => s.date < opts.today).sort((a, b) => (a.date < b.date ? 1 : -1));
    const mine = past.map((s) => ({date: s.date, sets: working((s.sets || []).filter((x) => x.ex === ex))}))
      .filter((s) => s.sets.length && topW(s.sets) > 0);
    const out = (kind, w, title, why) => {
      const v = snap(d, w);
      return {kind, w: v, title, why: why + (v !== w ? ' Rounded down to ' + fmt(v) + ', the nearest load your gear makes.' : '')};
    };

    // 1. Never logged here: start from the last imported top set.
    if (!mine.length) {
      const b = opts.baseline;
      if (!b || !b.w) return null;
      return out('start', b.w, 'Starting point', 'First time in this app: your last Fitbod top set was ' + fmt(b.w) + ' × ' + b.reps + (b.date ? ' on ' + md(b.date) : '') + '.');
    }
    const last = mine[0];
    const top = topW(last.sets);

    // Speed work: the load is a tool for moving fast, not something to build, so it never
    // climbs by itself.
    if (d.speed) return out('hold', top, 'Speed work', 'Same light load as last time. The point is moving it as fast as you can, so the weight doesn’t go up by itself: change it yourself if every rep stays quick and crisp.');
    const down = opts.stepW(d, top, -1);
    const up = opts.stepW(d, top, 1);
    const target = rirTarget(ex, opts.today);
    const goal = hi + ' on every set with ' + target + '+ left';

    // 2. Long break: one step lighter.
    const gap = Math.round(today - day(last.date));
    if (gap >= GAP_DAYS && down < top) return out('restart', down, 'Easing back in', gap + ' days since you last did this, so one step under ' + fmt(top) + '.');

    // 3. Pain on this lift last time: hold.
    const hurt = last.sets.find(painOf);
    if (hurt) return out('hold', top, 'Holding: pain last time', (SITE[hurt.pain.site] || 'Other') + ' pain' + (hurt.pain.score ? ' ' + hurt.pain.score + '/5' : '') + ' logged on ' + md(last.date) + '. Same weight; swap it if the pain comes back.');

    // 4. Low-back pain anywhere recently: hold spine-loaded lifts.
    if (spine) {
      const hb = past.find((s) => today - day(s.date) <= BACK_PAIN_DAYS && (s.sets || []).some((x) => painOf(x) && x.pain.site === 'low_back'));
      if (hb) return out('hold', top, 'Protecting your back', 'Low-back pain logged on ' + md(hb.date) + ', so spine-loaded lifts hold through ' + md(addDays(hb.date, BACK_PAIN_DAYS)) + '. The swap is an option today.');
    }

    // 5. Missed the bottom of the range two sessions running: one step lighter.
    const missed = (s) => s.sets.some((x) => (x.reps || 0) < lo);
    if (mine.length >= 2 && missed(mine[0]) && missed(mine[1]) && down < top) {
      return out('down', down, 'Resetting', 'Under ' + lo + ' reps two sessions running (' + reps(mine[1].sets) + ', then ' + reps(mine[0].sets) + '). One step lighter to rebuild.');
    }

    // 6. Every set at the top of the range with the target's reps to spare: one step up, rate-limited.
    const qualifies = (s) => s.sets.every((x) => (x.reps || 0) >= hi && x.rir != null && x.rir >= rirTarget(ex, s.date));
    if (qualifies(last)) {
      if (!(up > top)) return out('ceiling', top, 'Out of plates', 'Top of the range at the heaviest load your gear makes. Add a slower lowering or a pause instead; flagged for review.');
      let since = last.date;                       // first session at the current top weight
      for (const s of mine) { if (topW(s.sets) === top) since = s.date; else break; }
      const wait = spine ? SPINE_STEP_DAYS : STEP_DAYS;
      const waited = Math.round(today - day(since));
      if (mine.some((s) => topW(s.sets) < top) && waited < wait) {
        return out('settle', top, 'Letting it settle', 'You earned the next step, but you only moved up to ' + fmt(top) + ' on ' + md(since) + '. ' + (spine ? 'Spine-loaded lifts wait ' : 'Lifts wait ') + wait + ' days between steps: ' + fmt(up) + ' from ' + md(addDays(since, wait)) + '.');
      }
      return out('up', up, 'Earned it', 'Last time ' + reps(last.sets) + ' reps with ' + left(last.sets) + ' left: every set at the top of ' + lo + '–' + hi + ' with room to spare. +' + fmt(up - top) + ' lb.');
    }

    // 7. Three sessions at the same weight without qualifying: flag it.
    if (mine.length >= 3 && mine.slice(0, 3).every((s) => topW(s.sets) === top) && !mine.slice(0, 3).some(qualifies)) {
      return out('stall', top, 'Stalled: flagged', 'Three sessions at ' + fmt(top) + ' without ' + hi + ' on every set. Same weight today; worth a look at the next review.');
    }

    // 8. Otherwise: same weight, and say what would earn the next step.
    const next = up > top ? fmt(up) : 'a slower lowering';
    let why;
    if (last.sets.some((x) => (x.reps || 0) < hi)) why = 'Last time ' + reps(last.sets) + ' reps. Get ' + goal + ', then ' + next + '.';
    else if (last.sets.some((x) => x.rir == null)) why = 'The reps were there (' + reps(last.sets) + ') but reps left wasn’t recorded, so it doesn’t count yet. ' + goal[0].toUpperCase() + goal.slice(1) + ' earns ' + next + '.';
    else why = 'The reps were there (' + reps(last.sets) + ') with only ' + left(last.sets) + ' left. ' + goal[0].toUpperCase() + goal.slice(1) + ' earns ' + next + '.';
    return out('build', top, 'Building reps', why);
  }

  const api = {advise, rirTarget, SPINE, constants: {GAP_DAYS, STEP_DAYS, SPINE_STEP_DAYS, BACK_PAIN_DAYS, EASE_DATE}};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.Progression = api;
})(this);
