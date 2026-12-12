// End-to-end check of the phone page against a real forge server.
// Needs Node 20+ and jsdom:  npm i --no-save jsdom && node tests/app_smoke.mjs
import {spawn} from 'node:child_process';
import {mkdtempSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, dirname} from 'node:path';
import {fileURLToPath} from 'node:url';
import assert from 'node:assert/strict';
import {JSDOM} from 'jsdom';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const port = 18000 + Math.floor(Math.random() * 1000);
const base = `http://127.0.0.1:${port}/`;
const srv = spawn('python3', ['-m', 'forge.server'], {
  cwd: root, env: {...process.env, TL_DATA: mkdtempSync(join(tmpdir(), 'tl-')), TL_PORT: String(port), TL_BIND: '127.0.0.1', TL_SYNC_MINUTES: '9999'},
  stdio: ['ignore', 'ignore', 'ignore'],
});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const api = async (path, opts) => (await fetch(base + 'api/' + path, opts)).json();
const put = (path, body) => api(path, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});

try {
  for (let i = 0; i < 50; i++) { try { await api('health'); break; } catch (e) { await sleep(100); } }
  const today = new Date().toLocaleDateString('en-CA');
  await put('strength/sessions/fitbod-seed', {date: '2026-11-23', session: 'Fitbod', source: 'fitbod', updatedAt: '2026-11-23T12:00:00Z',
    sets: [{ex: 'squat', n: 1, w: 98.5, reps: 8}, {ex: 'bench', n: 1, w: 78.5, reps: 6}]});

  let offline = false;
  let dom;
  dom = new JSDOM(await (await fetch(base)).text(), {
    url: base, runScripts: 'dangerously', resources: 'usable', pretendToBeVisual: true,
    beforeParse(w) {
      w.fetch = (u, o) => (offline ? Promise.reject(new TypeError('offline')) : fetch(new URL(u, base), o));
      w.scrollTo = () => {}; w.HTMLElement.prototype.scrollIntoView = () => {};
    },
  });
  const w = dom.window, d = w.document;
  for (let i = 0; i < 60 && !d.querySelector('#c-squat'); i++) await sleep(100);
  const click = (sel, text) => { const b = [...d.querySelectorAll(sel)].find((x) => x.textContent.trim() === text); assert.ok(b, `no ${sel} "${text}"`); b.click(); };
  d.querySelector('.tabs [data-s=A]').click();
  const squat = d.querySelector('#c-squat').textContent;
  assert.match(squat, /Last in Fitbod: 98.5 × 8/);
  assert.match(squat, /Starting from your last Fitbod top set/);

  // Log a set with low-back pain.
  click('#c-squat .painbtn', 'Pain?');
  click('#c-squat .chips button', 'Low back');
  click('#c-squat .chips button', '1');
  click('#c-squat .ok', 'Done');
  await sleep(1500);
  let mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets[0].pain_site, 'low_back');
  assert.equal(mine[0].sets[0].weight_lb, 98.5);

  // Offline: the set waits in the outbox, then uploads.
  offline = true;
  click('#c-squat .ok', 'Done');
  await sleep(1200);
  assert.equal(w.TL.pending(), 1);
  offline = false;
  await w.TL.flushOutbox();
  mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets.length, 2);
  assert.equal(w.TL.pending(), 0);

  // Band chips on band-assisted pulls.
  d.querySelector('.tabs [data-s=B]').click();
  assert.ok(d.querySelector('#c-chinup .chips button'), 'band chips on chin-ups');

  // Template editor: swap the first A exercise for goblet squats.
  d.getElementById('histBtn').click();
  click('.pchips button', 'A');
  click('.trow button', 'Change');
  click('.picker .swaps button b', 'Goblet squat');
  await sleep(800);
  const t = await api('settings/templates');
  assert.equal(t.value.A[0].x[0][0], 'goblet');
  assert.ok(!d.querySelector('.picker'), 'picker closes');
  console.log('app smoke test: ok', today);
} finally {
  srv.kill();
  setTimeout(() => process.exit(process.exitCode || 0), 100);
}
