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
  for (let i = 0; i < 60 && !d.querySelector('.hero'); i++) await sleep(100);
  const click = (sel, text) => { const b = [...d.querySelectorAll(sel)].find((x) => x.textContent.trim() === text); assert.ok(b, `no ${sel} "${text}"`); b.click(); };
  const logTab = (s) => { d.querySelector('.tabs [data-v=log]').click(); d.querySelector('.stabs [data-s=' + s + ']').click(); };
  // Opens on Today: today's job, the week's bars and the plan table.
  assert.ok(d.querySelector('.hero h2'), 'Today shows today’s job');
  assert.equal(d.querySelectorAll('.wbar').length, 3);
  assert.equal(d.querySelectorAll('.wplan tr').length, 7);
  logTab('A');
  const squat = d.querySelector('#c-squat').textContent;
  assert.match(squat, /Last in Fitbod: 98.5 × 8/);
  assert.match(d.querySelector('#c-squat .why').textContent, /^→ 98.5 lb · Starting pointFirst time in this app: your last Fitbod top set was 98.5 × 8/);
  assert.match(d.querySelector('#c-squat .ramp').textContent, /Ramp sets done.*Bar \(28.5\) × 8, then 58.5 × 5/);
  d.querySelector('#c-squat .ramp input').click();

  // Supersets are laid out by round: squat 1, chest-supported row 1, rest, squat 2, row 2.
  assert.ok(d.querySelector('.rounds #s-squat-1') && d.querySelector('.rounds #s-chestrow-1'), 'pair 1 sets live in the rounds card');
  const timerText = () => d.getElementById('timer').firstChild.nodeValue;
  const timerLabel = () => d.getElementById('timerLabel').textContent;

  // Log a set with low-back pain.
  click('#s-squat-1 .painbtn', 'Pain?');
  click('#s-squat-1 .chips button', 'Low back');
  click('#s-squat-1 .chips button', '1');
  click('#s-squat-1 .ok', 'Done');
  assert.ok(d.querySelector('#s-squat-1 .rir.need'), 'Done without reps left asks for it');
  assert.ok(!d.querySelector('#s-squat-1 .logged'), 'and logs nothing');
  click('#s-squat-1 .rir button', '2');
  click('#s-squat-1 .ok', 'Done');
  assert.equal(timerText(), 'Go');
  assert.match(timerLabel(), /^Now: .+ · set 1, no rest$/);
  click('#s-chestrow-1 .rir button', '2');
  click('#s-chestrow-1 .ok', 'Done');
  assert.match(timerText(), /^[12]:\d\d$/);
  assert.match(timerLabel(), /^Rest, then Back squat · set 2$/);
  await sleep(1500);
  let mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets[0].pain_site, 'low_back');
  assert.equal(mine[0].sets[0].weight_lb, 98.5);
  assert.equal(mine[0].sets[0].rir, 2);
  assert.deepEqual(mine[0].app_state.ramps, {squat: true});

  // Offline: the set waits in the outbox, then uploads.
  offline = true;
  click('#s-squat-2 .rir button', '3');
  click('#s-squat-2 .ok', 'Done');
  await sleep(1200);
  assert.equal(w.TL.pending(), 1);
  offline = false;
  await w.TL.flushOutbox();
  mine = await api('strength/sessions?source=log');
  assert.equal(mine[0].sets.length, 3);
  assert.equal(w.TL.pending(), 0);

  // Timed set: 5-second count-in on a full-screen timer, which Cancel closes.
  click('#s-farmer-1 .tstart', '▶ Start 0:45 timer');
  assert.equal(d.getElementById('ov').hidden, false);
  assert.equal(d.getElementById('ovLab').textContent, 'Get ready');
  assert.equal(d.getElementById('ovNum').textContent, '5');
  click('#ovBtn', 'Cancel');
  assert.equal(d.getElementById('ov').hidden, true);

  // Finish, then close out: forge's copy is checked set by set and the screen starts fresh.
  click('.finish .go', 'Finish session');
  click('.summary .closeout', 'Close out');
  for (let i = 0; i < 50 && !/closed out/.test(d.querySelector('main').textContent); i++) await sleep(100);
  assert.match(d.querySelector('.summary').textContent, /^Workout A closed out\. Forge has all 3 sets ✓$/);
  mine = await api('strength/sessions?source=log');
  assert.ok(mine.find((x) => x.id === today + '-A').app_state.closedAt, 'forge stores the close-out time');
  logTab('A');
  assert.match(d.querySelector('.banner').textContent, /already closed out today/);
  assert.ok(!d.querySelector('.logged'), 'the closed session is not reopened');

  // Band chips on band-assisted pulls.
  logTab('B');
  assert.ok(d.querySelector('#s-chinup-1 .chips button'), 'band chips on chin-ups');
  assert.ok(!d.querySelector('#s-hang-1 .rir'), 'no reps-left row on a timed set');
  assert.ok(d.querySelector('#s-curl-1 .rir') || d.querySelector('#s-hammer-1 .rir'), 'reps-left row on a rep set');
  assert.ok(!/straight sets/.test(d.querySelector('main').textContent), 'B pairs one barbell lift per superset');
  assert.equal(d.querySelector('#c-stepup .chips [aria-pressed=true]').textContent, '18″');
  click('#c-stepup .chips button', '16″');
  assert.equal(d.querySelector('#c-stepup .chips [aria-pressed=true]').textContent, '16″');
  const lmIn = d.querySelector('#s-landminepress-1 input[aria-label*="sleeve"]');
  assert.ok(lmIn, 'landmine weight is per sleeve');
  logTab('Full');
  assert.ok(!/straight sets/.test(d.querySelector('main').textContent), 'Full pairs one barbell lift and one bench angle per superset');
  logTab('A');
  assert.ok(!/straight sets/.test(d.querySelector('main').textContent), 'A pairs one barbell lift and one bench angle per superset');
  assert.equal(d.querySelector('#c-slhipthrust .chips [aria-pressed=true]').textContent, '16″', 'single-leg hip thrusts start on the 16-inch side');
  assert.ok(!d.querySelector('#c-hipthrust') && !d.querySelector('#c-dbhipthrust'), 'loaded hip thrusts are retired');
  logTab('B');

  // Max-effort hold: count-in, then a stopwatch whose Stop fills in the seconds.
  click('#s-hang-1 .tstart', '▶ Start stopwatch');
  await sleep(6300);
  assert.equal(d.getElementById('ovBtn').textContent, 'Stop');
  click('#ovBtn', 'Stop');
  assert.match(d.getElementById('ovNum').textContent, /^0:0[12] ✓$/);
  click('#ovBtn', 'Close');
  assert.match(d.querySelector('#s-hang-1 input[aria-label="seconds"]').value, /^[12]$/);

  // Template editor: swap the first A exercise for goblet squats.
  d.getElementById('histBtn').click();
  assert.equal([...d.querySelectorAll('.mitem b')].map((b) => b.textContent).join(','), 'Week plan,History,Weight rules,Session templates,Settings,Camera test,Status');
  d.querySelector('.tabs [data-v=trends]').click();
  await sleep(800);
  for (const h of ['Overview', 'Strength', 'Cycling', 'Heart rate recordings', 'Body']) assert.ok([...d.querySelectorAll('.dsec h2')].some((x) => x.textContent === h), 'dashboard section ' + h);
  assert.match(d.querySelector('main').textContent, /Weeks with the planned lifts and rides/);
  assert.match(d.querySelector('main').textContent, /Heart rate at 150–175 W/);
  const cyc = [...d.querySelectorAll('.dsec')].find((x) => x.querySelector('h2').textContent === 'Cycling');
  assert.ok(cyc.classList.contains('collapsed'), 'sections start collapsed except Overview');
  cyc.querySelector('.dhead').click();
  assert.ok(!cyc.classList.contains('collapsed'));
  assert.equal(cyc.querySelector('.tog').textContent, 'Collapse ▴');
  click('.dall button', 'Collapse all');
  assert.equal(d.querySelectorAll('.dsec.collapsed').length, d.querySelectorAll('.dsec').length);
  d.getElementById('histBtn').click();
  click('.mitem b', 'Weight rules');
  assert.match(d.querySelector('main').textContent, /Earned it\. Every set at the top of the range/);
  assert.match(d.querySelector('main').textContent, /Barbell: 28\.5, 48\.5, 58\.5, 78\.5, 98\.5, 108\.5, 128\.5 lb/);
  click('.back', '‹ More');

  // Testing mode: saves to forge as a test session, which nothing else counts.
  click('.mitem b', 'Settings');
  d.querySelector('.check input').click();
  assert.match(d.querySelector('main').textContent, /Settings/);
  const liftsBefore = (() => { d.querySelector('.tabs [data-v=today]').click(); return d.querySelector('.wbar b').textContent; })();
  assert.ok(d.querySelector('.testbar'), 'Today says testing mode is on');
  assert.notEqual(liftsBefore, '0 / 3', 'Today still counts real sessions in testing mode');
  logTab('A');
  assert.match(d.querySelector('.testbar').textContent, /Testing mode/);
  click('#s-curl-1 .rir button', '1');
  click('#s-curl-1 .ok', 'Done');
  await sleep(1200);
  const tst = await api('strength/sessions?source=test');
  assert.equal(tst.length, 1);
  assert.ok(tst[0].id.endsWith('-A-test'));
  assert.ok(!(await api('strength/sessions?source=log')).some((x) => x.id.endsWith('-test')));
  click('.testbar button', 'Turn off');
  assert.ok(!d.querySelector('.testbar'), 'testing banner gone');
  d.querySelector('.tabs [data-v=trends]').click();
  click('.mitem b', 'Every lift over time');
  assert.ok(d.querySelector('#main .pcard') || d.querySelector('main .pcard'), 'progress shows a chart card per lift');
  assert.equal(d.querySelector('.pcard .phd b').textContent, 'Back squat');
  click('.back', '‹ Trends');
  d.getElementById('histBtn').click();
  click('.mitem b', 'Week plan');
  assert.equal(d.querySelectorAll('.plan-row select').length, 7);
  const sel = d.querySelectorAll('.plan-row select')[4];
  sel.value = 'Z2'; sel.dispatchEvent(new w.Event('change'));
  await sleep(400);
  assert.equal((await api('settings/weekplan')).value.days[4], 'Z2', 'week plan saved to forge');
  d.getElementById('histBtn').click();
  click('.mitem b', 'Settings');
  const sw = [...d.querySelectorAll('.swatch')];
  assert.deepEqual(sw.map((b) => b.textContent), ['Classic red', 'Orange', 'Gold', 'Navy'], 'highlight colours offered');
  assert.equal(d.querySelector('.swatch[aria-pressed=true]').textContent, 'Classic red', 'classic until chosen');
  sw[2].click(); await sleep(400);
  assert.equal(d.documentElement.style.getPropertyValue('--on-accent'), 'light-dark(#14213d,#14213d)', 'gold applied, dark text on it');
  assert.equal((await api('settings/accent')).value, 'gold', 'choice saved to forge');
  [...d.querySelectorAll('.swatch')][0].click(); await sleep(300);
  assert.equal(w.localStorage.getItem('gymlog-accent'), '"classic"', 'and back to the original');
  d.querySelector('.tabs [data-v=today]').click();
  assert.match(d.querySelector('.wbar:nth-of-type(2) b, .wbar b').textContent, /\d+ \/ \d+/);
  d.getElementById('histBtn').click();
  click('.mitem b', 'Status');
  for (let i = 0; i < 40 && !/Test sessions on forge/.test(d.querySelector('main').textContent); i++) await sleep(100);
  assert.match(d.querySelector('main').textContent, /✓ connected/);
  click('.gear button', 'Delete test sessions');
  click('.gear button', 'Tap again to delete 1');
  for (let i = 0; i < 40 && (await api('strength/sessions?source=test')).length; i++) await sleep(100);
  assert.equal((await api('strength/sessions?source=test')).length, 0);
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
