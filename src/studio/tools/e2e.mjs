// End-to-end smoke test: load, add a note, transpose, undo/redo, delete,
// track filter, velocity, save, and check the server got the edits.
import { createRequire } from 'module';
const require = createRequire(import.meta.url);
// Playwright is a dev-only dependency: point PLAYWRIGHT_DIR at an install if
// it is not resolvable from node_modules.
const PW = process.env.PLAYWRIGHT_DIR || 'playwright';
const { chromium } = require(PW);

const URL = process.argv[2] || 'http://127.0.0.1:8791/';
const browser = await chromium.launch({ channel: 'msedge' });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
const errs = [];
page.on('pageerror', e => errs.push(e.message));
page.on('console', m => { if (m.type() === 'error' && !m.text().includes('favicon')) errs.push(m.text()); });

await page.goto(URL, { waitUntil: 'networkidle' });
await page.waitForFunction(() => document.querySelectorAll('#tracks .trk').length > 0, { timeout: 20000 });

const out = { steps: [] };
const log = (k, v) => out.steps.push([k, v]);
const hint = () => page.textContent('#hint');

log('piece', await page.inputValue('#pieceSelect'));
log('notes', await page.textContent('#statNotes'));
log('has_audio', await page.evaluate(() => !!document.getElementById('audio').getAttribute('src')));
log('tracks', String(await page.locator('#tracks .trk').count()));
log('snap_options', await page.evaluate(() =>
  [...document.querySelectorAll('#snap option')].map(o => o.value).join(',')));
log('ops_buttons', String(await page.locator('button[data-op]').count()));
log('instrument_picker', String(await page.evaluate(() =>
  document.querySelectorAll('#filterInst option').length)));

// --- 1. double-click empty area = add a note ---
const empty = await page.evaluate(() => {
  const s = document.getElementById('rollScroll');
  const r = s.getBoundingClientRect();
  return { px: r.left + 120, py: r.top + r.height * 0.6 };
});
await page.mouse.dblclick(empty.px, empty.py);
await page.waitForTimeout(250);
log('after_dblclick', await hint());
log('adds_in_doc', await page.evaluate(() => {
  const h = document.getElementById('selCount').textContent;
  return h;
}));

// --- 2. transpose the new note by +12 (button) ---
await page.click('button[data-op="transpose"][data-p="semitones:12"]');
await page.waitForTimeout(400);
log('transpose', await hint());
log('sel_after_transpose', await page.textContent('#selBox'));

// --- 3. undo x2 then redo ---
await page.keyboard.press('Control+z');
await page.waitForTimeout(150);
await page.keyboard.press('Control+z');
await page.waitForTimeout(150);
log('undo', await hint());
await page.keyboard.press('Control+Shift+z');
await page.waitForTimeout(150);
log('redo', await hint());

// --- 4. quantize ---
await page.keyboard.press('q');
await page.waitForTimeout(400);
log('quantize', await hint());

// --- 5. delete the note ---
await page.keyboard.press('Delete');
await page.waitForTimeout(200);
log('delete', await hint());

// --- 6. select all + velocity ramp ---
await page.keyboard.press('Control+a');
await page.waitForTimeout(150);
log('select_all', await page.textContent('#selCount'));
await page.click('button[data-op="velocity_ramp"][data-p="start:40,end:120,by:time"]');
await page.waitForTimeout(500);
log('ramp', await hint());

// --- 7. track filter by instrument ---
const filterInfo = await page.evaluate(() => {
  const sel = document.getElementById('filterInst');
  const opts = [...sel.options].filter(o => o.value);
  if (!opts.length) return { n: 0 };
  sel.value = opts[0].value;
  sel.dispatchEvent(new Event('change'));
  return { n: opts.length, picked: opts[0].textContent,
           visible: document.querySelectorAll('#tracks .trk').length,
           muted: document.querySelectorAll('#tracks .trk.hidden').length };
});
await page.waitForTimeout(250);
log('filter', pick(filterInfo));

// --- 8. solo first track, then preview request (may be slow: 60s cap) ---
await page.evaluate(() => {
  const b = document.querySelector('#tracks .trk .tbtn:nth-last-child(1)');
  if (b) b.click();
});
await page.waitForTimeout(200);
log('solo_clicked', await page.textContent('#hint'));

// --- 8.5 more ops: swing / key / chord / insert bar ---
let dialogSeen = null;
page.on('dialog', async d => { dialogSeen = { type: d.type(), message: d.message() };
  await d.accept('Cmaj7'); });
await page.selectOption('#moreOps', 'swing:0.5');
await page.waitForTimeout(500);
log('swing', await hint());
await page.selectOption('#moreOps', 'key');
await page.waitForTimeout(700);
log('key', await hint());
await page.selectOption('#moreOps', 'chord');
await page.waitForTimeout(900);
log('chord', await hint());
log('dialog', JSON.stringify(dialogSeen));
await page.selectOption('#moreOps', 'insertbar');
await page.waitForTimeout(800);
log('insertbar', await hint());
log('rev_endpoint', await page.evaluate(() =>
  fetch('/api/rev').then(r => r.json()).then(j => Object.keys(j).join('+'))));

// --- 9. pending edits reached the server ---
await page.waitForTimeout(800);
const pend = await page.evaluate(() => fetch('/api/pending_edits').then(r => r.json()));
log('pending_on_server', pend.edits ? pend.edits.length : -1);

// --- 10. save ---
let saveResp = null;
page.on('response', async r => {
  if (r.url().includes('/api/patch')) {
    try { saveResp = { status: r.status(), body: await r.text() }; } catch (e) {}
  }
});
try {
  await page.click('#btnSave');
  await page.waitForFunction(() => /已另存|失败|没有改动|保存中/.test(document.getElementById('hint').textContent), { timeout: 5000 });
  await page.waitForTimeout(6000);
  const saveHint = await hint();
  log('save', saveHint);
  log('save_kept_source', /原文件未动/.test(saveHint));
  log('save_response', saveResp ? saveResp.status + ' ' + String(saveResp.body).slice(0, 300) : 'no /api/patch response');
  log('pieces_after_save', await page.evaluate(() => fetch('/api/pieces').then(r => r.json()).then(a => a.length)));
} catch (e) {
  log('save_exception', e.message);
}

out.errors = errs;
console.log(JSON.stringify(out, null, 2));
await browser.close();

function pick(o) { return JSON.stringify(o); }
