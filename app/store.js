/* Storage for the logger: forge's API, with an outbox so nothing logged offline is lost.

   Every session the phone saves goes into the outbox (localStorage) first, then to forge.
   It leaves the outbox only after forge confirms it. The outbox is retried every 30 s,
   when the phone comes back online, and at start-up. Reads fall back to the last copy
   the phone fetched, so the app opens with history even when forge is out of reach.

   The app talks to this through a small document-style interface (collection/doc with
   get and set), which is all the page needs. */
(function () {
  const API = 'api/';
  const OUT = 'tl-outbox';
  const ls = (k, v) => {
    try {
      if (v === undefined) return JSON.parse(localStorage.getItem(k) || 'null');
      localStorage.setItem(k, JSON.stringify(v));
    } catch (e) { return null; }
  };

  async function getJSON(path) {
    try {
      const r = await fetch(API + path, {cache: 'no-store'});
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const j = await r.json();
      ls('tl-cache:' + path, j);
      return j;
    } catch (e) {
      const c = ls('tl-cache:' + path);
      if (c != null) return c;
      throw e;
    }
  }

  async function putJSON(path, body) {
    const r = await fetch(API + path, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  }

  // ---- the page's session document <-> forge's session record ----
  function toServer(doc) {
    const planned = {};
    for (const [orig, alt] of Object.entries(doc.swaps || {})) planned[alt] = orig;
    return {
      date: doc.date, session: doc.session, startedAt: doc.startedAt, finishedAt: doc.finishedAt, closedAt: doc.closedAt || null, updatedAt: doc.updatedAt,
      note: doc.note || '', swaps: doc.swaps || {}, warm: doc.warm || [], extraSets: doc.extraSets || {}, ramps: doc.ramps || {}, box: doc.box || {},
      source: doc.test ? 'test' : 'log',
      sets: (doc.sets || []).map((s) => ({ex: s.ex, planned: planned[s.ex] || null, n: s.n, w: s.w, reps: s.reps, sec: s.sec,
        rir: s.rir, pain: s.pain || null, band: s.band || null, t: s.t})),
    };
  }

  function fromServer(s) {
    return {
      id: s.id, date: s.date, session: s.template, startedAt: s.started_at, finishedAt: s.finished_at, closedAt: (s.app_state || {}).closedAt || null, updatedAt: s.updated_at,
      note: s.note || '', swaps: s.swaps || {}, warm: s.warmup || [], extraSets: (s.app_state || {}).extraSets || {}, ramps: (s.app_state || {}).ramps || {}, box: (s.app_state || {}).box || {},
      test: s.source === 'test' || undefined,
      sets: (s.sets || []).map((x) => {
        const o = {ex: x.exercise, n: x.set_no, w: x.weight_lb, reps: x.reps, sec: x.seconds, rir: x.rir, t: x.logged_at};
        if (x.pain_site) o.pain = {site: x.pain_site, score: x.pain_score};
        if (x.assist) o.band = x.assist;
        if (x.is_warmup) o.warmup = true;
        return o;
      }),
    };
  }

  // ---- outbox ----
  const outbox = () => ls(OUT) || {};
  async function send(id, doc) {
    const ob = outbox();
    ob[id] = doc;
    ls(OUT, ob);
    await putJSON('strength/sessions/' + encodeURIComponent(id), toServer(doc)); // throws when forge is unreachable
    const now = outbox();
    if (now[id] && now[id].updatedAt === doc.updatedAt) { delete now[id]; ls(OUT, now); }
  }
  let flushing = false;
  async function flushOutbox() {
    if (flushing) return;
    flushing = true;
    try { for (const [id, doc] of Object.entries(outbox())) await send(id, doc); } catch (e) { /* try again later */ }
    finally { flushing = false; }
  }
  window.addEventListener('online', flushOutbox);
  setInterval(flushOutbox, 30000);
  setTimeout(flushOutbox, 1500);

  const snap = (pairs) => ({docs: pairs.map(([id, v]) => ({id, data: () => v}))});

  const db = {
    collection(name) {
      const q = {
        orderBy: () => q,
        limit: () => q,
        async get() {
          if (name === 'workouts') {
            // Real sessions, plus recent test sessions so testing mode can pick up where it left off.
            const [real, test] = await Promise.all([getJSON('strength/sessions?source=log&limit=150'), getJSON('strength/sessions?source=test&limit=20').catch(() => [])]);
            const list = real.concat(test).map(fromServer);
            for (const [id, d] of Object.entries(outbox())) { // unsent edits win over forge's copy
              const i = list.findIndex((w) => w.id === id);
              if (i >= 0) list[i] = d; else list.push(d);
            }
            list.sort((a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
            return snap(list.map((d) => [d.id, d]));
          }
          if (name === 'baseline') return snap(Object.entries(await getJSON('strength/baseline')));
          if (name === 'history') {
            return snap(Object.entries(await getJSON('strength/history?source=fitbod')).map(([k, pts]) => [k, {points: pts}]));
          }
          throw new Error('unknown collection ' + name);
        },
      };
      return q;
    },
    doc(path) {
      const [col, id] = path.split('/');
      return {
        async get() {
          if (col !== 'settings') throw new Error('unsupported');
          const r = await getJSON('settings/' + id);
          return {exists: !!r.exists, data: () => r.value};
        },
        async set(v) {
          if (col === 'workouts') return send(id, v);
          if (col === 'settings') { ls('tl-cache:settings/' + id, {exists: true, value: v}); return putJSON('settings/' + id, v); }
          throw new Error('unsupported');
        },
      };
    },
  };

  window.TL = {flushOutbox, outbox, toServer, fromServer, pending: () => Object.keys(outbox()).length};
  window.claude = {use: async (n) => (n === 'db' ? db : null)};
})();
