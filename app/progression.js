/* Load suggestions. Deterministic: the same history always gives the same advice.
   The rules, in the order they are checked, are written out in docs/progression.md;
   keep the two in step. */
(function (root) {
  // Lifts that load the spine (weight on the back, or a loaded hinge). They progress
  // more slowly and always stop at least 2 reps short of failure.
  const SPINE = new Set(['squat', 'frontsquat', 'rdl', 'dbrdl', 'slrdl', 'goodmorning', 'row', 'landminerow']);
  const RIR_FLOOR = 2;          // a set only counts toward going up if it had 2+ reps left
  const GAP_DAYS = 10;          // a break this long restarts one step lighter
  const STEP_DAYS = 7;          // at most one step up per lift per week ...
  const SPINE_STEP_DAYS = 14;   // ... or per two weeks for spine-loaded lifts
  const BACK_PAIN_DAYS = 7;     // low-back pain anywhere holds spine-loaded lifts this long

  const day = (s) => Date.parse(s + 'T12:00:00Z') / 864e5;
  const working = (sets) => sets.filter((s) => !s.warmup);
  const topW = (sets) => Math.max(0, ...sets.map((s) => s.w || 0));
  const painOf = (s) => s.pain && s.pain.site && (s.pain.score == null || s.pain.score > 0);

  /**
   * ex       exercise key
   * d        exercise definition {kind, rep: [lo, hi], ...}
   * sessions past logged sessions, any order: [{date, sets: [{ex, w, reps, rir, pain, warmup}]}]
   * opts     {today, baseline: {w, reps, date} | null, stepW(d, w, dir), hasW(d), isTime(d)}
   * returns  null, or {kind, w, why}; kind is start | restart | hold | down | up | ceiling | stall
   */
  function advise(ex, d, sessions, opts) {
    if (!d || !opts.hasW(d) || opts.isTime(d) || !d.rep) return null;
    const [lo, hi] = d.rep;
    const spine = SPINE.has(ex);
    const today = day(opts.today);
    const past = sessions.filter((s) => s.date < opts.today).sort((a, b) => (a.date < b.date ? 1 : -1));
    const mine = past.map((s) => ({date: s.date, sets: working((s.sets || []).filter((x) => x.ex === ex))}))
      .filter((s) => s.sets.length && topW(s.sets) > 0);

    // 1. Never logged here: start from the last imported top set.
    if (!mine.length) {
      const b = opts.baseline;
      return b && b.w ? {kind: 'start', w: b.w, why: 'Starting from your last Fitbod top set (' + b.w + ' × ' + b.reps + ')'} : null;
    }
    const last = mine[0];
    const top = topW(last.sets);
    const down = opts.stepW(d, top, -1);

    // 2. Long break: one step lighter.
    const gap = Math.round(today - day(last.date));
    if (gap >= GAP_DAYS && down < top) return {kind: 'restart', w: down, why: gap + ' days since last time: restart one step lighter'};

    // 3. Pain on this lift last time: hold.
    if (last.sets.some(painOf)) return {kind: 'hold', w: top, why: 'Pain logged on this lift last time: same weight; swap it if the pain comes back'};

    // 4. Low-back pain anywhere recently: hold spine-loaded lifts.
    if (spine) {
      const hurt = past.find((s) => today - day(s.date) <= BACK_PAIN_DAYS && (s.sets || []).some((x) => painOf(x) && x.pain.site === 'low_back'));
      if (hurt) return {kind: 'hold', w: top, why: 'Low-back pain logged ' + hurt.date + ': holding spine-loaded lifts; the swap is an option today'};
    }

    // 5. Missed the bottom of the range two sessions running: one step lighter.
    const missed = (s) => s.sets.some((x) => (x.reps || 0) < lo);
    if (mine.length >= 2 && missed(mine[0]) && missed(mine[1]) && down < top) {
      return {kind: 'down', w: down, why: 'Below ' + lo + ' reps two sessions running: one step lighter'};
    }

    // 6. Every set at the top of the range with reps to spare: one step up, rate-limited.
    const qualifies = (s) => s.sets.every((x) => (x.reps || 0) >= hi && (x.rir == null || x.rir >= RIR_FLOOR));
    if (qualifies(last)) {
      const up = opts.stepW(d, top, 1);
      if (!(up > top)) return {kind: 'ceiling', w: top, why: 'At the heaviest load your equipment makes: add a slower lowering or a pause instead; flagged for review'};
      let since = last.date;                       // first session at the current top weight
      for (const s of mine) { if (topW(s.sets) === top) since = s.date; else break; }
      const wait = spine ? SPINE_STEP_DAYS : STEP_DAYS;
      const waited = Math.round(today - day(since));
      if (mine.some((s) => topW(s.sets) < top) && waited < wait) {
        return {kind: 'hold', w: top, why: 'Went up on ' + since + ': next step allowed after ' + (wait - waited) + ' more day' + (wait - waited === 1 ? '' : 's')};
      }
      return {kind: 'up', w: up, why: 'Every set reached ' + hi + ' reps with ' + RIR_FLOOR + '+ left last time'};
    }

    // 7. Three sessions at the same weight without qualifying: flag it.
    if (mine.length >= 3 && mine.slice(0, 3).every((s) => topW(s.sets) === top) && !mine.slice(0, 3).some(qualifies)) {
      return {kind: 'stall', w: top, why: 'Three sessions at ' + top + ' without reaching ' + hi + ' reps: flagged for review'};
    }
    return null;
  }

  const rirTarget = (ex, date) => (SPINE.has(ex) || date <= '2026-12-20' ? 2 : 1);
  const api = {advise, rirTarget, SPINE, constants: {RIR_FLOOR, GAP_DAYS, STEP_DAYS, SPINE_STEP_DAYS, BACK_PAIN_DAYS}};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.Progression = api;
})(this);
