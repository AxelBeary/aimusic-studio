// Node harness for the dependency-free Studio web app (no browser).
// 约定：每个 case 用独立的 ok 文案（含 case 名），pytest 断言该文案，
// 这样换个 case 名不会静默复用上一条消息。
// Loads src/studio/web/app.js inside a vm with a stub DOM and exposes
// window.__studioTest, so JavaScript-only regressions can run under pytest.
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const here = path.dirname(fileURLToPath(import.meta.url));
const src = fs.readFileSync(path.join(here, '..', 'web', 'app.js'), 'utf8');

const els = new Map();
const ctx = new Proxy({}, {
  get(target, key) {
    if (key in target) return target[key];
    return function () {};
  },
  set(target, key, value) { target[key] = value; return true; }
});
function el(id) {
  if (els.has(id)) return els.get(id);
  const node = {
    id, style: {}, dataset: {}, className: '', textContent: '', title: '',
    value: '36', checked: false, hidden: false,
    clientWidth: 800, clientHeight: 400, width: 0, height: 0,
    scrollLeft: 0, scrollTop: 0,
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    getContext() { return ctx; },
    addEventListener(type, fn) { (this.__h = this.__h || {})[type] = fn; },
    removeEventListener() {}, appendChild() {},
    setAttribute() {}, getAttribute() { return null; }, removeAttribute() {},
    dispatchEvent() {}, focus() {}, blur() {}, click() {},
    contains() { return false; },
    querySelector() { return null; }, querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 400 }; }
  };
  els.set(id, node);
  return node;
}
const never = new Promise(() => {});
const sandbox = {
  console, Math, Date, JSON, Object, Array, String, Number, Boolean, RegExp,
  Error, TypeError, Promise, Map, Set, Symbol, parseInt, parseFloat, isNaN,
  Infinity, NaN,
  setTimeout, clearTimeout, setInterval, clearInterval,
  performance: { now: () => Date.now() },
  addEventListener() {}, removeEventListener() {},
  requestAnimationFrame() { return 0; }, cancelAnimationFrame() {},
  devicePixelRatio: 2,
  localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
  navigator: { requestMIDIAccess: null },
  fetch() { return never; },
  alert() {}, confirm() { return false; }, prompt() { return null; },
  Event: function Event(type) { this.type = type; },
  CustomEvent: function CustomEvent(type) { this.type = type; },
  AudioContext: function AudioContext() { throw new Error('no audio in harness'); },
  Image: function Image() {},
  URL, URLSearchParams, Blob,
  document: {
    getElementById: el,
    createElement: (tag) => el('<' + tag + '>'),
    addEventListener() {}, removeEventListener() {},
    querySelector() { return null; }, querySelectorAll() { return []; },
    body: el('body'), documentElement: el('html'),
    activeElement: null
  }
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.self = sandbox;

let loadError = null;
try {
  vm.runInNewContext(src, sandbox, { filename: 'app.js', timeout: 5000 });
} catch (e) {
  loadError = e;
}
const hook = sandbox.__studioTest;
if (!hook) {
  console.error('app.js did not expose __studioTest' + (loadError ? ': ' + loadError.stack : ''));
  process.exit(2);
}
const state = hook.state;

function fail(msg) {
  console.error('FAIL: ' + msg);
  process.exit(1);
}
function ok(msg) { console.log('ok - ' + msg); }

const which = process.argv[2] || '';
if (which === 'step-playhead') {
  state.playT = 0; state._lastTick = 0; state.loopOn = false;
  hook.stepPlayhead(0);
  hook.stepPlayhead(8000);
  const t = state.playT;
  if (!(Math.abs(t - 8) < 0.001)) fail('suspended 8s should advance playT by 8s, got ' + t);
  state.playT = 0; state._lastTick = 0;
  for (let ms = 0; ms <= 1000; ms += 33) hook.stepPlayhead(ms);
  if (!(Math.abs(state.playT - 1) < 0.05)) fail('normal 33ms frames should advance ~1s, got ' + state.playT);
  ok('stepPlayhead keeps wall-clock time through long suspensions');
} else if (which === 'pps-capped') {
  state.doc = { id: 'h', duration: 100000, tracks: [], tpb: 480 };
  state.pps = 400; state.ppsWanted = 400;
  state.pitchLo = 21; state.pitchHi = 108; state.rowH = 11;
  state.velH = 112;
  hook.layout();
  const note = el('zoomNote');
  if (!state.ppsCapped) fail('ppsCapped should be true for a 100000s piece at 400 px/s');
  if (!/自动降为/.test(note.textContent)) fail('capped state is not surfaced in the UI, zoomNote=' + JSON.stringify(note.textContent));
  if (!(state.pps < 400)) fail('pps should be lowered, got ' + state.pps);
  state.doc = { id: 'h', duration: 10, tracks: [], tpb: 480 };
  state.pps = 36;
  hook.layout();
  if (state.ppsCapped) fail('ppsCapped should clear for a short piece');
  if (note.textContent !== '') fail('zoomNote should clear, got ' + JSON.stringify(note.textContent));
  ok('ppsCapped is read by the product UI');
} else if (which === 'wheel-zoom') {
  // 捕获 app.js 真实的 roll wheel handler 触发 ctrl+wheel：缩放不能被随后的
  // layout() 回弹（R4）。pps-capped 系列只设 pps 不设 ppsWanted 时测的其实是
  // wanted=36，这里两个都设，才是用户真正缩放后的状态。
  const wheel = (el('roll').__h || {}).wheel;
  if (typeof wheel !== 'function') fail('roll wheel handler was not captured');
  state.doc = { id: 'h', duration: 100, tracks: [], tpb: 480 };
  state.ppsWanted = 36; state.pps = 36;
  state.pitchLo = 21; state.pitchHi = 108; state.rowH = 11; state.velH = 112;
  hook.layout();
  wheel({ ctrlKey: true, deltaY: -1, preventDefault() {} });
  const afterWheel = state.pps;
  hook.layout();
  if (!(Math.abs(afterWheel - 39) < 0.001)) fail('ctrl+wheel should zoom 36 -> 39, got ' + afterWheel);
  if (!(Math.abs(state.pps - 39) < 0.001)) fail('ctrl+wheel zoom was reverted by layout, pps=' + state.pps);
  ok('wheel-zoom: ctrl+wheel survives the next layout');
} else if (which === 'pps-capped-twice') {
  // 同曲第二次 layout（resize / 纵向缩放都会触发）不得把已压缩状态清掉：
  // 旧实现拿 cap 后的 pps 再算 needW，第二次必然 needW <= maxW ⇒ 标志被清。
  state.doc = { id: 'h', duration: 100000, tracks: [], tpb: 480 };
  state.ppsWanted = 400; state.pps = 400;
  state.pitchLo = 21; state.pitchHi = 108; state.rowH = 11;
  state.velH = 112;
  hook.layout();
  const note = el('zoomNote');
  const first = note.textContent;
  if (!state.ppsCapped) fail('first layout should cap a 100000s piece at 400 px/s');
  hook.layout();
  if (!state.ppsCapped) fail('second layout on the same piece must stay capped');
  if (note.textContent !== first) fail('note changed on second layout: ' + JSON.stringify(first) + ' -> ' + JSON.stringify(note.textContent));
  el('rollScroll').clientWidth = 1600;
  hook.layout();
  if (!state.ppsCapped || note.textContent !== first) fail('resize must keep the cap note, got ' + JSON.stringify(note.textContent));
  ok('pps-capped-twice: survives repeated layouts and resize');
} else {
  fail('unknown case: ' + which);
}
