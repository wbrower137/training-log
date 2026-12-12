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

  // Supersets are laid out by round: squat 1, pull-up 1, rest, squat 2, pull-up 2.
  assert.ok(d.querySelector('.rounds #s-squat-1') && d.querySelector('.rounds #s-pullup-1'), 'pair 1 sets live in the rounds card');
  const timerText = () => d.getElementById('timer').firstChild.nodeValue;
  const timerLabel = () => d.getElementById('timerLabel').textContent;

  // Log a set with low-back pain.
  click('#s-squat-1 .painbtn', 'Pain?');
  click('#s-squat-1 .chips button', 'Low back');
  click('#s-squat-1 .chips button', '1');
  click('#s-squat-1 .ok', 'Done');
  assert.equal(timerText(), 'Go');
  assert.match(timerLabel(), /^Now: .+ · set 1, no rest$/);
  click('#s-pullup-1 .ok', 'Done');
  assert.match(timerText(), /^[12]:\d\d$/);
  assert.match(timerLabel(), /^Rest, then Back squat · set 2$/);
  await sleep(1500);
  let mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets[0].pain_site, 'low_back');
  assert.equal(mine[0].sets[0].weight_lb, 98.5);

  // Offline: the set waits in the outbox, then uploads.
  offline = true;
  click('#s-squat-2 .ok', 'Done');
  await sleep(1200);
  assert.equal(w.TL.pending(), 1);
  offline = false;
  await w.TL.flushOutbox();
  mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets.length, 3);
  assert.equal(w.TL.pending(), 0);

  // Timed set: 3-2-1 count-in on a full-screen timer, which Cancel closes.
  click('#s-farmer-1 .tstart', '▶ Start 0:45 timer');
  assert.equal(d.getElementById('ov').hidden, false);
  assert.equal(d.getElementById('ovLab').textContent, 'Get ready');
  assert.equal(d.getElementById('ovNum').textContent, '3');
  click('#ovBtn', 'Cancel');
  assert.equal(d.getElementById('ov').hidden, true);

  // Finish, then close out: forge's copy is checked set by set and the screen starts fresh.
  click('.finish .go', 'Finish session');
  click('.summary .closeout', 'Close out');
  for (let i = 0; i < 50 && !/closed out/.test(d.querySelector('main').textContent); i++) await sleep(100);
  assert.match(d.querySelector('.summary').textContent, /^Workout A closed out\. Forge has all 3 sets ✓$/);
  mine = await api('strength/sessions?source=log');
  assert.ok(mine.find((x) => x.id === today + '-A').app_state.closedAt, 'forge stores the close-out time');
  d.querySelector('.tabs [data-s=A]').click();
  assert.match(d.querySelector('.banner').textContent, /already closed out today/);
  assert.ok(!d.querySelector('.logged'), 'the closed session is not reopened');

  // Band chips on band-assisted pulls.
  d.querySelector('.tabs [data-s=B]').click();
  assert.ok(d.querySelector('#s-chinup-1 .chips button'), 'band chips on chin-ups');

  // Max-effort hold: count-in, then a stopwatch whose Stop fills in the seconds.
  click('#s-hang-1 .tstart', '▶ Start stopwatch');
  await sleep(4300);
  assert.equal(d.getElementById('ovBtn').textContent, 'Stop');
  click('#ovBtn', 'Stop');
  assert.match(d.getElementById('ovNum').textContent, /^0:0[12] ✓$/);
  click('#ovBtn', 'Close');
  assert.match(d.querySelector('#s-hang-1 input[aria-label="seconds"]').value, /^[12]$/);

  // Template editor: swap the first A exercise for goblet squats.
  d.getElementById('histBtn').click();
  assert.equal([...d.querySelectorAll('.mitem b')].map((b) => b.textContent).join(','), 'Progress,History,Session templates,Settings,Status');
  click('.mitem b', 'Progress');
  assert.ok(d.querySelector('#main .pcard') || d.querySelector('main .pcard'), 'progress shows a chart card per lift');
  assert.equal(d.querySelector('.pcard .phd b').textContent, 'Back squat');
  click('.back', '‹ More');
  click('.mitem b', 'Status');
  for (let i = 0; i < 40 && !/connected/.test(d.querySelector('main').textContent); i++) await sleep(100);
  assert.match(d.querySelector('main').textContent, /✓ connected/);
  click('.back', '‹ More');
  click('.mitem b', 'Session templates');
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
