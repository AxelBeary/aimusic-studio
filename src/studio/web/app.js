/* MIDI 工作台 —— 卷帘 + 时间线 + 力度 + 轨道 + 编辑。零依赖，纯 canvas。 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = {
    pieces: [], doc: null, sel: null, trackOff: {},
    zoomX: 36, zoomY: 11, pps: 36, ppsWanted: 36, rowH: 11,
    pitchLo: 21, pitchHi: 108,
    dragging: null, playT: 0, rafId: null,
    // 编辑
    undo: [], redo: [], dirty: false, velH: 112,
    origNotes: {}, origMeta: {}, sampleBindings: {}, trackSamples: {},
    clipboard: null, newSeq: 0,
    hover: null, noteDrag: null,
    selected: {},                 // noteId -> true（点选）
    // 网格 / 循环 / 轨道
    snap: '1/16', loop: null, loopOn: false,
    hidden: {}, muted: {}, solo: null,
    filterProgram: null, filterText: '',
    tool: 'select',
    // CC / 弯音车道
    lane: 'velocity', ccEdit: {}, ccDirty: {}, ccDrag: null,
    // 录音 / MIDI 输入 / 节拍器
    rec: null, metroIdx: 0, metroOn: false,
    regions: [], sections: [], regionSeq: 0, regionDrag: null,
    view: 'roll', notation: null,
    midi: { access: null, inputs: [], active: null },
    bpmAtBeat: 0,
    offset: 0, audioIsPreview: false,
    tmTicks: [0], tmSecs: [0], bpmAt: [120],
    // 标记（annotations）：一条标记 = 一句评论 + 选区（音符 / tick 区间 / 轨）
    annotations: [], markerFilter: 'pending', markerDraft: null, markerSeq: 0,
    _wantScrollPlayhead: true,
    // 异步请求序号：只接受最新一次请求的响应（切曲 / 波形 / 试听）
    pieceSeq: 0, peaksSeq: 0, settingsSeq: 0, previewSeq: 0,
    // 轮询与设置串行化：同一时刻只允许一个请求在飞
    chatPolling: false, revPolling: false, _settingsChain: null,
    // 播放头按真实经过时间推进；CC 连发合并成一步撤销
    _lastTick: null, _ccUndoAt: 0, metroClicks: 0,
    // 保存竞态：保存期间又有改动时不自动重载，别吞掉新编辑
    saveInFlight: false, editedDuringSave: false,
    // 长曲子会压低 pps 以避开浏览器画布上限
    ppsCapped: false
  };
  var roll = $('roll'), rctx = roll.getContext('2d');
  var velC = $('velCanvas'), vctx = velC.getContext('2d');
  var tl = $('timeline'), tctx = tl.getContext('2d');
  var keysC = $('keysCanvas'), kctx = keysC.getContext('2d');
  var audio = $('audio');

  // ───────────── 工具 ─────────────
  function hint(msg, isErr) {
    var h = $('hint');
    h.textContent = msg || '';
    h.className = 'hint' + (isErr ? ' err' : '');
  }
  function fmtTime(s) {
    if (!isFinite(s)) s = 0;
    var m = Math.floor(s / 60), r = s - m * 60;
    return m + ':' + (r < 10 ? '0' : '') + r.toFixed(1);
  }
  function noteName(p) {
    var N = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
    return N[((p % 12) + 12) % 12] + (Math.floor(p / 12) - 1);
  }
  function dpr() { return window.devicePixelRatio || 1; }
  function clamp(v, lo, hi) { return Math.max(lo, Math.min(hi, v)); }

  // ───────────── 时间基准：tempo map（客户端也能 tick <-> 秒） ─────────────
  function buildTempoIndex() {
    var d = state.doc;
    var tpb = (d && d.tpb) || 480;
    var tm = (d && d.tempo_map && d.tempo_map.length) ? d.tempo_map : [[0, 120]];
    if (tm[0][0] > 0) tm = [[0, 120]].concat(tm);
    var ticks = [], bpm = [], secs = [0];
    for (var i = 0; i < tm.length; i++) { ticks.push(tm[i][0]); bpm.push(tm[i][1]); }
    for (var j = 1; j < tm.length; j++) {
      var dt = ticks[j] - ticks[j - 1];
      secs.push(secs[j - 1] + dt * 60 / Math.max(1e-6, bpm[j - 1] * tpb));
    }
    state.tmTicks = ticks; state.tmSecs = secs; state.bpmAt = bpm; state.tpb = tpb;
  }
  function idxAt(arr, v) {
    var lo = 0, hi = arr.length - 1;
    if (v <= arr[0]) return 0;
    while (lo < hi) {
      var mid = (lo + hi + 1) >> 1;
      if (arr[mid] <= v) lo = mid; else hi = mid - 1;
    }
    return lo;
  }
  function tickToSec(tick) {
    var i = idxAt(state.tmTicks, tick);
    var d = tick - state.tmTicks[i];
    return state.tmSecs[i] + d * 60 / Math.max(1e-6, state.bpmAt[i] * state.tpb);
  }
  function secToTick(sec) {
    var i = idxAt(state.tmSecs, sec);
    var d = sec - state.tmSecs[i];
    return state.tmTicks[i] + d * state.bpmAt[i] * state.tpb / 60;
  }
  function timeSigAt(sec) {
    var ts = (state.doc && state.doc.time_signatures) || [];
    var best = [0, 4, 4];
    for (var i = 0; i < ts.length; i++) if (ts[i][0] <= sec + 1e-6) best = ts[i];
    return best;
  }
  function secPerBeatAt(sec) { return 60 / state.bpmAt[idxAt(state.tmSecs, sec)]; }
  function barTicksAt(tick) {
    var ts = timeSigAt(tickToSec(tick));
    var num = ts[1], den = ts[2];
    return Math.max(1, Math.round(state.tpb * num * 4 / den));
  }

  // 网格：tick 优先（变速曲也准）
  function gridTicks() {
    var s = state.snap, tpb = state.tpb || 480;
    if (!s || s === 'off') return 0;
    if (s === 'bar') return 0;                    // bar 用 bars 数组单独吸附
    var m = /^1\/(\d+)$/.exec(s);
    if (!m) return 0;
    return Math.max(1, Math.round(tpb * 4 / parseInt(m[1], 10)));
  }
  function snapTick(tick) {
    if (state.snap === 'bar') {
      var bars = (state.doc && state.doc.bars) || [];
      if (!bars.length) return tick;
      var best = bars[0], bd = 1e18;
      for (var i = 0; i < bars.length; i++) {
        var b0 = secToTick(bars[i][1]), b1 = secToTick(bars[i][1] + bars[i][2]);
        [b0, b1].forEach(function (b) {
          var d = Math.abs(b - tick);
          if (d < bd) { bd = d; best = b; }
        });
      }
      return best;
    }
    var g = gridTicks();
    if (!g) return tick;
    return Math.round(tick / g) * g;
  }
  function snapT(sec) { return tickToSec(snapTick(secToTick(sec))); }
  function snapTNoAlt(sec, ev) {
    return (ev && (ev.altKey)) ? sec : snapT(sec);
  }

  // ───────────── 曲库 ─────────────
  function loadPieces(keep) {
    return fetch('/api/pieces').then(function (r) { return r.json(); }).then(function (list) {
      state.pieces = list;
      var sel = $('pieceSelect');
      sel.innerHTML = '';
      var groups = {};
      list.forEach(function (p) { (groups[p.group] = groups[p.group] || []).push(p); });
      Object.keys(groups).forEach(function (g) {
        var og = document.createElement('optgroup');
        og.label = g + '（' + groups[g].length + '）';
        groups[g].forEach(function (p) {
          var o = document.createElement('option');
          o.value = p.id;
          o.textContent = p.title + (p.has_audio ? '' : '（无音频）');
          og.appendChild(o);
        });
        sel.appendChild(og);
      });
      if (keep && state.pieces.some(function (p) { return p.id === keep; })) {
        sel.value = keep;
        return keep;
      }
      if (list.length) {
        var withAudio = list.filter(function (p) { return p.has_audio; });
        return (withAudio[0] || list[0]).id;
      }
      return null;
    });
  }

  function confirmDiscard(what) {
    if (!state.dirty) return true;
    return window.confirm('当前曲目有未保存的改动，确定放弃并' +
                          (what || '继续') + '吗？');
  }

  function selectPiece(id, opts) {
    if (!id) return Promise.resolve();
    if (state.rec) stopRecord();
    if (!(opts && opts.force) && !confirmDiscard('切换曲目')) {
      $('pieceSelect').value = state.doc ? state.doc.id : '';
      return Promise.resolve();
    }
    // 切曲先停掉旧曲的播放 / 实时试听，否则旧音符会继续调度
    stopAt(0);
    var seq = ++state.pieceSeq;
    hint('载入 ' + id + ' …');
    $('pieceSelect').value = id;
    return fetch('/api/piece/' + encodeURIComponent(id)).then(function (r) { return r.json(); })
      .then(function (doc) {
        if (seq !== state.pieceSeq) return;          // 旧响应：已有更新的切曲请求
        if (doc.error) { hint('载入失败：' + doc.error, true); return; }
        state.doc = doc;
        state.sampleBindings = doc.sample_bindings || {};
        state.trackSamples = doc.track_samples || {};
        _sampleCache = {};
        _trackBufs = {};
        preloadTrackSamples();
        state.sel = null;
        state.undo = []; state.redo = [];
        state.dirty = false; state.selected = {};
        state.newSeq = 0;
        state.origNotes = {}; state.origMeta = {};
        doc.tracks.forEach(function (t) {
          state.origMeta[t.id || ('t' + t.index)] = {
            name: t.name, program: t.program, volume: t.volume, pan: t.pan
          };
          t.notes.forEach(function (n) { state.origNotes[n[4]] = n.slice(); });
        });
        state._conflictNoticed = false;
        state.detectedKey = null;
        state.ccEdit = {}; state.ccDirty = {};
        state.rec = null;
        var st = doc.settings || {};
        state.regions = (st.regions || []).slice();
        state.sections = (st.sections || []).slice();
        state.regionSeq = state.regions.length + 1;
        state.trackOff = {};
        state.hidden = st.hidden || {};
        state.muted = st.muted || {};
        state.solo = st.solo || null;
        // filterProgram 是工程设置的一部分：切回来要恢复
        state.filterProgram = (st.filterProgram === undefined || st.filterProgram === null ||
                              st.filterProgram === '') ? null : st.filterProgram;
        state.filterText = '';
        $('filterText').value = '';
        buildTempoIndex();
        rebuildBeats();
        state.offset = +(doc.offset || 0);
        state.audioIsPreview = false;
        state.peaks = null; state.peaksErr = null;
        state.peaksSeq++;                  // 作废旧曲还在解码的波形
        state.previewSeq++;                // 作废旧曲还在合成的试听
        state.metroIdx = 0; state._lastTick = null;
        if (doc.has_audio) {
          audio.src = doc.wav;
          audio.load();
          loadPeaks(doc.id);
        }
        else { audio.removeAttribute('src'); audio.load(); }
        fitPitch();
        buildTracks();
        $('filterInst').value = state.filterProgram === null ? '' : String(state.filterProgram);
        // 保存的筛选条件可能在这首曲子里没有：那就不要拿它把整首轨都藏起来
        if (state.filterProgram !== null && $('filterInst').value !== String(state.filterProgram)) {
          state.filterProgram = null;
          $('filterInst').value = '';
        }
        fitAll();
        scrollToNotes();
        drawAll(); updateStats(); updateSel(); updateDirtyBadge();
        hint(doc.title + ' · ' + fmtTime(doc.duration) + ' · ' +
             doc.tracks.length + ' 轨 · ' + doc.note_count + ' 音符');
        // 切曲 / 保存后重载 / 手动重载都走这里：标记列表跟着刷新
        state.markerDraft = null;
        toggleMarkerComposer(false);
        state.annotations = [];
        renderAnnotations();
        refreshAnnotations();
      }).catch(function (e) {
        if (seq === state.pieceSeq) hint('载入失败：' + e.message, true);
      });
  }

  // 波形优先用浏览器解码（mp3/ogg/flac 都行），失败再退回服务端 peaks.py（只支持 wav）
  function loadPeaks(id) {
    var seq = ++state.peaksSeq;
    // 旧曲的解码结果回来时不能画到新曲上
    function stale() { return seq !== state.peaksSeq || !state.doc || state.doc.id !== id; }
    var url = '/audio/' + encodeURIComponent(id);
    fetch(url).then(function (r) {
      if (!r.ok) throw new Error('no audio');
      return r.arrayBuffer();
    }).then(function (buf) {
      if (stale()) return null;
      var ctx = _actx;
      if (!ctx) { ctx = new (window.AudioContext || window.webkitAudioContext)(); _actx = ctx; }
      return new Promise(function (resolve, reject) {
        ctx.decodeAudioData(buf, resolve, reject);
      });
    }).then(function (ab) {
      if (!ab || stale()) return;
      var ch = ab.getChannelData(0);
      var n = 1600, step = Math.max(1, Math.floor(ch.length / n));
      var buckets = [];
      for (var i = 0; i < n; i++) {
        var a = i * step, b = Math.min(ch.length, a + step), mn = 0, mx = 0;
        for (var j = a; j < b; j += 2) {
          var v = ch[j];
          if (v < mn) mn = v;
          if (v > mx) mx = v;
        }
        buckets.push([+mn.toFixed(3), +mx.toFixed(3)]);
      }
      state.peaks = { ok: true, buckets: buckets, duration: ab.duration, source: 'browser' };
      state.peaksErr = null;
      drawTimeline();
    }).catch(function (err) {
      if (stale()) return;
      state.peaksErr = 'browser decode: ' + (err && err.message || err);
      fetch('/api/peaks?id=' + encodeURIComponent(id)).then(function (r) { return r.json(); })
        .then(function (res) {
          if (stale()) return;
          if (!res || !res.ok || !res.buckets) {
            state.peaksErr += ' / server: ' + (res && res.detail || 'no buckets');
            return;
          }
          state.peaks = res;
          drawTimeline();
        }).catch(function (e2) { if (!stale()) state.peaksErr += ' / ' + e2.message; });
    });
  }

  function drawWaveform(ctx, W, H) {
    var pk = state.peaks;
    if (!pk || !pk.buckets || !pk.buckets.length) return;
    var n = pk.buckets.length;
    var dur = Math.max(0.001, state.doc.duration || pk.duration || 1);
    var mid = H / 2, amp = (H - 30) / 2;
    ctx.fillStyle = 'rgba(110,170,230,0.16)';
    for (var i = 0; i < n; i++) {
      var t0 = i / n * dur;
      var x = t0 * state.pps;
      if (x > W) break;
      var mn = pk.buckets[i][0], mx = pk.buckets[i][1];
      var h1 = Math.max(1, mx * amp), h2 = Math.max(1, -mn * amp);
      ctx.fillRect(x, mid - h1, Math.max(1, W / n), h1 + h2);
    }
  }

  function fitPitch() {
    var d = state.doc, lo = 127, hi = 0;
    (d.tracks || []).forEach(function (t) {
      t.notes.forEach(function (n) {
        if (n[2] < lo) lo = n[2];
        if (n[2] > hi) hi = n[2];
      });
    });
    if (lo > hi) { lo = 48; hi = 72; }
    state.pitchLo = Math.max(0, lo - 2);
    state.pitchHi = Math.min(127, hi + 2);
  }

  // ───────────── 布局 ─────────────
  var TL_H = 136, KEY_W = 68;
  // 浏览器单边画布上限约 32767 像素；超了画布会失效（后半段直接画不出来）
  var MAX_CANVAS_PX = 32767;
  function layout() {
    var d = state.doc;
    if (!d) return;
    var sc = $('rollScroll');
    var availW = sc.clientWidth, availH = sc.clientHeight;
    var dprv = dpr();
    var maxW = Math.floor(MAX_CANVAS_PX / Math.max(1, dprv));
    var maxH = Math.floor(MAX_CANVAS_PX / Math.max(1, dprv));
    // ppsWanted 是用户的缩放意图，state.pps 是实际生效值：每次 layout 都从
    // 「想要的」重算上限。若拿已经 cap 过的 pps 再算一次，第二次 layout
    //（resize/纵向缩放都会触发）会得出 needW <= maxW，把 ppsCapped 清掉，
    // 界面上「已自动降为…」的提示就消失了。
    // 三个写入点：state 初始化、zoomX 滑杆 oninput、fitAll()。
    var wantPps = (typeof state.ppsWanted === 'number' && state.ppsWanted > 0)
      ? state.ppsWanted : state.pps;
    var needW = d.duration * wantPps;
    var capped = false;
    // 太长的曲子：宁可降低 pps 也不让画布超过上限
    if (needW > maxW && d.duration > 0) {
      var fitPps = maxW / d.duration;
      state.pps = fitPps >= 4 ? Math.max(4, Math.min(wantPps, fitPps)) : fitPps;
      capped = state.pps < wantPps - 1e-9;
      if ($('zoomX')) $('zoomX').value = Math.min(400, Math.max(4, Math.round(state.pps)));
    } else {
      state.pps = wantPps;
    }
    state.ppsCapped = capped;
    needW = d.duration * state.pps;
    // ppsCapped 的产品消费者：滑块最小 4 px/s，长曲被压到 4 以下时滑块读数
    // 会失真，这里把真实的自动缩放值显式告诉人（否则该状态只有 e2e 在读）。
    if ($('zoomNote')) {
      $('zoomNote').textContent = state.ppsCapped
        ? '长曲：横向已自动降为 ' + state.pps.toFixed(2) + ' px/s（画布上限）'
        : '';
    }
    var rows = state.pitchHi - state.pitchLo + 1;
    var needH = rows * state.rowH;
    var w = Math.min(maxW, Math.max(needW, availW));
    var h = Math.min(maxH, Math.max(needH, availH));

    roll.width = Math.round(w * dprv);
    roll.height = Math.round(h * dprv);
    roll.style.width = w + 'px';
    roll.style.height = h + 'px';
    rctx.setTransform(dprv, 0, 0, dprv, 0, 0);

    keysC.width = Math.round(KEY_W * dprv);
    keysC.style.width = KEY_W + 'px';

    velC.width = Math.round(w * dprv);
    velC.height = Math.round(state.velH * dprv);
    velC.style.width = w + 'px';
    velC.style.height = state.velH + 'px';
    vctx.setTransform(dprv, 0, 0, dprv, 0, 0);

    tl.width = Math.round(w * dprv);
    tl.height = Math.round(TL_H * dprv);
    tl.style.width = w + 'px';
    tl.style.height = TL_H + 'px';
    tctx.setTransform(dprv, 0, 0, dprv, 0, 0);

    state.viewW = w; state.viewH = h;
    requestAnimationFrame(drawKeys);
  }

  function drawKeys() {
    var d = state.doc;
    if (!d) return;
    if (state.view === 'score') {
      var vh = $('rollScroll').clientHeight || 300;
      var dp = dpr();
      keysC.height = Math.round(vh * dp);
      keysC.style.height = vh + 'px';
      kctx.setTransform(dp, 0, 0, dp, 0, 0);
      kctx.fillStyle = '#0b0f16';
      kctx.fillRect(0, 0, KEY_W, vh);
      kctx.strokeStyle = '#242c3a';
      kctx.beginPath(); kctx.moveTo(KEY_W - .5, 0); kctx.lineTo(KEY_W - .5, vh); kctx.stroke();
      kctx.fillStyle = '#4a5a72';
      kctx.font = '11px ui-monospace, monospace';
      var st = (state.notation && state.notation.staves) || [];
      if (st.length >= 2) {
        kctx.fillText('G 高音', 6, Math.round(vh * 0.30));
        kctx.fillText('F 低音', 6, Math.round(vh * 0.72));
      }
      return;
    }
    var sc = $('rollScroll');
    var H = state.viewH, rowH = state.rowH, lo = state.pitchLo;
    var top = sc.scrollTop || 0;
    var viewH = sc.clientHeight || 300;
    if (!viewH || viewH < 10) return;
    var dprv = dpr();
    keysC.height = Math.round(viewH * dprv);
    keysC.style.height = viewH + 'px';
    kctx.setTransform(dprv, 0, 0, dprv, 0, 0);
    kctx.clearRect(0, 0, KEY_W, viewH);
    kctx.fillStyle = '#0b0f16';
    kctx.fillRect(0, 0, KEY_W, viewH);
    kctx.font = '9px ui-monospace, monospace';
    kctx.textBaseline = 'middle';
    for (var p = lo; p <= state.pitchHi; p++) {
      var yAbs = H - (p - lo + 1) * rowH;
      var y = yAbs - top;
      if (y + rowH < 0 || y > viewH) continue;
      var pc = ((p % 12) + 12) % 12;
      var black = (pc === 1 || pc === 3 || pc === 6 || pc === 8 || pc === 10);
      kctx.fillStyle = black ? '#0e131c' : '#dfe8f5';
      kctx.fillRect(0, y, black ? 42 : KEY_W, Math.max(1, rowH - 0.5));
      kctx.strokeStyle = black ? 'rgba(0,0,0,0.5)' : 'rgba(0,0,0,0.22)';
      kctx.beginPath();
      kctx.moveTo(0, y + rowH + .5); kctx.lineTo(black ? 42 : KEY_W, y + rowH + .5);
      kctx.stroke();
      if (rowH >= 10) {
        kctx.fillStyle = black ? '#4a5568' : '#1a2330';
        kctx.fillText(noteName(p), 1, y + rowH / 2);
      }
    }
    var used = {};
    visibleTracks().forEach(function (t) {
      t.notes.forEach(function (n) { used[n[2]] = (used[n[2]] || 0) + 1; });
    });
    Object.keys(used).forEach(function (ps) {
      var p = +ps;
      var y = (H - (p - lo + 1) * rowH) - top;
      if (y + rowH < 0 || y > viewH) return;
      kctx.fillStyle = 'rgba(79,182,165,' + Math.min(0.55, 0.12 + used[p] * 0.01) + ')';
      kctx.fillRect(KEY_W - 8, y, 8, Math.max(1, rowH - 0.5));
    });
    kctx.strokeStyle = '#242c3a';
    kctx.beginPath(); kctx.moveTo(KEY_W - .5, 0); kctx.lineTo(KEY_W - .5, viewH); kctx.stroke();
  }

  function scrollToNotes() {
    var sc = $('rollScroll');
    var rows = state.pitchHi - state.pitchLo + 1;
    var usedH = rows * state.rowH;
    sc.scrollTop = Math.max(0, state.viewH - usedH);
    sc.scrollLeft = 0;
    drawKeys();
  }

  function fitAll() {
    var d = state.doc;
    if (!d) return;
    var sc = $('rollScroll');
    state.ppsWanted = Math.max(4, (sc.clientWidth - 4) / Math.max(1, d.duration));
    state.pps = state.ppsWanted;
    $('zoomX').value = Math.min(400, Math.max(4, Math.round(state.pps)));
    var rows = state.pitchHi - state.pitchLo + 1;
    state.rowH = Math.max(4, Math.min(26, Math.floor((sc.clientHeight - 4) / rows)));
    $('zoomY').value = Math.min(26, Math.max(4, Math.round(state.rowH)));
    layout(); drawAll();
  }

  // ───────────── 可见性 / 可听性 ─────────────
  function trackKey(t) { return t.id || ('t' + t.index); }
  function matchesFilter(t) {
    if (state.filterProgram !== null && state.filterProgram !== '') {
      var want = String(state.filterProgram);
      if (String(t.program) !== want && (t.category || '') !== want) return false;
    }
    if (state.filterText) {
      var q = state.filterText.toLowerCase();
      var hay = (t.name + ' ' + (t.instrument || '') + ' ' + (t.category || '')).toLowerCase();
      if (hay.indexOf(q) < 0) return false;
    }
    return true;
  }
  function isVisible(t) { return !state.hidden[trackKey(t)] && matchesFilter(t); }
  function isAudible(t) {
    if (state.muted[trackKey(t)]) return false;
    if (state.solo !== null) return trackKey(t) === state.solo;
    return true;
  }
  function visibleTracks() { return (state.doc.tracks || []).filter(isVisible); }
  function allTracks() { return state.doc ? (state.doc.tracks || []) : []; }
  function findTrackByKey(k) {
    for (var i = 0; i < allTracks().length; i++) if (trackKey(allTracks()[i]) === k) return allTracks()[i];
    return null;
  }

  // ───────────── 绘制 ─────────────
  function pitchY(p) { return state.viewH - (p - state.pitchLo + 1) * state.rowH; }

  function drawRoll() {
    var d = state.doc;
    if (!d) return;
    var W = state.viewW, H = state.viewH, rowH = state.rowH, pps = state.pps;
    var lo = state.pitchLo;
    rctx.clearRect(0, 0, W, H);
    rctx.fillStyle = '#0a0f18';
    rctx.fillRect(0, 0, W, H);

    // 行底色（黑键行更暗）
    for (var p = lo; p <= state.pitchHi; p++) {
      var pc = ((p % 12) + 12) % 12;
      var black = (pc === 1 || pc === 3 || pc === 6 || pc === 8 || pc === 10);
      if (black) {
        rctx.fillStyle = '#0c1219';
        rctx.fillRect(0, pitchY(p), W, rowH);
      }
      if (pc === 0) {
        rctx.strokeStyle = '#1b2430';
        rctx.beginPath(); rctx.moveTo(0, pitchY(p) + rowH + .5);
        rctx.lineTo(W, pitchY(p) + rowH + .5); rctx.stroke();
      }
    }

    // 网格与小节线（跟着拍号走）
    drawGridLines(rctx, W);

    // 循环区
    if (state.loopOn && state.loop) {
      rctx.fillStyle = 'rgba(79,182,165,0.08)';
      rctx.fillRect(state.loop.a * pps, 0, (state.loop.b - state.loop.a) * pps, H);
      rctx.strokeStyle = 'rgba(79,182,165,0.6)';
      rctx.beginPath();
      rctx.moveTo(state.loop.a * pps, 0); rctx.lineTo(state.loop.a * pps, H);
      rctx.moveTo(state.loop.b * pps, 0); rctx.lineTo(state.loop.b * pps, H);
      rctx.stroke();
    }

    // 音符
    var tracks = visibleTracks();
    for (var ti = 0; ti < tracks.length; ti++) {
      var t = tracks[ti];
      var dim = state.solo !== null && trackKey(t) !== state.solo;
      rctx.globalAlpha = dim ? 0.35 : 1;
      for (var i = 0; i < t.notes.length; i++) {
        var n = t.notes[i];
        if (n[2] < lo || n[2] > state.pitchHi) continue;
        var x = n[0] * pps, w = Math.max(2, n[1] * pps);
        var y = pitchY(n[2]), h = Math.max(3, rowH - 1);
        var isSel = !!state.selected[n[4]];
        var isHover = state.hover && state.hover.noteId === n[4];
        var bound = !!state.sampleBindings[n[4]];
        if (w < 3.5) {
          rctx.fillStyle = t.color;
          rctx.fillRect(x, y + 1, Math.max(2, w), h - 1);
        } else {
          rctx.fillStyle = t.color;
          rctx.fillRect(x, y + 1, w, h - 1);
          rctx.fillStyle = 'rgba(0,0,0,0.18)';
          rctx.fillRect(x, y + h - 3, w, 2);
        }
        if (bound) {
          rctx.fillStyle = '#4fb6a5';
          rctx.beginPath();
          rctx.arc(Math.min(x + 4, x + w - 1), y + 4, 2.2, 0, Math.PI * 2);
          rctx.fill();
        }
        if (isSel) {
          rctx.strokeStyle = '#f2b544';
          rctx.lineWidth = 1.5;
          rctx.strokeRect(x - 0.5, y + 1.5, w + 1, h - 2);
          rctx.lineWidth = 1;
        } else if (isHover) {
          rctx.strokeStyle = 'rgba(255,255,255,0.75)';
          rctx.strokeRect(x - 0.5, y + 1.5, w + 1, h - 2);
        }
      }
      rctx.globalAlpha = 1;
    }

    // 框选（拖拽中和松手后都要画，否则用户看不到选区范围）
    if (state.sel) drawSelBox(rctx, state.sel, pps);

    // 播放头
    rctx.strokeStyle = '#ff5a78';
    rctx.lineWidth = 1.5;
    rctx.beginPath(); rctx.moveTo(state.playT * pps, 0);
    rctx.lineTo(state.playT * pps, H); rctx.stroke();
    rctx.lineWidth = 1;

    // 画音符预览
    if (state.drawGhost) {
      var g = state.drawGhost;
      rctx.fillStyle = 'rgba(242,181,68,0.45)';
      rctx.fillRect(g.start * pps, pitchY(g.pitch), Math.max(2, g.dur * pps),
                    Math.max(3, rowH - 1));
    }
  }

  function drawGridLines(ctx, W) {
    var pps = state.pps;
    var g = gridTicks();
    var bars = (state.doc && state.doc.bars) || [];
    // 小节线 + 小节号
    ctx.font = '9px ui-monospace, monospace';
    ctx.textBaseline = 'top';
    for (var i = 0; i < bars.length; i++) {
      var bx = bars[i][1] * pps;
      if (bx > W) break;
      ctx.strokeStyle = '#2b3648';
      ctx.beginPath(); ctx.moveTo(bx + .5, 0); ctx.lineTo(bx + .5, state.viewH); ctx.stroke();
      if (bars[i][2] * pps > 34) {
        ctx.fillStyle = '#40506a';
        ctx.fillText(String(bars[i][0] + 1), bx + 3, 2);
      }
    }
    if (g && pps * (tickToSec(g) - tickToSec(0)) > 5) {
      // 次级网格：从可见范围起点开始按 tick 步进
      var t0 = secToTick(0), t1 = secToTick(W / pps + 1);
      var startTick = Math.floor(t0 / g) * g;
      ctx.strokeStyle = '#161d29';
      for (var tk = startTick; tk <= t1; tk += g) {
        var x = tickToSec(tk) * pps;
        if (x > W) break;
        ctx.beginPath(); ctx.moveTo(x + .5, 0); ctx.lineTo(x + .5, state.viewH); ctx.stroke();
      }
    }
  }

  function drawSelBox(ctx, S, pps) {
    var x0 = S.t0 * pps, x1 = S.t1 * pps;
    var yTop = pitchY(S.p1) - state.rowH + 1;
    var yBot = pitchY(S.p0) + state.rowH - 1;
    ctx.fillStyle = 'rgba(242,181,68,0.10)';
    ctx.fillRect(x0, yTop, x1 - x0, yBot - yTop);
    ctx.strokeStyle = 'rgba(242,181,68,0.9)';
    ctx.setLineDash([4, 3]);
    ctx.strokeRect(x0 + .5, yTop + .5, x1 - x0, yBot - yTop);
    ctx.setLineDash([]);
  }

  function drawTimeline() {
    var d = state.doc;
    if (!d) return;
    var W = state.viewW, H = TL_H, pps = state.pps;
    tctx.clearRect(0, 0, W, H);
    tctx.fillStyle = '#0b0f16';
    tctx.fillRect(0, 0, W, H);
    drawWaveform(tctx, W, H);

    // 标尺区
    var rulerH = 22;
    tctx.fillStyle = '#101722';
    tctx.fillRect(0, 0, W, rulerH);
    var bars = d.bars || [];
    tctx.font = '9px ui-monospace, monospace';
    tctx.textBaseline = 'middle';
    for (var i = 0; i < bars.length; i++) {
      var bx = bars[i][1] * pps;
      if (bx > W) break;
      var bw = bars[i][2] * pps;
      var showNum = bw > 26 || i % Math.ceil(26 / Math.max(1, bw)) === 0;
      tctx.strokeStyle = '#2b3648';
      tctx.beginPath(); tctx.moveTo(bx + .5, 0); tctx.lineTo(bx + .5, H); tctx.stroke();
      if (showNum) {
        tctx.fillStyle = '#5a6b85';
        tctx.fillText(String(bars[i][0] + 1), bx + 3, 11);
      }
    }

    // 段落（section）：通栏淡色带 + 标尺上的标签
    (state.sections || []).forEach(function (s) {
      var x0 = tickToSec(s.start_tick) * pps;
      var x1 = tickToSec(s.end_tick) * pps;
      if (x1 < 0 || x0 > W) return;
      tctx.fillStyle = 'rgba(120,160,255,0.07)';
      tctx.fillRect(x0, 0, Math.max(1, x1 - x0), H);
      tctx.strokeStyle = 'rgba(120,160,255,0.45)';
      tctx.beginPath(); tctx.moveTo(x0 + .5, 0); tctx.lineTo(x0 + .5, H); tctx.stroke();
      if (x1 - x0 > 24) {
        tctx.fillStyle = 'rgba(160,190,255,0.85)';
        tctx.fillText(s.name + (s.role ? ' · ' + s.role : ''), x0 + 3, rulerH - 5);
      }
    });

    // 标记（annotation）：待处理的在标尺上画小旗，让人一眼看见 AI 提了哪些点
    (state.annotations || []).forEach(function (an) {
      if (an.status !== 'pending' || an.start_tick == null) return;
      var ax = tickToSec(an.start_tick) * pps;
      if (ax < -4 || ax > W + 4) return;
      if (an.end_tick != null) {
        var bx = tickToSec(an.end_tick) * pps;
        tctx.fillStyle = 'rgba(242,181,68,0.25)';
        tctx.fillRect(ax, 0, Math.max(1, bx - ax), 2);
      }
      tctx.fillStyle = '#f2b544';
      tctx.beginPath();
      tctx.moveTo(ax, 0); tctx.lineTo(ax + 7, 4); tctx.lineTo(ax, 8);
      tctx.closePath(); tctx.fill();
    });

    // 轨道泳道
    var tracks = visibleTracks();
    var laneH = Math.max(8, Math.min(26, (H - rulerH - 8) / Math.max(1, tracks.length)));
    var y = rulerH + 4;
    state._lanes = {};
    tracks.forEach(function (t) {
      state._lanes[trackKey(t)] = { y: y, h: laneH };
      var dim = state.solo !== null && trackKey(t) !== state.solo;
      tctx.globalAlpha = dim ? 0.35 : (state.muted[trackKey(t)] ? 0.4 : 1);
      tctx.fillStyle = 'rgba(255,255,255,0.02)';
      tctx.fillRect(0, y, W, laneH - 1);
      tctx.fillStyle = t.color;
      tctx.globalAlpha *= 0.85;
      for (var j = 0; j < t.notes.length; j++) {
        var n = t.notes[j];
        var x = n[0] * pps;
        var w = Math.max(1, n[1] * pps);
        tctx.fillRect(x, y, w, Math.max(1, laneH - 3));
      }
      tctx.globalAlpha = 1;
      tctx.fillStyle = '#7d8ca6';
      tctx.font = '9px ui-monospace, monospace';
      if (laneH >= 11) tctx.fillText(t.name.slice(0, 14), 4, y + (laneH - 1) / 2);
      y += laneH;
    });

    // Clip 区域：画在泳道里，可拖动
    (state.regions || []).forEach(function (rg) {
      var t = findTrackIndex(rg.track);
      if (!t || !isVisible(t)) return;
      var lane = state._lanes[trackKey(t)];
      if (!lane) return;
      var x0 = tickToSec(rg.start_tick) * pps;
      var x1 = tickToSec(rg.end_tick) * pps;
      if (x1 < 0 || x0 > W) return;
      var drag = state.regionDrag && state.regionDrag.region.id === rg.id;
      tctx.fillStyle = hexA(t.color, drag ? 0.30 : 0.16);
      tctx.fillRect(x0, lane.y, Math.max(2, x1 - x0), lane.h - 1);
      tctx.strokeStyle = drag ? '#f2b544' : t.color;
      tctx.strokeRect(x0 + .5, lane.y + .5, Math.max(2, x1 - x0), lane.h - 2);
      if (x1 - x0 > 30 && lane.h >= 12) {
        tctx.fillStyle = 'rgba(255,255,255,0.75)';
        tctx.fillText(rg.name || 'clip', x0 + 4, lane.y + lane.h / 2);
      }
    });

    // 循环区
    if (state.loopOn && state.loop) {
      tctx.fillStyle = 'rgba(79,182,165,0.14)';
      tctx.fillRect(state.loop.a * pps, 0, (state.loop.b - state.loop.a) * pps, H);
    }
    // 播放头
    tctx.strokeStyle = '#ff5a78';
    tctx.lineWidth = 1.5;
    tctx.beginPath(); tctx.moveTo(state.playT * pps, 0);
    tctx.lineTo(state.playT * pps, H); tctx.stroke();
    tctx.lineWidth = 1;
  }

  function hexA(hex, a) {
    var h = String(hex || '#888').replace('#', '');
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + a + ')';
  }

  function regionAt(x, y) {
    var lanes = state._lanes || {};
    var best = null;
    (state.regions || []).forEach(function (rg) {
      var t = findTrackIndex(rg.track);
      if (!t) return;
      var lane = lanes[trackKey(t)];
      if (!lane) return;
      if (y < lane.y - 1 || y > lane.y + lane.h) return;
      var x0 = tickToSec(rg.start_tick) * state.pps;
      var x1 = tickToSec(rg.end_tick) * state.pps;
      if (x >= x0 && x <= x1) best = rg;
    });
    return best;
  }

  function saveProjectSettings(silent) {
    if (!state.doc) return Promise.resolve();
    var pieceId = state.doc.id;
    // 调用时就把设置快照下来，并按顺序串行发送：晚到的旧请求不会盖掉新设置
    var settings = {
      muted: state.muted, solo: state.solo, hidden: state.hidden,
      regions: cloneJSON(state.regions), sections: cloneJSON(state.sections),
      filterProgram: state.filterProgram
    };
    var seq = ++state.settingsSeq;
    function send() {
      return fetch('/api/project', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: pieceId, settings: settings })
      }).then(function (r) { return r.json(); }).then(function (res) {
        if (!silent && seq === state.settingsSeq) {
          hint(res.ok ? '工程设置已保存（clip/段落/静音）' : '设置保存失败', !res.ok);
        }
      }).catch(function (e) {
        if (!silent && seq === state.settingsSeq) hint('设置保存失败：' + e.message, true);
      });
    }
    var chain = (state._settingsChain || Promise.resolve()).then(send, send);
    state._settingsChain = chain.catch(function () {});
    return chain;
  }

  function drawVelocity() {
    var d = state.doc;
    if (!d) return;
    var W = state.viewW, H = state.velH, pps = state.pps;
    vctx.clearRect(0, 0, W, H);
    vctx.fillStyle = '#0d121a';
    vctx.fillRect(0, 0, W, H);
    // 网格
    var g = gridTicks();
    if (g && pps * (tickToSec(g) - tickToSec(0)) > 5) {
      var t1 = secToTick(W / pps + 1);
      var startTick = Math.floor(secToTick(0) / g) * g;
      vctx.strokeStyle = '#161d29';
      for (var tk = startTick; tk <= t1; tk += g) {
        var x = tickToSec(tk) * pps;
        if (x > W) break;
        vctx.beginPath(); vctx.moveTo(x + .5, 0); vctx.lineTo(x + .5, H); vctx.stroke();
      }
    }
    visibleTracks().forEach(function (t) {
      for (var i = 0; i < t.notes.length; i++) {
        var n = t.notes[i];
        var x = n[0] * pps;
        var h = (n[3] / 127) * (H - 20);
        var isSel = !!state.selected[n[4]];
        vctx.fillStyle = isSel ? '#f2b544' : t.color;
        vctx.globalAlpha = isSel ? 1 : 0.65;
        vctx.fillRect(x, H - 8 - h, Math.max(1.5, Math.min(5, n[1] * pps)), h + 6);
        vctx.globalAlpha = 1;
      }
    });
    vctx.strokeStyle = 'rgba(255,255,255,0.08)';
    [32, 64, 96].forEach(function (v) {
      var y = H - 8 - (v / 127) * (H - 20);
      vctx.beginPath(); vctx.moveTo(0, y + .5); vctx.lineTo(W, y + .5); vctx.stroke();
      vctx.fillStyle = '#40506a'; vctx.font = '9px ui-monospace, monospace';
      vctx.fillText(String(v), 2, y - 3);
    });
    if (state.velDrag) {
      var vy = H - 8 - (state.velDrag.value / 127) * (H - 20);
      vctx.strokeStyle = '#f2b544';
      vctx.setLineDash([4, 3]);
      vctx.beginPath(); vctx.moveTo(0, vy); vctx.lineTo(W, vy); vctx.stroke();
      vctx.setLineDash([]);
      vctx.fillStyle = '#f2b544';
      vctx.fillText(String(Math.round(state.velDrag.value)), 3, vy - 8);
    }
  }


  // ───────────── 车道：力度 / CC / 弯音 ─────────────
  function laneIsVelocity() { return state.lane === 'velocity'; }
  function laneMax() { return state.lane === 'PB' ? 16383 : 127; }
  function laneLabel() {
    var m = { '1': 'CC1 调制', '2': 'CC2 呼吸', '7': 'CC7 音量', '10': 'CC10 声像',
              '11': 'CC11 表情', '64': 'CC64 延音', '71': 'CC71 共鸣',
              '74': 'CC74 亮度', 'PB': '弯音轮' };
    return m[state.lane] || state.lane;
  }
  function lanePointsOf(track) {
    var edit = state.ccEdit[track.index];
    if (edit && edit[state.lane]) return edit[state.lane];
    var docLane = (track.cc && track.cc[state.lane]) || [];
    return docLane;
  }
  function laneSet(track, pts) {
    if (!state.ccEdit[track.index]) state.ccEdit[track.index] = {};
    state.ccEdit[track.index][state.lane] = pts;
    if (!state.ccDirty[track.index]) state.ccDirty[track.index] = {};
    state.ccDirty[track.index][state.lane] = true;
  }
  function laneY(value, H) {
    return H - 8 - (value / laneMax()) * (H - 20);
  }
  function laneValue(y, H) {
    return clamp(Math.round((H - 8 - y) / (H - 26) * laneMax()), 0, laneMax());
  }

  function drawLaneGrid(ctx, W, H) {
    var g = gridTicks();
    if (g && state.pps * (tickToSec(g) - tickToSec(0)) > 5) {
      var t1 = secToTick(W / state.pps + 1);
      var startTick = Math.floor(secToTick(0) / g) * g;
      ctx.strokeStyle = '#161d29';
      for (var tk = startTick; tk <= t1; tk += g) {
        var x = tickToSec(tk) * state.pps;
        if (x > W) break;
        ctx.beginPath(); ctx.moveTo(x + .5, 0); ctx.lineTo(x + .5, H); ctx.stroke();
      }
    }
    var bars = (state.doc && state.doc.bars) || [];
    ctx.strokeStyle = '#2b3648';
    for (var i = 0; i < bars.length; i++) {
      var bx = bars[i][1] * state.pps;
      if (bx > W) break;
      ctx.beginPath(); ctx.moveTo(bx + .5, 0); ctx.lineTo(bx + .5, H); ctx.stroke();
    }
  }

  function drawCC() {
    var d = state.doc;
    if (!d) return;
    var W = state.viewW, H = state.velH, pps = state.pps;
    vctx.clearRect(0, 0, W, H);
    vctx.fillStyle = '#0d121a';
    vctx.fillRect(0, 0, W, H);
    drawLaneGrid(vctx, W, H);
    // 三档参考线
    var max = laneMax();
    [0.25, 0.5, 0.75].forEach(function (f) {
      var y = laneY(max * f, H);
      vctx.strokeStyle = 'rgba(255,255,255,0.05)';
      vctx.beginPath(); vctx.moveTo(0, y + .5); vctx.lineTo(W, y + .5); vctx.stroke();
    });
    visibleTracks().forEach(function (t) {
      var pts = lanePointsOf(t);
      if (!pts.length) return;
      vctx.strokeStyle = t.color;
      vctx.globalAlpha = 0.75;
      vctx.lineWidth = 1.5;
      vctx.beginPath();
      var first = true;
      for (var i = 0; i < pts.length; i++) {
        var x = tickToSec(pts[i][0]) * pps;
        var y = laneY(pts[i][1], H);
        if (first) { vctx.moveTo(x, y); first = false; } else vctx.lineTo(x, y);
      }
      vctx.stroke();
      vctx.globalAlpha = 1;
      vctx.fillStyle = t.color;
      for (var j = 0; j < pts.length; j++) {
        var px = tickToSec(pts[j][0]) * pps, py = laneY(pts[j][1], H);
        if (px < -6 || px > W + 6) continue;
        vctx.fillRect(px - 2, py - 2, 4, 4);
      }
      vctx.lineWidth = 1;
    });
    vctx.fillStyle = '#5a6b85';
    vctx.font = '9px ui-monospace, monospace';
    vctx.fillText(laneLabel() + '（' + state.lane + '）', 3, H - 4);
  }

  function ccNearest(x, y, tol) {
    var H = state.velH, best = null, bd = tol || 8;
    visibleTracks().forEach(function (t) {
      var pts = lanePointsOf(t);
      for (var i = 0; i < pts.length; i++) {
        var px = tickToSec(pts[i][0]) * state.pps;
        var py = laneY(pts[i][1], H);
        var d = Math.hypot(px - x, py - y);
        if (d < bd) { bd = d; best = { track: t, index: i }; }
      }
    });
    return best;
  }

  function commitLane() {
    drawAll(); markDirty(); updateStats();
    hint(laneLabel() + '：已改 ' + Object.keys(state.ccDirty).length + ' 条轨（Ctrl+Z 可撤销）');
  }

  function drawAll() {
    if (!state.doc) return;
    if (state.view === 'score') drawScore(); else drawRoll();
    drawTimeline();
    if (laneIsVelocity()) drawVelocity(); else drawCC();
  }

  // ───────────── 轨道面板 ─────────────
  function buildTracks() {
    var d = state.doc, box = $('tracks');
    box.innerHTML = '';
    $('trackCount').textContent = '（' + d.tracks.length + '）';
    var cats = {}, progs = {};
    d.tracks.forEach(function (t) {
      cats[t.category || ''] = true;
      progs[t.program] = t.instrument;
    });
    var fi = $('filterInst');
    if (fi.options.length <= 1) {
      Object.keys(cats).sort().forEach(function (c) {
        if (!c) return;
        var og = document.createElement('optgroup');
        og.label = '类别 · ' + c;
        var o = document.createElement('option');
        o.value = c; o.textContent = c;
        og.appendChild(o); fi.appendChild(og);
      });
      var og2 = document.createElement('optgroup');
      og2.label = '音色';
      Object.keys(progs).map(Number).sort(function (a, b) { return a - b; }).forEach(function (p) {
        var o = document.createElement('option');
        o.value = String(p); o.textContent = p + ' · ' + progs[p];
        og2.appendChild(o);
      });
      fi.appendChild(og2);
    }
    d.tracks.forEach(function (t) {
      var k = trackKey(t);
      var row = document.createElement('div');
      row.className = 'trk';
      if (state.hidden[k]) row.classList.add('hidden');
      if (state.muted[k]) row.classList.add('muted');
      if (state.solo === k) row.classList.add('solo');
      if (!matchesFilter(t)) row.classList.add('filtered');
      var sw = document.createElement('span');
      sw.className = 'sw'; sw.style.background = t.color;
      var nm = document.createElement('span');
      nm.className = 'nm'; nm.textContent = t.name || ('轨道 ' + (t.index + 1));
      nm.title = '双击改名';
      var inst = document.createElement('span');
      inst.className = 'inst';
      inst.textContent = t.is_drum ? 'Drums' : (t.instrument || ('prog ' + t.program));
      inst.title = '点击换音色（program ' + t.program + '）';
      var ct = document.createElement('span');
      ct.className = 'ct'; ct.textContent = t.notes.length;
      var bEye = document.createElement('button');
      bEye.className = 'tbtn' + (state.hidden[k] ? '' : ' act'); bEye.textContent = '◉';
      bEye.title = '显示 / 隐藏';
      var bM = document.createElement('button');
      bM.className = 'tbtn' + (state.muted[k] ? ' act' : ''); bM.textContent = 'M';
      bM.title = '静音（影响显示与导出）';
      var bS = document.createElement('button');
      bS.className = 'tbtn' + (state.solo === k ? ' act' : ''); bS.textContent = 'S';
      bS.title = '独奏';

      // 可见 / 静音 / 独奏都会写进工程设置：也要能撤销
      row.onclick = function (ev) {
        if (ev.target === nm) return;
        pushUndo();
        state.hidden[k] = !state.hidden[k];
        buildTracks(); drawAll(); updateSel();
      };
      bEye.onclick = function (ev) { ev.stopPropagation(); pushUndo(); state.hidden[k] = !state.hidden[k]; buildTracks(); drawAll(); };
      bM.onclick = function (ev) { ev.stopPropagation(); pushUndo(); state.muted[k] = !state.muted[k]; buildTracks(); drawAll(); };
      bS.onclick = function (ev) {
        ev.stopPropagation();
        pushUndo();
        state.solo = (state.solo === k) ? null : k;
        buildTracks(); drawAll();
      };
      nm.ondblclick = function (ev) {
        ev.stopPropagation();
        var v = window.prompt('轨道名', t.name || '');
        if (v === null) return;
        v = v.trim();
        if (v === (t.name || '')) return;
        pushUndo();
        t.name = v;
        markDirty(); buildTracks();
      };
      inst.onclick = function (ev) {
        ev.stopPropagation();
        var p = window.prompt('GM 音色号 (0-127)', String(t.program));
        if (p === null) return;
        var n = parseInt(p, 10);
        if (!isFinite(n)) { hint('需要 0-127 的数字', true); return; }
        n = clamp(n, 0, 127);
        if (n === t.program) return;
        pushUndo();
        t.program = n;
        t.instrument = (window.GM_NAMES && window.GM_NAMES[n]) || ('program ' + n);
        markDirty(); buildTracks();
      };
      row.appendChild(bEye); row.appendChild(sw); row.appendChild(nm);
      row.appendChild(inst); row.appendChild(ct); row.appendChild(bM); row.appendChild(bS);
      box.appendChild(row);
    });
  }

  // ───────────── 选区 ─────────────
  function selectedNotes() {
    if (!state.sel || !state.doc) return [];
    var S = state.sel, out = [];
    visibleTracks().forEach(function (t) {
      t.notes.forEach(function (n) {
        if (n[2] < S.p0 || n[2] > S.p1) return;
        var ns = n[0], ne = n[0] + n[1];
        if (ne < S.t0 || ns > S.t1) return;
        out.push({ track: t, note: n });
      });
    });
    return out;
  }
  function pointedNotes() {
    var out = [];
    if (!state.doc) return out;
    allTracks().forEach(function (t) {
      t.notes.forEach(function (n) { if (state.selected[n[4]]) out.push({ track: t, note: n }); });
    });
    return out;
  }
  function targetNotes() {
    var seen = {}, out = [];
    selectedNotes().concat(pointedNotes()).forEach(function (x) {
      if (seen[x.note[4]]) return;
      seen[x.note[4]] = 1;
      out.push(x);
    });
    return out;
  }
  function noteDicts(list) {
    return list.map(function (x) {
      return { id: x.note[4], pitch: x.note[2], start_tick: Math.round(x.note[5]),
               duration_ticks: Math.max(1, Math.round(x.note[6])),
               velocity: x.note[3], track: x.track.index, channel: x.track.channel };
    });
  }

  function updateSel() {
    var list = targetNotes();
    var boxSel = selectedNotes().length, pointSel = pointedNotes().length;
    $('selCount').textContent = list.length + ' 个音符' +
      (boxSel && pointSel ? '（框 ' + boxSel + ' + 点 ' + pointSel + '）' : '');
    var box = $('selBox');
    if (!state.sel && !pointSel) {
      box.textContent = '在卷帘上拖框圈选，或 Shift+点击多选；双击空白处加音符。';
      $('noteList').innerHTML = '';
      return;
    }
    var lines = [];
    if (state.sel) {
      var S = state.sel;
      lines.push('时间 ' + S.t0.toFixed(2) + 's – ' + S.t1.toFixed(2) + 's（' +
                 (S.t1 - S.t0).toFixed(2) + 's）');
      lines.push('音高 ' + noteName(S.p0) + ' – ' + noteName(S.p1) + '（' + S.p0 + '–' + S.p1 + '）');
    }
    if (list.length) {
      var byTrack = {};
      list.forEach(function (x) { (byTrack[x.track.name] = byTrack[x.track.name] || []).push(x); });
      lines.push('');
      Object.keys(byTrack).forEach(function (k) {
        var arr = byTrack[k];
        var pitches = arr.map(function (x) { return x.note[2]; });
        var vels = arr.map(function (x) { return x.note[3]; });
        var avg = Math.round(vels.reduce(function (a, b) { return a + b; }, 0) / vels.length);
        lines.push(k + '：' + arr.length + ' 音，' +
                   noteName(Math.min.apply(null, pitches)) + '–' +
                   noteName(Math.max.apply(null, pitches)) + '，力度均 ' + avg);
      });
    }
    box.textContent = lines.join('\n');
    renderNoteList(list);
  }

  function renderNoteList(list) {
    var box = $('noteList');
    box.innerHTML = '';
    list.slice(0, 120).forEach(function (x) {
      var n = x.note;
      var d = document.createElement('div');
      var a = document.createElement('span'); a.className = 'pit';
      a.textContent = noteName(n[2]) + '(' + n[2] + ')';
      var b = document.createElement('span'); b.className = 'tm';
      b.textContent = fmtTime(n[0]) + ' · ' + n[1].toFixed(2) + 's · ' + x.track.name;
      var c = document.createElement('span'); c.className = 'vl';
      c.textContent = 'v' + n[3];
      d.appendChild(a); d.appendChild(b); d.appendChild(c);
      d.onclick = function () {
        state.selected = {}; state.selected[n[4]] = true; state.sel = null;
        scrollToTime(n[0]); drawAll(); updateSel();
      };
      box.appendChild(d);
    });
    if (list.length > 120) {
      var more = document.createElement('div');
      more.textContent = '… 还有 ' + (list.length - 120) + ' 个';
      box.appendChild(more);
    }
  }

  function scrollToTime(t) {
    var sc = $('rollScroll');
    var x = t * state.pps;
    if (x < sc.scrollLeft || x > sc.scrollLeft + sc.clientWidth - 60) {
      sc.scrollLeft = Math.max(0, x - sc.clientWidth * 0.3);
    }
  }

  // ───────────── 标记（annotation）：纯格式化函数 ─────────────
  // [marker-pure:start] 这一段不读全局 state，可以单独抽出来用 node 验证。
  // bar/beat 规则与后端 annotations._bar_beat 一致（都是 1-based）。
  function barBeatAt(tick, bars, tpb) {
    if (tick == null) return [null, null];
    if (!bars || !bars.length) return [null, null];
    var first = bars[0];
    if (first[5] == null) return [first[0] + 1, null];
    if (tick < first[5]) return [first[0] + 1, 1];
    for (var i = 0; i < bars.length; i++) {
      var b = bars[i];
      if (b[5] == null) continue;
      if (b[5] <= tick && tick < b[6]) {
        var beat = Math.max(1, Math.round((tpb || 480) * 4 / Math.max(1, b[4])));
        return [b[0] + 1, 1 + Math.floor((tick - b[5]) / beat)];
      }
    }
    var last = bars[bars.length - 1];
    if (last[5] == null) return [last[0] + 1, null];
    var bt = Math.max(1, Math.round((tpb || 480) * 4 / Math.max(1, last[4])));
    return [last[0] + 1, 1 + Math.max(0, Math.floor((tick - last[5]) / bt))];
  }

  function fmtBarBeat(pair) {
    if (!pair || pair[0] == null) return '';
    return '第 ' + pair[0] + ' 小节' + (pair[1] ? ' · 第 ' + pair[1] + ' 拍' : '');
  }

  function fmtBarBeatSpan(start, end) {
    var a = fmtBarBeat(start);
    if (!a) return '';
    if (!end || end[0] == null) return a;
    if (start[0] === end[0] && start[1] === end[1]) return a;
    if (start[0] === end[0] && start[1]) {
      return '第 ' + start[0] + ' 小节 · 第 ' + start[1] + '–' +
        (end[1] || start[1]) + ' 拍';
    }
    var b = fmtBarBeat(end);
    return a + (b ? ' – ' + b : '');
  }

  function markerSpanLabel(ann, bars, tpb) {
    var ctx = (ann && ann.context) || {};
    var bb = ctx.bar_beat || {};
    var start = (bb.start && bb.start[0] != null) ? bb.start
      : (ann && ann.start_tick != null ? barBeatAt(ann.start_tick, bars, tpb) : null);
    var end = (bb.end && bb.end[0] != null) ? bb.end
      : (ann && ann.end_tick != null ? barBeatAt(ann.end_tick, bars, tpb) : null);
    var label = fmtBarBeatSpan(start, end);
    if (label) return label;
    if (ann && ann.start_tick != null) {
      var s = ann.start_tick, e = ann.end_tick != null ? ann.end_tick : s;
      return 'tick ' + s + (e !== s ? '–' + e : '');
    }
    return '未指定时间';
  }

  function markerKeyLabel(ann) {
    var key = (ann && ann.context && ann.context.key) || {};
    if (!key.ok || !key.root_name) return '调性未知';
    var text = key.root_name + (key.scale ? ' ' + key.scale : '');
    if (typeof key.confidence === 'number') {
      text += ' · ' + Math.round(key.confidence * 100) + '%';
    }
    return text;
  }

  function markerChordLabel(ann, max) {
    var chords = (ann && ann.context && ann.context.chords) || [];
    if (!chords.length) return '';
    var n = max || 4;
    var parts = chords.slice(0, n).map(function (c) {
      return (c.bar ? c.bar + ': ' : '') + (c.label || '?');
    });
    return parts.join(' · ') + (chords.length > n ? ' …' : '');
  }

  function markerTrackLabel(ann) {
    var tr = (ann && ann.context && ann.context.track) || null;
    if (tr && tr.name) return tr.name + (tr.instrument ? ' · ' + tr.instrument : '');
    if (ann && ann.track != null) return '轨道 ' + (ann.track + 1);
    return '';
  }

  function markerNoteCountLabel(ann) {
    var n = (ann && ann.note_ids && ann.note_ids.length) || 0;
    if (n) return n + ' 个音符';
    return (ann && ann.start_tick != null) ? '时间区间' : '';
  }

  function markerStatusLabel(status) {
    if (status === 'completed') return '已完成';
    if (status === 'dismissed') return '已忽略';
    if (status === 'pending') return '待处理';
    return status || '未知';
  }
  // [marker-pure:end]

  // ───────────── 标记：选区快照 / 面板 / 列表 / 决策 ─────────────
  function markerSelectionInfo() {
    if (!state.doc) return null;
    var list = targetNotes();
    var trackSet = {};
    list.forEach(function (x) { trackSet[x.track.index] = true; });
    var startTick = null, endTick = null;
    if (state.sel) {
      startTick = Math.max(0, Math.round(secToTick(state.sel.t0)));
      endTick = Math.max(startTick, Math.round(secToTick(state.sel.t1)));
    } else if (list.length) {
      var lo = Infinity, hi = -Infinity;
      list.forEach(function (x) {
        var s = Math.max(0, Math.round(x.note[5]));
        var e = s + Math.max(1, Math.round(x.note[6]));
        if (s < lo) lo = s;
        if (e > hi) hi = e;
      });
      startTick = lo; endTick = hi;
    }
    var trackKeys = Object.keys(trackSet);
    return {
      // 未保存的新音符 id（new:…）重载后就失效了，只带后端认识的 id；
      // 它们的位置仍由 tick 区间覆盖。
      noteIds: list.map(function (x) { return x.note[4]; }).filter(function (id) {
        return String(id).indexOf('new:') !== 0;
      }),
      startTick: startTick, endTick: endTick,
      track: trackKeys.length === 1 ? +trackKeys[0] : null,
      trackCount: trackKeys.length,
      noteCount: list.length
    };
  }

  function markerTargetText(info) {
    if (!info) return '';
    var parts = [];
    if (info.startTick != null) {
      parts.push(markerSpanLabel(
        { start_tick: info.startTick, end_tick: info.endTick, context: {} },
        (state.doc && state.doc.bars) || [], state.tpb));
    }
    if (info.noteCount) parts.push(info.noteCount + ' 个音符');
    if (info.trackCount === 1 && info.track != null) {
      var t = findTrackIndex(info.track);
      parts.push('轨 ' + (t ? (t.name || ('轨道 ' + (t.index + 1))) : info.track));
    } else if (info.trackCount > 1) {
      parts.push(info.trackCount + ' 条轨');
    }
    return parts.join(' · ');
  }

  function renderMarkerTarget(info) {
    var el = $('markerTarget');
    if (!el) return;
    el.textContent = '';
    if (!info || (!info.noteCount && info.startTick == null)) {
      el.textContent = '先在卷帘上选音符或框选一段';
      return;
    }
    var strong = document.createElement('b');
    strong.textContent = markerTargetText(info) || '当前选区';
    el.appendChild(strong);
    var note = document.createElement('span');
    note.textContent = info.playhead != null ? '（播放头 ' + fmtTime(info.playhead) + ' 附近）' : '（按打开面板时的选区）';
    el.appendChild(note);
  }

  function markerAtPlayhead() {
    var end = Math.max(0, state.doc.duration || 0);
    var at = Math.min(end, Math.max(0, state.playT));
    var first = Math.round(secToTick(Math.max(0, at - 2)));
    return {
      playhead: at, startTick: first,
      endTick: Math.max(first + 1, Math.round(secToTick(Math.min(end, at + 2)))),
      noteIds: [], track: null, trackCount: 0, noteCount: 0
    };
  }

  function toggleMarkerComposer(force, atPlayhead) {
    var box = $('markerComposer');
    if (!box) return;
    var show = force === undefined ? box.hidden : !!force;
    if (!show) {
      box.hidden = true;
      state.markerDraft = null;
      return;
    }
    if (!state.doc) { hint('请先打开一首曲子', true); return; }
    if (!box.hidden && atPlayhead && $('markerText').value.trim()) {
      hint('请先提交或取消正在写的标记，再标记播放头位置', true);
      $('markerText').focus();
      return;
    }
    var info = atPlayhead ? markerAtPlayhead() : markerSelectionInfo();
    if (!info.noteCount && info.startTick == null) info = markerAtPlayhead();
    state.markerDraft = info;
    renderMarkerTarget(info);
    box.hidden = false;
    $('markerText').focus();
    hint('写一句评论，Ctrl+Enter 提交（Esc 取消）');
  }

  function submitMarker() {
    if (!state.doc) return;
    var info = state.markerDraft;
    if (!info) {
      hint('先打开标记面板（Shift+M）', true);
      return;
    }
    var comment = ($('markerText').value || '').trim();
    if (!comment) { hint('写一句评论再提交', true); $('markerText').focus(); return; }
    var body = { piece: state.doc.id, comment: comment };
    if (info.noteIds.length) body.note_ids = info.noteIds;
    if (info.startTick != null) {
      body.start_tick = info.startTick;
      body.end_tick = info.endTick;
    }
    if (info.track != null) body.track = info.track;
    var btn = $('btnMarkerSubmit');
    if (btn.disabled) return;
    btn.disabled = true;
    fetch('/api/annotations', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().then(function (j) { return { status: r.status, body: j }; });
    }).then(function (res) {
      btn.disabled = false;
      if (!res.body.ok) {
        hint('提交失败：' + (res.body.detail || res.body.error || res.status), true);
        return;
      }
      if (state.markerDraft === info && $('markerText').value.trim() === comment) {
        $('markerText').value = '';
        toggleMarkerComposer(false);
      }
      hint('标记已提交（v' + res.body.annotation.request_version + '）');
      refreshAnnotations();
    }).catch(function (e) {
      btn.disabled = false;
      hint('提交失败：' + e.message, true);
    });
  }

  function refreshAnnotations() {
    if (!state.doc) {
      state.annotations = [];
      renderAnnotations();
      return Promise.resolve();
    }
    var piece = state.doc.id;
    var seq = ++state.markerSeq;
    return fetch('/api/annotations?piece=' + encodeURIComponent(piece))
      .then(function (r) { return r.json(); }).then(function (res) {
        if (seq !== state.markerSeq || !state.doc || state.doc.id !== piece) return;
        if (!res || !res.ok) {
          hint('标记列表读取失败：' +
               ((res && (res.detail || res.error)) || '未知错误'), true);
          return;
        }
        state.annotations = res.annotations || [];
        renderAnnotations();
      }).catch(function (e) {
        if (seq !== state.markerSeq) return;
        hint('标记列表读取失败：' + e.message, true);
      });
  }

  function renderAnnotations() {
    var box = $('markerList');
    if (!box) return;
    var all = state.annotations || [];
    var pending = all.filter(function (a) { return a.status === 'pending'; }).length;
    var count = $('markerCount');
    if (count) count.textContent = '（' + pending + ' 待处理 / ' + all.length + '）';
    var filter = state.markerFilter || '';
    var rows = filter ? all.filter(function (a) { return a.status === filter; }) : all;
    box.innerHTML = '';
    if (!rows.length) {
      var empty = document.createElement('div');
      empty.className = 'marker-empty';
      empty.textContent = !state.doc ? '先打开一份曲子。'
        : (filter === 'pending'
          ? '没有待处理的标记。选中音符后点「✎ 标记」或按 Shift+M。'
          : '没有标记。');
      box.appendChild(empty);
      return;
    }
    rows.forEach(function (a) { box.appendChild(markerCard(a)); });
  }

  function markerCard(a) {
    var card = document.createElement('article');
    card.className = 'marker-card ' + (a.status || 'pending');
    card.dataset.id = a.id;
    card.title = '点击定位到这条标记';
    card.onclick = function () { jumpToAnnotation(a); };

    var head = document.createElement('div');
    head.className = 'marker-head';
    var span = document.createElement('b');
    span.textContent = markerSpanLabel(a, (state.doc && state.doc.bars) || [], state.tpb);
    head.appendChild(span);
    var badge = document.createElement('span');
    badge.className = 'marker-badge ' + (a.status || 'pending');
    badge.textContent = markerStatusLabel(a.status);
    head.appendChild(badge);
    var ver = document.createElement('span');
    ver.className = 'marker-ver';
    ver.textContent = 'v' + (a.request_version || 1);
    ver.title = 'request_version：完成时必须带上它';
    head.appendChild(ver);
    card.appendChild(head);

    var bits = [markerKeyLabel(a)];
    var chords = markerChordLabel(a, 4);
    if (chords) bits.push('和弦 ' + chords);
    var tr = markerTrackLabel(a);
    if (tr) bits.push('轨 ' + tr);
    var cnt = markerNoteCountLabel(a);
    if (cnt) bits.push(cnt);
    var meta = document.createElement('div');
    meta.className = 'marker-meta';
    meta.textContent = bits.filter(Boolean).join(' · ');
    card.appendChild(meta);

    var comment = document.createElement('p');
    comment.className = 'marker-comment';
    comment.textContent = a.comment || '（无评论）';
    card.appendChild(comment);

    if (a.status === 'pending') {
      var actions = document.createElement('div');
      actions.className = 'marker-actions';
      var jump = document.createElement('button');
      jump.textContent = '跳转';
      jump.onclick = function (ev) { ev.stopPropagation(); jumpToAnnotation(a); };
      var done = document.createElement('button');
      done.className = 'done';
      done.textContent = '完成';
      done.title = '标记为已处理（带当前 v' + a.request_version + '）';
      done.onclick = function (ev) { ev.stopPropagation(); decideAnnotation(a, 'complete'); };
      var ignore = document.createElement('button');
      ignore.className = 'ignore';
      ignore.textContent = '忽略';
      ignore.onclick = function (ev) { ev.stopPropagation(); decideAnnotation(a, 'dismiss'); };
      actions.appendChild(jump); actions.appendChild(done); actions.appendChild(ignore);
      card.appendChild(actions);
    } else if (a.completion) {
      var fin = document.createElement('div');
      fin.className = 'marker-meta';
      fin.textContent = '由 ' + (a.completion.actor || '?') + ' 处理' +
        (a.completion.note ? ' · ' + a.completion.note : '') +
        (a.completion.at ? ' · ' + String(a.completion.at).replace('T', ' ') : '');
      card.appendChild(fin);
    }
    return card;
  }

  function jumpToAnnotation(a) {
    if (!state.doc || a.piece_id !== state.doc.id) return;
    var want = {};
    (a.note_ids || []).forEach(function (id) { want[id] = true; });
    var found = {};
    allTracks().forEach(function (t) {
      t.notes.forEach(function (n) { if (want[n[4]]) found[n[4]] = { track: t, note: n }; });
    });
    var ids = Object.keys(found);
    var at = a.start_tick != null ? tickToSec(a.start_tick)
      : (ids.length ? found[ids[0]].note[0] : state.playT);
    if (ids.length) {
      state.selected = {};
      ids.forEach(function (id) { state.selected[id] = true; });
      state.sel = null;
    } else if (a.start_tick != null) {
      var t0 = tickToSec(a.start_tick);
      var t1 = a.end_tick != null ? tickToSec(a.end_tick) : t0;
      state.selected = {};
      state.sel = { t0: t0, t1: Math.max(t0 + 0.001, t1), p0: 0, p1: 127 };
    }
    seek(at);
    scrollToTime(at);
    updateSel(); drawAll();
    var missing = (a.note_ids || []).length - ids.length;
    hint('已定位标记' + (ids.length ? '（选中 ' + ids.length + ' 音）' : '') +
         (missing > 0 ? '；有 ' + missing + ' 个音符已不在当前 MIDI 里' : ''));
  }

  function decideAnnotation(a, action) {
    var body = { id: a.id, action: action };
    if (action === 'complete') body.request_version = a.request_version;
    fetch('/api/annotations/decision', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) {
      return r.json().then(function (j) { return { status: r.status, body: j }; });
    }).then(function (res) {
      if (res.status === 409 || res.body.error === 'conflict') {
        hint('这条标记已被更新，已刷新到新版本', true);
        refreshAnnotations();
        return;
      }
      if (!res.body.ok) {
        hint('处理失败：' + (res.body.detail || res.body.error || res.status), true);
        return;
      }
      hint(action === 'complete' ? '标记已完成' : '标记已忽略');
      refreshAnnotations();
    }).catch(function (e) { hint('处理失败：' + e.message, true); });
  }

  // ───────────── 撤销 / 重做（快照） ─────────────
  function cloneJSON(v) { return v == null ? v : JSON.parse(JSON.stringify(v)); }
  function snapshot() {
    return {
      notes: allTracks().map(function (t) {
        return { key: trackKey(t), arr: t.notes.map(function (n) { return n.slice(); }) };
      }),
      meta: allTracks().map(function (t) {
        return { key: trackKey(t), name: t.name, program: t.program,
                 instrument: t.instrument, volume: t.volume, pan: t.pan };
      }),
      cc: cloneJSON(state.ccEdit || {}),
      ccDirty: cloneJSON(state.ccDirty || {}),
      // clip / 段落 / 选中状态 / 轨道可见性也是可逆修改的一部分
      regions: cloneJSON(state.regions || []),
      sections: cloneJSON(state.sections || []),
      selected: cloneJSON(state.selected || {}),
      sel: cloneJSON(state.sel),
      trackView: {
        hidden: cloneJSON(state.hidden || {}),
        muted: cloneJSON(state.muted || {}),
        solo: state.solo
      }
    };
  }
  function restore(snap) {
    if (!snap) return;
    if (snap.cc) state.ccEdit = cloneJSON(snap.cc);
    if (snap.ccDirty) state.ccDirty = cloneJSON(snap.ccDirty);
    snap.notes.forEach(function (s) {
      var t = findTrackByKey(s.key);
      if (t) t.notes = s.arr.map(function (n) { return n.slice(); });
    });
    snap.meta.forEach(function (s) {
      var t = findTrackByKey(s.key);
      if (t) { t.name = s.name; t.program = s.program; t.instrument = s.instrument;
               t.volume = s.volume; t.pan = s.pan; }
    });
    if (snap.regions) state.regions = cloneJSON(snap.regions);
    if (snap.sections) state.sections = cloneJSON(snap.sections);
    if (snap.selected) state.selected = cloneJSON(snap.selected);
    state.sel = snap.sel ? cloneJSON(snap.sel) : null;
    if (snap.trackView) {
      state.hidden = cloneJSON(snap.trackView.hidden || {});
      state.muted = cloneJSON(snap.trackView.muted || {});
      state.solo = snap.trackView.solo;
    }
    if (state.regionSeq < state.regions.length + 1) state.regionSeq = state.regions.length + 1;
  }
  function pushUndoSnapshot(snap) {
    state.undo.push(snap || snapshot());
    if (state.undo.length > 40) state.undo.shift();
    state.redo = [];
  }
  function pushUndo() { pushUndoSnapshot(snapshot()); }
  // 外部 MIDI CC 是一串连续消息：按时间窗合并成一步撤销，别一次旋钮几十步
  function pushUndoCC() {
    var now = Date.now();
    if (now - (state._ccUndoAt || 0) < 700) return;
    state._ccUndoAt = now;
    pushUndo();
  }
  function settingsSignature() {
    return JSON.stringify({
      regions: state.regions, sections: state.sections,
      muted: state.muted, solo: state.solo, hidden: state.hidden,
      filterProgram: state.filterProgram
    });
  }
  function undo() {
    if (!state.undo.length) { hint('没有可撤销的操作', true); return; }
    var sig = settingsSignature();
    state.redo.push(snapshot());
    restore(state.undo.pop());
    touchDirty(); updateDirtyBadge(); buildTracks(); drawAll(); updateSel(); updateStats();
    if (sig !== settingsSignature()) saveProjectSettings(true);   // 工程设置也回滚
    hint('已撤销（' + state.undo.length + ' 步可撤销）');
  }
  function redo() {
    if (!state.redo.length) { hint('没有可重做的操作', true); return; }
    var sig = settingsSignature();
    state.undo.push(snapshot());
    restore(state.redo.pop());
    touchDirty(); updateDirtyBadge(); buildTracks(); drawAll(); updateSel(); updateStats();
    if (sig !== settingsSignature()) saveProjectSettings(true);
    hint('已重做');
  }
  function touchDirty() {
    state.dirty = true;
    // 正在进行的保存里没有这次改动：回来时别自动重载把它盖掉
    if (state.saveInFlight) state.editedDuringSave = true;
  }
  function markDirty() { touchDirty(); updateDirtyBadge(); pushPending(); updateStats(); }
  function updateDirtyBadge() {
    var el = $('btnSave');
    if (!el) return;
    el.textContent = state.dirty ? '💾 另存 MIDI ●' : '💾 另存 MIDI';
    el.style.borderColor = state.dirty ? 'var(--sel)' : '';
    el.style.color = state.dirty ? 'var(--sel)' : '';
  }

  // 把「人改了什么」推给后端，agent 用 read_pending_edits 就能看见
  var _pendingTimer = null;
  function pushPending() {
    if (_pendingTimer) return;
    _pendingTimer = setTimeout(function () {
      _pendingTimer = null;
      var patch = collectPatch();
      if (!patch.adds.length && !patch.updates.length && !patch.deletes.length &&
          !patch.track_edits.length) return;
      fetch('/api/pending_edits', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ piece: state.doc && state.doc.id,
                               edits: patch.updates.concat(patch.adds) })
      }).catch(function () {});
    }, 500);
  }

  // ───────────── 补丁：从内存差异算出「要写什么」 ─────────────
  function collectPatch() {
    var patch = { updates: [], adds: [], deletes: [], track_edits: [],
                  cc_edits: [], meta_edits: {} };
    if (!state.doc) return patch;
    var cur = {};
    allTracks().forEach(function (t) {
      var key = trackKey(t);
      t.notes.forEach(function (n) {
        var id = n[4];
        if (String(id).indexOf('new:') === 0) {
          patch.adds.push({
            track: t.index, start_tick: Math.max(0, Math.round(n[5])),
            duration_ticks: Math.max(1, Math.round(n[6])),
            pitch: clamp(Math.round(n[2]), 0, 127),
            velocity: clamp(Math.round(n[3]), 1, 127),
            channel: t.channel
          });
          return;
        }
        cur[id] = true;
        var o = state.origNotes[id];
        if (!o) {
          patch.adds.push({
            track: t.index, start_tick: Math.max(0, Math.round(n[5])),
            duration_ticks: Math.max(1, Math.round(n[6])),
            pitch: clamp(Math.round(n[2]), 0, 127),
            velocity: clamp(Math.round(n[3]), 1, 127),
            channel: t.channel
          });
          return;
        }
        var u = { id: id }, changed = false;
        if (Math.round(n[2]) !== o[2]) { u.pitch = Math.round(n[2]); changed = true; }
        if (Math.round(n[3]) !== o[3]) { u.velocity = Math.round(n[3]); changed = true; }
        if (Math.abs(n[5] - o[5]) > 0.5) { u.start_tick = Math.max(0, Math.round(n[5])); changed = true; }
        if (Math.abs(n[6] - o[6]) > 0.5) { u.duration_ticks = Math.max(1, Math.round(n[6])); changed = true; }
        if (changed) patch.updates.push(u);
      });
      var om = state.origMeta[key];
      if (om) {
        var te = { index: t.index }, tch = false;
        if ((t.name || '') !== (om.name || '')) { te.name = t.name || ''; tch = true; }
        if (t.program !== om.program) { te.program = t.program; tch = true; }
        if (t.volume !== om.volume) { te.volume = t.volume; tch = true; }
        if (t.pan !== om.pan) { te.pan = t.pan; tch = true; }
        if (tch) patch.track_edits.push(te);
      }
    });
    Object.keys(state.origNotes).forEach(function (id) {
      if (!cur[id]) patch.deletes.push(id);
    });
    Object.keys(state.ccDirty).forEach(function (ti) {
      var lanes = state.ccEdit[+ti] || {};
      var t = findTrackIndex(+ti);
      Object.keys(lanes).forEach(function (c) {
        var pts = lanes[c].slice().sort(function (a, b) { return a[0] - b[0]; });
        patch.cc_edits.push({ index: +ti, controller: c,
                              channel: t ? t.channel : 0, points: pts });
      });
    });
    return patch;
  }

  // ───────────── 命中测试 ─────────────
  function xyToPos(x, y) {
    var row = Math.floor((state.viewH - y) / state.rowH);
    return { t: Math.max(0, Math.min(state.doc.duration, x / state.pps)),
             p: clamp(state.pitchLo + row, 0, 127) };
  }
  function hitTest(x, y) {
    var d = state.doc;
    if (!d) return null;
    var pps = state.pps, rowH = state.rowH, lo = state.pitchLo;
    var tracks = visibleTracks();
    for (var ti = tracks.length - 1; ti >= 0; ti--) {
      var t = tracks[ti];
      for (var i = t.notes.length - 1; i >= 0; i--) {
        var n = t.notes[i];
        if (n[2] < lo || n[2] > state.pitchHi) continue;
        var nx = n[0] * pps, nw = Math.max(2, n[1] * pps);
        var ny = pitchY(n[2]), nh = Math.max(3, rowH - 1);
        if (x >= nx - 2 && x <= nx + nw + 2 && y >= ny - 1 && y <= ny + nh + 1) {
          return { track: t, note: n, edge: (x >= nx + nw - 5) ? 'right' : 'body' };
        }
      }
    }
    return null;
  }
  function canvasPos(ev) {
    var r = roll.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  }
  function selFromPoints(a, b) {
    return { t0: Math.min(a.t, b.t), t1: Math.max(a.t, b.t),
             p0: Math.min(a.p, b.p), p1: Math.max(a.p, b.p) };
  }

  // ───────────── 卷帘交互 ─────────────
  roll.addEventListener('contextmenu', function (ev) {
    ev.preventDefault();
    if (state.view === 'score') return;
    var pos = canvasPos(ev);
    var hit = hitTest(pos.x, pos.y);
    if (hit) { pushUndo(); removeNote(hit.track, hit.note); afterChange('已删除 1 个音符'); }
  });

  roll.addEventListener('dblclick', function (ev) {
    if (!state.doc || state.view === 'score') return;
    var pos = canvasPos(ev);
    if (hitTest(pos.x, pos.y)) return;
    var pp = xyToPos(pos.x, pos.y);
    pushUndo();
    addNoteAt(pp.p, snapTNoAlt(pp.t, ev));
    afterChange('已加音符 ' + noteName(pp.p) + ' @ ' + fmtTime(snapT(pp.t)));
  });

  roll.addEventListener('pointerdown', function (ev) {
    if (!state.doc || ev.button !== 0) return;
    if (state.view === 'score') {
      var r0 = roll.getBoundingClientRect();
      seek(Math.max(0, Math.min(state.doc.duration, (ev.clientX - r0.left) / state.pps)));
      drawAll();
      return;
    }
    roll.setPointerCapture(ev.pointerId);
    var pos = canvasPos(ev);
    var hit = hitTest(pos.x, pos.y);

    if (state.tool === 'erase') {
      if (hit) { pushUndo(); removeNote(hit.track, hit.note); afterChange('已擦除 1 个音符'); }
      return;
    }

    if (state.tool === 'draw' && !hit) {
      var pp = xyToPos(pos.x, pos.y);
      var startT = snapTNoAlt(pp.t, ev);
      var dur = state.lastDrawDur || Math.max(0.05, tickToSec(gridTicks() || (state.tpb / 2)) - tickToSec(0));
      pushUndo();
      var n = addNoteAt(pp.p, startT, dur);
      state.drawGhost = null;
      state.noteDrag = {
        track: n.track, note: n.note, mode: 'resize-right', x0: pos.x, y0: pos.y,
        orig: { start: n.note[0], dur: n.note[1], pitch: n.note[2], vel: n.note[3] },
        moved: false, isNew: true, set: [n]
      };
      // 画笔单击就已经新增了音符：立刻标脏并推送 pending
      markDirty();
      drawAll(); updateSel();
      return;
    }

    if (hit) {
      var id = hit.note[4];
      if (ev.shiftKey) {
        state.selected[id] = !state.selected[id];
      } else if (!state.selected[id]) {
        state.selected = {}; state.selected[id] = true;
        state.sel = null;
      }
      audition(hit.note[2], hit.note[3], hit.note[4]);
      var set = targetNotes();
      if (!set.length) set = [{ track: hit.track, note: hit.note }];
      state.noteDrag = {
        track: hit.track, note: hit.note, mode: hit.edge,
        x0: pos.x, y0: pos.y,
        orig: { start: hit.note[0], dur: hit.note[1], pitch: hit.note[2], vel: hit.note[3] },
        moved: false, beforeSnap: snapshot(), pushed: false,
        set: set.map(function (x) {
          return { track: x.track, note: x.note,
                   start: x.note[0], dur: x.note[1], pitch: x.note[2], vel: x.note[3],
                   tick: x.note[5], durTick: x.note[6] };
        })
      };
      drawAll(); updateSel();
      return;
    }

    // 空白：框选
    if (!ev.shiftKey) { state.selected = {}; }
    var tp = xyToPos(pos.x, pos.y);
    state.dragging = {
      x0: pos.x, y0: pos.y, tp0: tp,
      additive: ev.shiftKey && state.sel,
      prev: (ev.shiftKey && state.sel) ? { t0: state.sel.t0, t1: state.sel.t1,
                                           p0: state.sel.p0, p1: state.sel.p1 } : null
    };
    if (!ev.shiftKey) state.sel = null;
    drawAll();
  });

  roll.addEventListener('pointermove', function (ev) {
    var pos = canvasPos(ev);

    if (state.noteDrag) {
      var g = state.noteDrag;
      var dx = pos.x - g.x0;
      if (Math.abs(dx) > 2 || Math.abs(pos.y - g.y0) > 2) g.moved = true;
      if (!g.moved) return;
      if (!g.pushed && g.beforeSnap) {
        // 第一次真的动了才压栈：点一下不该产生一步撤销
        pushUndoSnapshot(g.beforeSnap);
        g.pushed = true;
      }
      var noSnap = ev.altKey;

      if (g.mode === 'right' || g.mode === 'resize-right') {
        var primary = g.set[0];
        var endSec = primary.start + primary.dur + dx / state.pps;
        var endTick = noSnap ? secToTick(endSec) : snapTick(secToTick(endSec));
        var newDurTick = Math.max(1, endTick - Math.round(primary.tick));
        primary.note[6] = newDurTick;
        primary.note[1] = Math.max(0.01, tickToSec(primary.tick + newDurTick) - g.set[0].note[0]);
        state.lastDrawDur = primary.note[1];
        hint('时值 ' + primary.note[1].toFixed(3) + 's / ' + newDurTick + ' tick');
      } else {
        var dRow = Math.round((g.y0 - pos.y) / state.rowH);
        // 时间：以主音符为基准算 tick 位移，其它音符按同一 tick 位移走（变速曲也不漂）
        var p0 = g.set[0];
        var wantTick = noSnap ? secToTick(p0.start + dx / state.pps)
                              : snapTick(secToTick(p0.start + dx / state.pps));
        var dTick = wantTick - Math.round(p0.tick);
        g.set.forEach(function (s) {
          var st = Math.max(0, Math.round(s.tick) + dTick);
          s.note[5] = st;
          s.note[0] = tickToSec(st);
          var np = s.pitch + dRow;
          if (np >= 0 && np <= 127) s.note[2] = np;
        });
        audition(g.set[0].note[2], g.set[0].note[3], g.set[0].note[4]);
        hint('移动 ' + dTick + ' tick · ' + noteName(g.set[0].note[2]) +
             ' @ ' + fmtTime(g.set[0].note[0]));
      }
      drawAll(); updateSel();
      return;
    }

    if (state.dragging) {
      var a = state.dragging.tp0, b = xyToPos(pos.x, pos.y);
      var s = selFromPoints(a, b);
      if (state.dragging.additive && state.dragging.prev) {
        var pv = state.dragging.prev;
        s = { t0: Math.min(s.t0, pv.t0), t1: Math.max(s.t1, pv.t1),
              p0: Math.min(s.p0, pv.p0), p1: Math.max(s.p1, pv.p1) };
      }
      state.sel = s;
      drawAll(); updateSel();
      return;
    }

    // 悬停
    var h = hitTest(pos.x, pos.y);
    if (h) {
      state.hover = { noteId: h.note[4] };
      roll.style.cursor = h.edge === 'right' ? 'ew-resize' : 'grab';
    } else {
      state.hover = null;
      roll.style.cursor = state.tool === 'draw' ? 'copy'
        : state.tool === 'erase' ? 'not-allowed' : 'crosshair';
    }
    drawRoll();
  });

  roll.addEventListener('pointerup', function (ev) {
    try { roll.releasePointerCapture(ev.pointerId); } catch (e) {}
    if (state.noteDrag) {
      var g = state.noteDrag;
      state.noteDrag = null;
      if (g.moved || g.isNew) { markDirty(); }
      drawAll(); updateSel();
      return;
    }
    if (!state.dragging) return;
    state.dragging = null;
    updateSel();
    if (state.sel && (state.sel.t1 - state.sel.t0) < 0.02) state.sel = null;
    drawAll();
  });

  roll.addEventListener('wheel', function (ev) {
    if (ev.ctrlKey) {
      ev.preventDefault();
      var dy = ev.deltaY > 0 ? -3 : 3;
      state.pps = clamp(state.pps + dy, 4, 400);
      // 滚轮也是「用户缩放意图」的写入点：不写 ppsWanted，下一次 layout
      // 会把它拉回旧 wanted，缩放看起来像没生效（rev-studio R4）。
      state.ppsWanted = state.pps;
      $('zoomX').value = Math.min(400, Math.round(state.pps));
      layout(); drawAll();
      return;
    }
    if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX)) {
      $('rollScroll').scrollLeft += ev.deltaY;
      ev.preventDefault();
    }
  }, { passive: false });

  // ───────────── 力度区 ─────────────
  function velPos(ev) {
    var r = velC.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  }
  function yToVel(y) {
    var H = state.velH;
    return clamp(Math.round((H - 8 - y) / (H - 26) * 127), 1, 127);
  }
  function nearestNotesAt(x, maxD) {
    var best = [], pps = state.pps;
    visibleTracks().forEach(function (t) {
      t.notes.forEach(function (n) {
        var nx = n[0] * pps, nw = Math.max(2, n[1] * pps);
        if (x >= nx - 4 && x <= nx + nw + 4) best.push({ track: t, note: n });
      });
    });
    return best;
  }

  velC.addEventListener('pointerdown', function (ev) {
    if (!state.doc) return;
    velC.setPointerCapture(ev.pointerId);
    var pos = velPos(ev);
    if (!laneIsVelocity()) {
      if (ev.button === 2) return;
      var hit = ccNearest(pos.x, pos.y);
      pushUndo();
      if (hit) {
        state.ccDrag = { track: hit.track, index: hit.index, value: null };
      } else {
        var track = visibleTracks()[0] || allTracks()[0];
        if (!track) return;
        var pts = lanePointsOf(track).slice();
        var tick = Math.max(0, Math.round(snapTick(secToTick(pos.x / state.pps))));
        var val = laneValue(pos.y, state.velH);
        pts.push([tick, val]);
        pts.sort(function (a, b) { return a[0] - b[0]; });
        laneSet(track, pts);
        var idx = -1;
        for (var i = 0; i < pts.length; i++) if (pts[i][0] === tick) idx = i;
        state.ccDrag = { track: track, index: idx, value: val };
      }
      drawAll();
      return;
    }
    var hits = nearestNotesAt(pos.x, 14);
    if (!hits.length) { hint('在力度区点音符的柱子', true); return; }
    state.velDrag = { notes: hits, value: yToVel(pos.y), before: snapshot() };
    hits.forEach(function (h) { h.note[3] = state.velDrag.value; });
    drawAll();
  });
  velC.addEventListener('pointermove', function (ev) {
    if (state.ccDrag && !laneIsVelocity()) {
      var p0 = velPos(ev);
      var pts0 = lanePointsOf(state.ccDrag.track).slice();
      if (!pts0[state.ccDrag.index]) return;
      var v0 = laneValue(p0.y, state.velH);
      pts0[state.ccDrag.index] = [pts0[state.ccDrag.index][0], v0];
      laneSet(state.ccDrag.track, pts0);
      drawAll();
      hint(laneLabel() + ' = ' + v0);
      return;
    }
    if (!state.velDrag) return;
    var pos = velPos(ev);
    state.velDrag.value = yToVel(pos.y);
    var hits = nearestNotesAt(pos.x, 14);
    if (hits.length) {
      state.velDrag.notes = hits;
      hits.forEach(function (h) { h.note[3] = state.velDrag.value; });
    } else {
      state.velDrag.notes.forEach(function (h) { h.note[3] = state.velDrag.value; });
    }
    drawAll();
    hint('力度 → ' + state.velDrag.value);
  });
  velC.addEventListener('pointerup', function (ev) {
    if (state.ccDrag && !laneIsVelocity()) {
      try { velC.releasePointerCapture(ev.pointerId); } catch (e) {}
      state.ccDrag = null;
      commitLane();
      return;
    }
    if (!state.velDrag) return;
    try { velC.releasePointerCapture(ev.pointerId); } catch (e) {}
    var v = state.velDrag;
    state.velDrag = null;
    state.undo.push(v.before);
    if (state.undo.length > 40) state.undo.shift();
    state.redo = [];
    markDirty();
    drawAll(); updateSel();
    hint('力度 → ' + v.notes.length + ' 个音符（Ctrl+Z 可撤销）。⚠ 点「另存 MIDI」才写文件。');
  });
  velC.addEventListener('contextmenu', function (ev) {
    if (laneIsVelocity() || !state.doc) return;
    ev.preventDefault();
    var pos = velPos(ev);
    var hit = ccNearest(pos.x, pos.y, 10);
    if (!hit) return;
    pushUndo();
    var pts = lanePointsOf(hit.track).slice();
    pts.splice(hit.index, 1);
    laneSet(hit.track, pts);
    commitLane();
  });

  velC.addEventListener('wheel', function (ev) {
    if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX)) {
      $('rollScroll').scrollLeft += ev.deltaY;
      ev.preventDefault();
    }
  }, { passive: false });

  // ───────────── 时间线点击 = 定位 ─────────────
  tl.addEventListener('pointerdown', function (ev) {
    if (!state.doc || ev.button === 2) return;
    var r = tl.getBoundingClientRect();
    var x = ev.clientX - r.left, y = ev.clientY - r.top;
    var rg = regionAt(x, y);
    if (rg) {
      var t = findTrackIndex(rg.track);
      var inside = t ? t.notes.filter(function (n) {
        return n[5] >= rg.start_tick && n[5] < rg.end_tick;
      }) : [];
      state.regionDrag = {
        region: rg, x0: x, startTick: rg.start_tick, endTick: rg.end_tick,
        notes: inside.map(function (n) { return { n: n, tick: n[5] }; }),
        moved: false, beforeSnap: snapshot(), pushed: false
      };
      try { tl.setPointerCapture(ev.pointerId); } catch (e) {}
      return;
    }
    seek(Math.max(0, Math.min(state.doc.duration, x / state.pps)));
    drawAll();
  });

  tl.addEventListener('pointermove', function (ev) {
    if (!state.regionDrag) return;
    var r = tl.getBoundingClientRect();
    var x = ev.clientX - r.left;
    var delta = Math.round(snapTick(secToTick(x / state.pps))) -
                Math.round(snapTick(secToTick(state.regionDrag.x0 / state.pps)));
    if (!delta) return;
    var d = state.regionDrag;
    if (!d.pushed) { pushUndoSnapshot(d.beforeSnap); d.pushed = true; }
    d.moved = true;
    d.region.start_tick = Math.max(0, d.startTick + delta);
    d.region.end_tick = Math.max(d.region.start_tick + 1, d.endTick + delta);
    d.notes.forEach(function (o) {
      o.n[5] = Math.max(0, o.tick + delta);
      o.n[0] = tickToSec(o.n[5]);
    });
    drawAll();
    hint('拖动 clip：' + delta + ' tick');
  });

  tl.addEventListener('pointerup', function (ev) {
    if (!state.regionDrag) return;
    var d = state.regionDrag;
    state.regionDrag = null;
    try { tl.releasePointerCapture(ev.pointerId); } catch (e) {}
    if (d.moved) {
      allTracks().forEach(function (t) {
        t.notes.sort(function (a, b) { return a[0] - b[0]; });
      });
      markDirty();
      saveProjectSettings(true);
      hint('clip 已移动（音符随之移动）；点「另存 MIDI」写文件');
    }
    drawAll();
  });

  tl.addEventListener('contextmenu', function (ev) {
    if (!state.doc) return;
    var r = tl.getBoundingClientRect();
    var rg = regionAt(ev.clientX - r.left, ev.clientY - r.top);
    if (!rg) return;
    ev.preventDefault();
    pushUndo();
    state.regions = state.regions.filter(function (x) { return x.id !== rg.id; });
    saveProjectSettings(false);
    drawAll();
    hint('已删除 clip「' + (rg.name || rg.id) + '」（音符保留）');
  });

  tl.addEventListener('dblclick', function (ev) {
    if (!state.doc) return;
    var r = tl.getBoundingClientRect();
    var rg = regionAt(ev.clientX - r.left, ev.clientY - r.top);
    if (!rg) return;
    var name = window.prompt('Clip 名称', rg.name || '');
    if (name === null) return;
    var nm = name.trim() || rg.name;
    if (nm === rg.name) return;
    pushUndo();
    rg.name = nm;
    saveProjectSettings(false);
    drawAll();
  });

  // ───────────── Clip / 段落操作 ─────────────
  function createClipsFromSelection() {
    if (!state.sel) { hint('先框选一段再建 clip', true); return; }
    var a = Math.round(secToTick(state.sel.t0));
    var b = Math.round(secToTick(state.sel.t1));
    if (b - a < 1) { hint('选区太短', true); return; }
    var tracks = visibleTracks();
    if (!tracks.length) { hint('没有可见轨道', true); return; }
    tracks.forEach(function (t) {
      var hit = t.notes.some(function (n) { return n[5] >= a && n[5] < b; });
      if (!hit) return;
      state.regions.push({ id: 'rg' + (++state.regionSeq), track: t.index,
                           start_tick: a, end_tick: b,
                           name: t.name + ' · clip' });
    });
    saveProjectSettings(false);
    drawAll();
    hint('已建 clip（在时间线上拖动整块，右键删除块）');
  }

  function clipsAtPlayhead() {
    var tick = Math.round(secToTick(state.playT));
    return state.regions.filter(function (rg) {
      return tick >= rg.start_tick && tick < rg.end_tick;
    });
  }

  function deleteClipContent() {
    var list = clipsAtPlayhead();
    if (!list.length) { hint('播放头处没有 clip', true); return; }
    pushUndo();
    list.forEach(function (rg) {
      var t = findTrackIndex(rg.track);
      if (t) {
        t.notes = t.notes.filter(function (n) {
          return !(n[5] >= rg.start_tick && n[5] < rg.end_tick);
        });
      }
      state.regions = state.regions.filter(function (x) { return x.id !== rg.id; });
    });
    markDirty(); saveProjectSettings(true); drawAll(); updateSel();
    afterChange('已删除 ' + list.length + ' 个 clip 的内容');
  }

  function createSectionFromSelection() {
    var a, b;
    if (state.sel) {
      a = Math.round(secToTick(state.sel.t0));
      b = Math.round(secToTick(state.sel.t1));
    } else {
      var tick = Math.round(secToTick(state.playT));
      var bar = barTicksAt(tick);
      a = Math.floor(tick / bar) * bar;
      b = a + bar * 4;
    }
    var name = window.prompt('段落名', '段落 ' + ((state.sections || []).length + 1));
    if (name === null) return;
    var role = window.prompt('段落角色（可空：intro / verse / chorus / bridge / outro）', '');
    pushUndo();
    state.sections.push({ id: 'sec' + Date.now(), name: name.trim() || '段落',
                          role: (role || '').trim(), start_tick: a, end_tick: b });
    saveProjectSettings(false);
    drawAll();
    hint('已加段落「' + name + '」');
  }

  function openSections() {
    var rows = (state.sections || []).map(function (s, i) {
      return '<tr data-i="' + i + '"><td>' + esc(s.name) + '</td><td>' + esc(s.role || '') +
        '</td><td>' + s.start_tick + '</td><td>' + s.end_tick + '</td>' +
        '<td><button data-del="1">删</button></td></tr>';
    }).join('') || '<tr><td colspan="5">还没有段落。框选一段后点「用选区建段落」。</td></tr>';
    openDlg('段落（sections）', '<table class="dlgtbl"><thead><tr><th>名称</th><th>角色</th>' +
      '<th>起 tick</th><th>止 tick</th><th></th></tr></thead><tbody id="secBody">' + rows +
      '</tbody></table>', [
        { label: '用选区建段落', cls: 'primary', on: function () { closeDlg(); createSectionFromSelection(); } },
        { label: '关闭', on: closeDlg },
      ]);
    $('secBody').addEventListener('click', function (ev) {
      var b = ev.target.closest('button[data-del]');
      if (!b) return;
      var i = +b.closest('tr').dataset.i;
      pushUndo();
      state.sections.splice(i, 1);
      saveProjectSettings(true);
      drawAll();
      openSections();
    });
  }

  // ───────────── 编辑动作 ─────────────
  function addNoteAt(pitch, startSec, durSec) {
    var target = visibleTracks()[0] || allTracks()[0];
    if (!target) return null;
    var st = Math.max(0, Math.round(snapTick(secToTick(startSec))));
    var dt = Math.max(1, Math.round(snapTick(secToTick(startSec + (durSec || 0.25))) - st));
    var n = [tickToSec(st), Math.max(0.01, tickToSec(st + dt) - tickToSec(st)),
             clamp(pitch, 0, 127), 100, 'new:' + (++state.newSeq),
             st, dt];
    target.notes.push(n);
    target.notes.sort(function (a, b) { return a[0] - b[0]; });
    state.selected = {}; state.selected[n[4]] = true;
    state.sel = null;
    audition(n[2], n[3], n[4]);
    return { track: target, note: n };
  }

  function removeNote(track, note) {
    var i = track.notes.indexOf(note);
    if (i >= 0) track.notes.splice(i, 1);
    delete state.selected[note[4]];
  }

  function removeSelected() {
    var list = targetNotes();
    if (!list.length) { hint('先选音符', true); return; }
    pushUndo();
    list.forEach(function (x) {
      var t = x.track;
      var i = t.notes.indexOf(x.note);
      if (i >= 0) t.notes.splice(i, 1);
      delete state.selected[x.note[4]];
    });
    afterChange('已删除 ' + list.length + ' 个音符');
  }

  function afterChange(msg) {
    markDirty(); drawAll(); updateSel(); updateStats();
    if (msg) hint(msg + '。⚠ 点「另存 MIDI」才写文件。');
  }

  function duplicateSelected(offsetTicks) {
    var list = targetNotes();
    if (!list.length) { hint('先选音符', true); return; }
    pushUndo();
    var off = offsetTicks || currentGridTicks() || state.tpb;
    list.forEach(function (x) {
      var n = x.note.slice();
      var st = Math.round(n[5]) + off;
      n[5] = st; n[0] = tickToSec(st);
      n[4] = 'new:' + (++state.newSeq);
      x.track.notes.push(n);
    });
    allTracks().forEach(function (t) { t.notes.sort(function (a, b) { return a[0] - b[0]; }); });
    afterChange('已重复 ' + list.length + ' 个音符（+ ' + off + ' tick）');
  }

  function currentGridTicks() {
    var g = gridTicks();
    if (g) return g;
    if (state.snap === 'bar') return barTicksAt(secToTick(state.playT));
    return state.tpb / 4;
  }

  // 调服务器做变换（一套实现，三个面共用）
  // 把服务器返回的音符结果写回内存；返回 true 表示有改动
  function applyOpResult(list, after, opts) {
    var byId = {}, seen = {};
    (after || []).forEach(function (a) { if (a.id) { byId[a.id] = a; seen[a.id] = 1; } });
    var changed = 0;
    list.forEach(function (x) {
      var a = byId[x.note[4]];
      if (!a) {
        if (opts && opts.allowDelete) {
          // 该音符在结果里消失了（删时间段 / 过滤）→ 从轨道上移除
          var i = x.track.notes.indexOf(x.note);
          if (i >= 0) { x.track.notes.splice(i, 1); changed++; }
        }
        return;
      }
      x.note[2] = clamp(Math.round(a.pitch), 0, 127);
      x.note[3] = clamp(Math.round(a.velocity), 1, 127);
      var st = Math.max(0, Math.round(a.start_tick));
      x.note[5] = st;
      x.note[0] = tickToSec(st);
      var dt = Math.max(1, Math.round(a.duration_ticks));
      x.note[6] = dt;
      x.note[1] = Math.max(0.005, tickToSec(st + dt) - tickToSec(st));
      changed++;
    });
    // 新增（duplicate 等返回 id=null 的音符）
    var fallbackTrack = (opts && opts.targetTrack) || visibleTracks()[0] || allTracks()[0];
    (after || []).forEach(function (a) {
      if (a.id !== null && a.id !== undefined) return;
      var target = (a.track !== undefined && findTrackIndex(a.track)) || fallbackTrack;
      if (!target) return;
      var dt2 = Math.max(1, Math.round(a.duration_ticks));
      var st2 = Math.max(0, Math.round(a.start_tick));
      target.notes.push([tickToSec(st2), Math.max(0.005, tickToSec(st2 + dt2) - tickToSec(st2)),
                         clamp(Math.round(a.pitch), 0, 127),
                         clamp(Math.round(a.velocity), 1, 127),
                         'new:' + (++state.newSeq), st2, dt2]);
      changed++;
    });
    allTracks().forEach(function (t) { t.notes.sort(function (a, b) { return a[0] - b[0]; }); });
    return changed > 0;
  }

  function callTransform(notes, op, params, onDone, opts) {
    var p = Object.assign({}, params || {});
    if (op === 'quantize' && p.grid_ticks === undefined) p.grid_ticks = currentGridTicks();
    hint('处理中…');
    fetch('/api/transform', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ op: op, params: p, notes: notes })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { hint('变换失败：' + (res.detail || res.error), true); return; }
      onDone(res.notes || [], opts);
    }).catch(function (e) { hint('变换失败：' + e.message, true); });
  }

  function runOp(op, params) {
    var list = targetNotes();
    if (!list.length) { hint('先选音符', true); return; }
    var pieceId = state.doc.id;
    // 先压栈再发请求：请求回来前用户还能继续编辑
    pushUndo();
    callTransform(noteDicts(list), op, params, function (after) {
      if (!state.doc || state.doc.id !== pieceId) return;   // 已经切曲：丢弃旧响应
      applyOpResult(list, after, {});
      afterChange('已应用 ' + op + '（' + list.length + ' 个音符）');
    });
  }

  // 作用于整首（时间段插入/删除这类操作不能只看选区）
  function runOpAll(op, params, allowDelete) {
    if (!state.doc) return;
    var list = [];
    allTracks().forEach(function (t) {
      t.notes.forEach(function (n) { list.push({ track: t, note: n }); });
    });
    if (!list.length) { hint('没有音符', true); return; }
    var pieceId = state.doc.id;
    pushUndo();
    callTransform(noteDicts(list), op, params, function (after) {
      if (!state.doc || state.doc.id !== pieceId) return;
      var changed = applyOpResult(list, after, { allowDelete: !!allowDelete });
      afterChange(changed ? ('已应用 ' + op) : ('没有变化（' + op + '）'));
    });
  }


  // ───────────── WebAudio 试音（本机合成，不加依赖） ─────────────
  var _actx = null, _lastAud = 0, _lastAudPitch = -1, _sampleCache = {};
  var auditionSeq = 0, auditionSources = new Set();
  function trackAudition(source) {
    auditionSources.add(source);
    source.onended = function () { auditionSources.delete(source); };
  }
  var _trackBufs = {};


  function trackSampleKey(ts) {
    return [ts.url, ts.gain, ts.root_pitch, ts.pitch_shift_semitones,
            ts.offset_sec, ts.loop].join('|');
  }
  function trackOfNote(noteId) {
    var tracks = allTracks();
    for (var i = 0; i < tracks.length; i++) {
      var notes = tracks[i].notes;
      for (var j = 0; j < notes.length; j++) {
        if (notes[j][4] === noteId) return tracks[i].index;
      }
    }
    return null;
  }
  function preloadTrackSamples() {
    if (!state.trackSamples) return;
    Object.keys(state.trackSamples).forEach(function (k) {
      var ts = state.trackSamples[k];
      if (!ts || !ts.url) return;
      var key = trackSampleKey(ts);
      if (_trackBufs[key]) return;
      try {
        _actx = _actx || new (window.AudioContext || window.webkitAudioContext)();
      } catch (e) { return; }
      fetch(ts.url).then(function (r) { return r.arrayBuffer(); })
        .then(function (ab) { return _actx.decodeAudioData(ab); })
        .then(function (buf) { _trackBufs[key] = buf; })
        .catch(function () {});
    });
  }
  function playTrackSample(ts, pitch, vel, fallback) {
    try {
      _actx = _actx || new (window.AudioContext || window.webkitAudioContext)();
      if (_actx.state === 'suspended') _actx.resume();
      var key = trackSampleKey(ts);
      var root = ts.root_pitch == null ? 60 : ts.root_pitch;
      var rate = Math.pow(2, ((pitch - root) + (ts.pitch_shift_semitones || 0)) / 12);
      var seq = auditionSeq;
      var start = function (buf) {
        if (seq !== auditionSeq) return;
        var t = _actx.currentTime;
        var src = _actx.createBufferSource(), g = _actx.createGain();
        src.buffer = buf;
        src.loop = !!ts.loop;
        src.playbackRate.value = rate;
        var dur = Math.min(4, buf.duration / rate);
        var peak = Math.min(0.5, 0.05 + (vel || 90) / 127 * 0.3) *
                   (ts.gain == null ? 1 : ts.gain);
        g.gain.setValueAtTime(0.0001, t);
        g.gain.linearRampToValueAtTime(peak, t + 0.008);
        if (!src.loop) g.gain.exponentialRampToValueAtTime(0.0001, t + Math.max(0.05, dur));
        src.connect(g); g.connect(_actx.destination);
        src.start(t, Math.max(0, ts.offset_sec || 0));
        trackAudition(src);
        if (!src.loop) src.stop(t + dur + 0.05);
      };
      if (_trackBufs[key]) { start(_trackBufs[key]); return; }
      fetch(ts.url).then(function (r) { return r.arrayBuffer(); })
        .then(function (ab) { return _actx.decodeAudioData(ab); })
        .then(function (buf) { _trackBufs[key] = buf; start(buf); })
        .catch(function () { if (seq === auditionSeq && fallback) fallback(); });
    } catch (e) { if (fallback) fallback(); }
  }
  function playTriangle(pitch, vel) {
    try {
      _actx = _actx || new (window.AudioContext || window.webkitAudioContext)();
      if (_actx.state === 'suspended') _actx.resume();
      var t = _actx.currentTime;
      var o = _actx.createOscillator(), g = _actx.createGain();
      o.type = 'triangle';
      o.frequency.value = 440 * Math.pow(2, (pitch - 69) / 12);
      var peak = Math.min(0.22, 0.03 + (vel || 90) / 127 * 0.18);
      g.gain.setValueAtTime(0.0001, t);
      g.gain.linearRampToValueAtTime(peak, t + 0.012);
      g.gain.exponentialRampToValueAtTime(0.0001, t + 0.42);
      o.connect(g); g.connect(_actx.destination);
      o.start(t); trackAudition(o); o.stop(t + 0.45);
    } catch (e) { /* 没有音频设备也照样编辑 */ }
  }

  function playSample(binding, vel, fallback) {
    try {
      _actx = _actx || new (window.AudioContext || window.webkitAudioContext)();
      if (_actx.state === 'suspended') _actx.resume();
      var seq = auditionSeq;
      var start = function (buf) {
        if (seq !== auditionSeq) return;
        var t = _actx.currentTime;
        var src = _actx.createBufferSource(), g = _actx.createGain();
        src.buffer = buf;
        src.loop = !!binding.loop;
        var rate = Math.pow(2, (binding.pitch_shift_semitones || 0) / 12);
        src.playbackRate.value = rate;
        var dur = Math.min(4, buf.duration / rate);
        var peak = Math.min(0.5, 0.05 + (vel || 90) / 127 * 0.3) *
                   (binding.gain == null ? 1 : binding.gain);
        g.gain.setValueAtTime(0.0001, t);
        g.gain.linearRampToValueAtTime(peak, t + 0.008);
        if (!src.loop) g.gain.exponentialRampToValueAtTime(0.0001, t + Math.max(0.05, dur));
        src.connect(g); g.connect(_actx.destination);
        src.start(t, Math.max(0, binding.offset_sec || 0));
        trackAudition(src);
        if (!src.loop) src.stop(t + dur + 0.05);
      };
      var key = [binding.url, binding.gain, binding.pitch_shift_semitones,
                 binding.offset_sec, binding.loop].join('|');
      if (_sampleCache[key]) { start(_sampleCache[key]); return; }
      fetch(binding.url).then(function (r) { return r.arrayBuffer(); })
        .then(function (ab) { return _actx.decodeAudioData(ab); })
        .then(function (buf) { _sampleCache[key] = buf; start(buf); })
        .catch(function () { if (seq === auditionSeq && fallback) fallback(); });
    } catch (e) { if (fallback) fallback(); }
  }

  function audition(pitch, vel, noteId) {
    if (proposalAudio || !$('sndChk') || !$('sndChk').checked) return;
    var now = Date.now();
    if (now - _lastAud < 55 && pitch === _lastAudPitch) return;
    _lastAud = now; _lastAudPitch = pitch;
    var track = noteId ? trackOfNote(noteId) : null;
    var ts = track != null ? state.trackSamples[String(track)] : null;
    if (ts && ts.url) {
      playTrackSample(ts, pitch, vel, function () { playTriangle(pitch, vel); });
      return;
    }
    var binding = noteId && state.sampleBindings && state.sampleBindings[noteId];
    if (binding && binding.url) {
      playSample(binding, vel, function () { playTriangle(pitch, vel); });
      return;
    }
    playTriangle(pitch, vel);
  }

  function findTrackIndex(index) {
    for (var i = 0; i < allTracks().length; i++) {
      if (allTracks()[i].index === index) return allTracks()[i];
    }
    return null;
  }

  // ───────────── 更多操作（摇摆 / 乐理 / 时间段） ─────────────
  function insertChord() {
    var spec = window.prompt('和弦（例如 Cmaj7 / Am7 / F#dim）', 'Cmaj7');
    if (!spec) return;
    var tr = visibleTracks()[0] || allTracks()[0];
    if (!tr) return;
    var at = Math.max(0, Math.round(snapTick(secToTick(state.playT))));
    var dur = Math.max(1, currentGridTicks() * 2);
    var pieceId = state.doc.id;
    var before = snapshot();
    fetch('/api/chord', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ spec: spec, octave: 4, start_tick: at,
                             duration_ticks: dur, velocity: 90,
                             track: tr.index, channel: tr.channel })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { hint('和弦失败：' + (res.detail || res.error), true); return; }
      if (!state.doc || state.doc.id !== pieceId) return;
      pushUndoSnapshot(before);
      res.notes.forEach(function (x) {
        var st = Math.max(0, Math.round(x.start_tick));
        var dt = Math.max(1, Math.round(x.duration_ticks));
        tr.notes.push([tickToSec(st), Math.max(0.005, tickToSec(st + dt) - tickToSec(st)),
                       clamp(x.pitch, 0, 127), x.velocity,
                       'new:' + (++state.newSeq), st, dt]);
      });
      tr.notes.sort(function (a, b) { return a[0] - b[0]; });
      afterChange('已插入 ' + (res.label || spec) + '（' + res.notes.length + ' 个音）');
    }).catch(function (e) { hint('和弦失败：' + e.message, true); });
  }

  function detectKey() {
    if (!state.doc) return;
    fetch('/api/key', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ piece: state.doc.id })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { hint('无法判断调：' + (res.detail || ''), true); return; }
      state.detectedKey = { root: res.root_name, scale: res.scale,
                            confidence: res.confidence };
      hint('估计调性：' + res.root_name + ' ' + res.scale +
           '（置信度 ' + res.confidence + '）');
    }).catch(function (e) { hint('检测失败：' + e.message, true); });
  }

  function handleMore(value) {
    if (!value) return;
    var parts = value.split(':');
    var what = parts[0];
    if (what === 'swing') {
      var st = parseFloat(parts[1] || '0.5');
      var params = { grid_ticks: currentGridTicks(), strength: st };
      if (targetNotes().length) runOp('swing', params);
      else runOpAll('swing', params, false);
      return;
    }
    if (what === 'key') { detectKey(); return; }
    if (what === 'snapkey') {
      if (!state.detectedKey) {
        fetch('/api/key', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ piece: state.doc.id })
        }).then(function (r) { return r.json(); }).then(function (res) {
          if (!res.ok) { hint('无法判断调，请用「按指定调吸附」', true); return; }
          state.detectedKey = { root: res.root_name, scale: res.scale };
          runOp('snap_to_scale', { root: res.root_name, scale: res.scale });
        });
        return;
      }
      runOp('snap_to_scale', { root: state.detectedKey.root,
                               scale: state.detectedKey.scale });
      return;
    }
    if (what === 'scale') {
      var spec = window.prompt('调（root scale，例如 "C major" / "A harmonic_minor"）',
                               state.detectedKey
                                 ? (state.detectedKey.root + ' ' + state.detectedKey.scale)
                                 : 'C major');
      if (!spec) return;
      var bits = spec.trim().split(/\s+/);
      runOp('snap_to_scale', { root: bits[0], scale: bits[1] || 'major' });
      return;
    }
    if (what === 'clip-create') { createClipsFromSelection(); return; }
    if (what === 'clip-del') { deleteClipContent(); return; }
    if (what === 'clip-rename') {
      var at = clipsAtPlayhead();
      if (!at.length) { hint('播放头处没有 clip', true); return; }
      var nm = window.prompt('Clip 名称', at[0].name || '');
      if (nm === null) return;
      at.forEach(function (rg) { rg.name = nm.trim() || rg.name; });
      saveProjectSettings(false); drawAll();
      return;
    }
    if (what === 'section-create') { createSectionFromSelection(); return; }
    if (what === 'section-panel') { openSections(); return; }
    if (what === 'drums') { openDrumGrid(); return; }
    if (what === 'chord') { insertChord(); return; }
    if (what === 'insertbar') {
      var bars = state.doc.bars || [];
      var atT = state.playT, bar = bars.length ? bars[bars.length - 1] : null;
      for (var i = 0; i < bars.length; i++) {
        if (state.playT >= bars[i][1] && state.playT < bars[i][1] + bars[i][2]) { bar = bars[i]; break; }
      }
      if (!bar) { hint('这份 MIDI 没有小节信息', true); return; }
      var atTick = Math.max(0, Math.round(secToTick(bar[1])));
      var len = Math.max(1, barTicksAt(atTick));
      runOpAll('insert_time', { at_tick: atTick, length: len }, false);
      return;
    }
    if (what === 'duprange') {
      if (!state.sel) { hint('先框选一段', true); return; }
      var span = Math.round(secToTick(state.sel.t1) - secToTick(state.sel.t0));
      if (span < 1) { hint('选区太短', true); return; }
      runOp('duplicate', { tick_offset: span, pitch_offset: 0 });
      return;
    }
    if (what === 'delrange') {
      if (!state.sel) { hint('先框选一段', true); return; }
      var a = Math.round(secToTick(state.sel.t0));
      var b = Math.round(secToTick(state.sel.t1));
      if (b - a < 1) { hint('选区太短', true); return; }
      runOpAll('delete_time', { start_tick: a, end_tick: b }, true);
      return;
    }
  }

  // ───────────── 复制 / 粘贴 ─────────────
  function copyNotes() {
    var list = targetNotes();
    if (!list.length) { hint('先选音符', true); return; }
    var t0 = Math.min.apply(null, list.map(function (x) { return x.note[5]; }));
    state.clipboard = list.map(function (x) {
      return { track: x.track.index, deltaTick: x.note[5] - t0,
               durTick: x.note[6], pitch: x.note[2], vel: x.note[3] };
    });
    hint('已复制 ' + list.length + ' 个音符（粘贴从播放头开始）');
  }

  function pasteNotes() {
    if (!state.clipboard || !state.clipboard.length) { hint('剪贴板是空的', true); return; }
    pushUndo();
    var anchor = Math.max(0, Math.round(snapTick(secToTick(state.playT))));
    var targets = visibleTracks();
    var fallback = targets[0] || allTracks()[0];
    var n = 0;
    state.clipboard.forEach(function (c) {
      var t = null;
      for (var i = 0; i < allTracks().length; i++) if (allTracks()[i].index === c.track) t = allTracks()[i];
      if (!t || !isVisible(t)) t = fallback;
      if (!t) return;
      var st = anchor + c.deltaTick;
      var dt = Math.max(1, Math.round(c.durTick));
      t.notes.push([tickToSec(st), Math.max(0.005, tickToSec(st + dt) - tickToSec(st)),
                    c.pitch, c.vel, 'new:' + (++state.newSeq), st, dt]);
      n++;
    });
    allTracks().forEach(function (t) { t.notes.sort(function (a, b) { return a[0] - b[0]; }); });
    afterChange('已粘贴 ' + n + ' 个音符（含新增音符，另存时会真正写入 MIDI）');
  }

  // ───────────── 保存 ─────────────
  function saveEdits() {
    if (!state.doc) return;
    if (state.saveInFlight) { hint('上一次保存还在进行，请稍候', true); return; }
    var patch = collectPatch();
    var total = patch.updates.length + patch.adds.length + patch.deletes.length +
                patch.track_edits.length + patch.cc_edits.length;
    if (!total) { hint('没有改动', true); return; }
    hint('保存中…（改 ' + patch.updates.length + ' / 增 ' + patch.adds.length +
         ' / 删 ' + patch.deletes.length + ' / 轨 ' + patch.track_edits.length +
         ' / CC ' + patch.cc_edits.length + '）');
    state.saveInFlight = true;
    state.editedDuringSave = false;
    fetch('/api/patch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ piece: state.doc.id, patch: patch,
                             base: state.doc.proposal_rev || state.doc.rev })
    }).then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); })
    .then(function (res) {
      state.saveInFlight = false;
      if (res.error === 'conflict') {
        hint('保存被拒：这份 MIDI 已在别处被改过（' + res.detail +
             '）。请先点「重载」再改，避免覆盖别人的改动。', true);
        return;
      }
      if (res.error) { hint('保存失败：' + (res.detail || res.error), true); return; }
      var msg = '已另存：' + res.path + '（' + res.bytes + ' 字节，改 ' + res.updated +
                ' 增 ' + res.added + ' 删 ' + res.deleted +
                (res.track_edits ? ' / 轨道 ' + res.track_edits : '') +
                (res.cc_tracks ? ' / CC 轨 ' + res.cc_tracks : '') +
                (res.meta_events ? ' / meta ' + res.meta_events : '') +
                '）⛔ 原文件未动';
      var raced = state.editedDuringSave;
      return loadPieces(res.piece_id).then(function () {
        if (raced) {
          // 保存期间又改了：自动重载会把新改动丢掉，交给人决定
          hint(msg + '（保存期间又有新改动，未自动重载，当前编辑仍在）');
          return;
        }
        return selectPiece(res.piece_id, { force: true })
          .then(function () { hint(msg); });
      });
    }).catch(function (e) {
      state.saveInFlight = false;
      hint('保存失败：' + e.message, true);
    });
  }

  // ───────────── 播放（含音频偏移） ─────────────
  function seek(t) {
    state.playT = clamp(t, 0, state.doc ? state.doc.duration : 0);
    state.metroIdx = 0;
    if (state.rtPlaying) {
      var list = state.rtNotes || [];
      state.rtIndex = 0;
      while (state.rtIndex < list.length && list[state.rtIndex].start < state.playT - 0.05) {
        state.rtIndex++;
      }
    }
    if (audio.src) {
      var at = state.playT + (state.audioIsPreview ? 0 : state.offset);
      try { audio.currentTime = Math.max(0, at); } catch (e) {}
    }
    state._lastTick = performance.now();
    drawAll();
    if (state._rafId) followPlayhead();
  }

  // 无音频文件时按真实经过时间推进：帧率不影响速度
  function stepPlayhead(nowMs) {
    var now = nowMs == null ? performance.now() : nowMs;
    var dt = state._lastTick == null ? 0 : (now - state._lastTick) / 1000;
    state._lastTick = now;
    if (!(dt > 0)) return 0;
    // 后台标签页 / 系统休眠会让 rAF 停摆，回到前台时 dt 可能是几十秒。
    // 播放头按真实经过时间补齐，⛔ 不截断（截断会让播放头永久落后）。
    state.playT += dt;
    if (state.loopOn && state.loop && state.playT >= state.loop.b) {
      state.playT = state.loop.a;
      onLoopWrap();
    }
    return dt;
  }

  // 循环回绕后节拍器 / 实时试听 / 录音的游标都要归零，否则第二遍不再打点
  function onLoopWrap() {
    state.metroIdx = 0;
    if (state.rtPlaying) state.rtIndex = 0;
    if (state.rec) state.rec.open = {};
  }

  function tick() {
    if (!state.doc) return;
    if (state.rtPlaying) {
      var rtNow = performance.now();
      var rdt = Math.min(0.12, (rtNow - (state._rtLast || rtNow)) / 1000);
      state._rtLast = rtNow;
      state.playT += rdt;
      if (state.loopOn && state.loop && state.playT >= state.loop.b) {
        state.playT = state.loop.a;
        onLoopWrap();
      }
      if (state.playT > state.doc.duration) { stopAt(0); return; }
      rtSchedule(); drawAll(); followPlayhead();
      state._rafId = requestAnimationFrame(tick);
      return;
    }
    if (audio.src && !audio.paused) {
      // 有音频文件：时间轴跟音频走（偏移 = 音频时间 - MIDI 时间）
      state.playT = Math.max(0, audio.currentTime - (state.audioIsPreview ? 0 : state.offset));
      state._lastTick = performance.now();
      if (state.loopOn && state.loop &&
          (state.playT >= state.loop.b || state.playT < state.loop.a - 0.4)) {
        audio.currentTime = state.loop.a + (state.audioIsPreview ? 0 : state.offset);
        state.playT = state.loop.a;
        onLoopWrap();
      }
    } else if (!audio.src) {
      stepPlayhead();
      if (state.playT > state.doc.duration) { stopAt(0); return; }
    } else {
      state._lastTick = performance.now();
    }
    if (state.metroOn) metroSchedule();
    drawAll(); followPlayhead();
    state._rafId = requestAnimationFrame(tick);
  }

  function followPlayhead() {
    if (!$('followChk').checked) return;
    var sc = $('rollScroll');
    var x = state.playT * state.pps;
    if (x < sc.scrollLeft + 40 || x > sc.scrollLeft + sc.clientWidth - 80) {
      sc.scrollLeft = Math.max(0, x - sc.clientWidth * 0.35);
    }
  }

  function play() {
    if (!state.doc) return;
    if (state.realtime) {
      if (state.rtPlaying) {
        stopRealtime();
        $('btnPlay').textContent = '▶ 播放';
        if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
        drawAll();
        return;
      }
      if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
      startRealtime();
      state._rafId = requestAnimationFrame(tick);
      return;
    }
    if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
    if (audio.src) {
      if (audio.paused) {
        seek(state.playT);
        audio.play().catch(function (e) { hint('播放失败：' + e.message, true); });
        $('btnPlay').textContent = '⏸ 暂停';
      } else {
        audio.pause();
        $('btnPlay').textContent = '▶ 播放';
      }
    } else {
      if (!$('btnPlay').textContent.match('暂停')) {
        // 从当前播放头继续；只有已经到结尾才回到开头
        if (state.playT >= (state.doc.duration || 0)) state.playT = 0;
        state._lastTick = performance.now();
        $('btnPlay').textContent = '⏸ 暂停';
      } else {
        $('btnPlay').textContent = '▶ 播放';
        if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
        drawAll();
        return;
      }
    }
    state._rafId = requestAnimationFrame(tick);
  }

  // 试听后把音频源恢复成原曲，并保留「音频时间 = MIDI 时间 + 偏移」的语义
  function restoreAudioSrc() {
    if (!state.audioIsPreview) return;
    state.audioIsPreview = false;
    if (state.doc && state.doc.has_audio) {
      var want = Math.max(0, state.playT + (state.offset || 0));
      audio.src = state.doc.wav;
      var wantSrc = audio.src;
      audio.load();
      audio.addEventListener('loadedmetadata', function once() {
        audio.removeEventListener('loadedmetadata', once);
        if (audio.src !== wantSrc) return;      // 期间又开始了新的试听
        try { audio.currentTime = want; } catch (e) {}
      });
    } else {
      audio.removeAttribute('src');
      audio.load();
    }
    $('btnPlay').textContent = '▶ 播放';
  }

  function stopAt(t) {
    stopRealtime();
    state.playT = t || 0;
    state.metroIdx = 0;
    state._lastTick = null;
    if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
    if (state.audioIsPreview) restoreAudioSrc();
    else if (audio.src) {
      audio.pause();
      try { audio.currentTime = Math.max(0, state.playT + state.offset); } catch (e) {}
    }
    $('btnPlay').textContent = '▶ 播放';
    drawAll();
  }

  audio.addEventListener('ended', function () {
    if (state.audioIsPreview) { restoreAudioSrc(); drawAll(); return; }
    stopAt(0);
  });

  function toggleLoop() {
    if (!state.loop && state.sel) state.loop = { a: state.sel.t0, b: state.sel.t1 };
    if (!state.loop) {
      var bar = (state.doc && state.doc.bars && state.doc.bars.length)
        ? state.doc.bars[0] : null;
      if (bar) state.loop = { a: bar[1], b: bar[1] + bar[2] * 2 };
      else state.loop = { a: 0, b: Math.min(2, state.doc.duration) };
    }
    state.loopOn = !state.loopOn;
    hint(state.loopOn
      ? '循环开：' + fmtTime(state.loop.a) + ' – ' + fmtTime(state.loop.b) + '（L 关闭）'
      : '循环关');
    drawAll();
  }

  // ───────────── 试听（按静音/独奏从 MIDI 合成） ─────────────
  function quickPreview(extra) {
    if (!state.doc) return;
    var pieceId = state.doc.id;
    var seq = ++state.previewSeq;
    var url = '/api/preview?id=' + encodeURIComponent(pieceId) + '&v=' + Date.now();
    if (extra) {
      url += extra;
    } else {
      var muted = [];
      allTracks().forEach(function (t) {
        if (!isAudible(t)) muted.push(t.index);
      });
      var solo = state.solo !== null ? [findTrackByKey(state.solo).index] : null;
      if (muted.length) url += '&mute=' + muted.join(',');
      if (solo) url += '&solo=' + solo.join(',');
    }
    hint('合成中（几秒）…');
    $('btnQuick').disabled = true;
    fetch(url).then(function (r) { return r.json(); }).then(function (res) {
      $('btnQuick').disabled = false;
      if (seq !== state.previewSeq || !state.doc || state.doc.id !== pieceId) return;
      if (!res.ok) { hint('合成失败：' + (res.detail || res.error), true); return; }
      var t = state.playT;
      state.audioIsPreview = true;
      audio.src = res.url + '?t=' + Date.now();
      audio.load();
      audio.addEventListener('loadedmetadata', function once() {
        audio.removeEventListener('loadedmetadata', once);
        if (seq !== state.previewSeq || !state.audioIsPreview) return;
        try { audio.currentTime = Math.min(t, audio.duration || 0); } catch (e) {}
        audio.play().catch(function () {});
        $('btnPlay').textContent = '⏸ 暂停';
        hint('试听就绪（' + Math.round(res.bytes / 1024) + ' KB）。⚠ 直接合成，没走正式混音/母带。');
      }, { once: true });
    }).catch(function (e) {
      $('btnQuick').disabled = false;
      if (seq === state.previewSeq) hint('合成失败：' + e.message, true);
    });
  }


  // ───────────── 节拍器（走 tempo map） ─────────────
  function rebuildBeats() {
    var d = state.doc;
    if (!d) return;
    var tpb = state.tpb || 480;
    var maxTick = secToTick(d.duration || 0);
    var beats = [];
    for (var k = 0; k * tpb <= maxTick + 1; k++) beats.push(tickToSec(k * tpb));
    state.beatSecs = beats;
    var bits = {};
    (d.bars || []).forEach(function (b) { bits[Math.round(b[1] * 1000)] = 1; });
    state.barBits = bits;
  }
  function metroClick(at, accent) {
    if (!_actx) return;
    var o = _actx.createOscillator(), g = _actx.createGain();
    o.type = 'square';
    o.frequency.value = accent ? 1568 : 1046;
    g.gain.setValueAtTime(0.0001, at);
    g.gain.linearRampToValueAtTime(accent ? 0.16 : 0.09, at + 0.002);
    g.gain.exponentialRampToValueAtTime(0.0001, at + 0.055);
    o.connect(g); g.connect(_actx.destination);
    o.start(at); trackAudition(o); o.stop(at + 0.07);
  }
  function metroSchedule() {
    if (!state.metroOn || !state.doc) { state.metroIdx = 0; return; }
    var beats = state.beatSecs || [];
    if (!beats.length) return;
    while (state.metroIdx < beats.length && beats[state.metroIdx] < state.playT - 0.3) state.metroIdx++;
    var horizon = state.playT + 0.25;
    while (state.metroIdx < beats.length && beats[state.metroIdx] <= horizon) {
      var b = beats[state.metroIdx];
      if (b >= state.playT - 0.05) {
        state.metroClicks = (state.metroClicks || 0) + 1;
        if (_actx) {
          metroClick(_actx.currentTime + Math.max(0, b - state.playT),
                     !!state.barBits[Math.round(b * 1000)]);
        }
      }
      state.metroIdx++;
    }
  }

  // ───────────── MIDI 输入 + 录音 ─────────────
  function isPlaying() { return /暂停/.test($('btnPlay').textContent); }
  function midiNoteOn(pitch, vel) {
    if ($('monChk').checked) audition(pitch, vel);
    if (!state.rec) return;
    var track = state.rec.track;
    var grid = Math.max(1, currentGridTicks());
    var st = Math.max(0, Math.round(snapTick(secToTick(state.playT))));
    var n = [tickToSec(st), Math.max(0.005, tickToSec(st + grid) - tickToSec(st)),
             clamp(Math.round(pitch), 0, 127), clamp(Math.round(vel), 1, 127),
             'new:' + (++state.newSeq), st, grid];
    track.notes.push(n);
    track.notes.sort(function (a, b) { return a[0] - b[0]; });
    state.rec.open[pitch] = { note: n, tick: st };
    drawAll();
  }
  function midiNoteOff(pitch) {
    if (!state.rec) return;
    var o = state.rec.open[pitch];
    if (!o) return;
    delete state.rec.open[pitch];
    var endTick = Math.max(o.tick + 1, Math.round(snapTick(secToTick(state.playT))));
    o.note[6] = endTick - o.tick;
    o.note[1] = Math.max(0.005, tickToSec(endTick) - tickToSec(o.tick));
    drawAll();
  }
  function onMidiMessage(e) {
    var data = e.data || [];
    var type = data[0] & 0xf0;
    var d1 = data[1] || 0, d2 = data[2] || 0;
    if (type === 0x90 && d2 > 0) midiNoteOn(d1, d2);
    else if (type === 0x80 || (type === 0x90 && d2 === 0)) midiNoteOff(d1);
    else if (type === 0xb0 && !laneIsVelocity()) {
      // 外部控制器的 CC 直接写进当前车道
      var tr = visibleTracks()[0];
      if (!tr || String(d1) !== String(state.lane)) return;
      var pts = lanePointsOf(tr).slice();
      var tick = Math.max(0, Math.round(snapTick(secToTick(state.playT))));
      pts.push([tick, clamp(d2, 0, laneMax())]);
      pts.sort(function (a, b) { return a[0] - b[0]; });
      pushUndoCC();
      laneSet(tr, pts);
      drawAll(); markDirty();
    }
  }
  function attachMidiInput(input) {
    if (!input) return;
    state.midi.active = input.id;
    input.onmidimessage = onMidiMessage;
    hint('MIDI 输入：' + input.name);
  }
  function fillMidiSelect() {
    var sel = $('midiIn'), list = [];
    if (state.midi.access) state.midi.access.inputs.forEach(function (i) { list.push(i); });
    sel.innerHTML = '';
    if (!list.length) { sel.hidden = true; return; }
    sel.hidden = false;
    list.forEach(function (i) {
      var o = document.createElement('option');
      o.value = i.id; o.textContent = i.name || i.id;
      sel.appendChild(o);
    });
    if (state.midi.active) sel.value = state.midi.active;
  }
  function connectMidi() {
    if (!navigator.requestMIDIAccess) {
      hint('这个浏览器不支持 Web MIDI（用 Chrome/Edge 试试）', true);
      return;
    }
    hint('请求 MIDI 权限…');
    navigator.requestMIDIAccess({ sysex: false }).then(function (access) {
      state.midi.access = access;
      fillMidiSelect();
      var first = null;
      access.inputs.forEach(function (i) { if (!first) first = i; });
      attachMidiInput(first);
      $('btnMidi').classList.add('on');
      access.onstatechange = function () { fillMidiSelect(); };
      if (!first) hint('已连接 MIDI，但没有检测到输入设备（插上键盘再试）', true);
    }).catch(function (e) {
      hint('MIDI 连接失败：' + e.message, true);
    });
  }
  function toggleRecord() {
    if (state.rec) { stopRecord(); return; }
    if (!state.doc) return;
    var track = visibleTracks()[0] || allTracks()[0];
    if (!track) { hint('没有可写轨道', true); return; }
    if (!state.midi.access) connectMidi();
    pushUndo();                              // 一次录音 = 一步撤销
    state.rec = { track: track, open: {}, startedAt: state.playT };
    if (!isPlaying()) play();
    state.metroIdx = 0;
    $('btnRec').classList.add('on');
    $('btnRec').textContent = '⏹ 停止录音';
    hint('录音中 →「' + (track.name || ('轨道 ' + (track.index + 1))) +
         '」；弹 MIDI 键盘，再点一次停止');
  }
  function stopRecord() {
    if (!state.rec) return;
    var rec = state.rec;
    state.rec = null;
    Object.keys(rec.open).forEach(function (p) { midiNoteOff(+p); });
    $('btnRec').classList.remove('on');
    $('btnRec').textContent = '⏺ 录音';
    markDirty();
    afterChange('录音结束：' + rec.track.notes.filter(function (n) {
      return String(n[4]).indexOf('new:') === 0;
    }).length + ' 个新音符');
  }


  // ───────────── 对话框 ─────────────
  var proposalDialogSeq = 0;
  function openDlg(title, html, actions) {
    proposalDialogSeq++;
    stopProposalAudio();
    if (!state._dlgReturn) state._dlgReturn = document.activeElement;
    $('dlgTitle').textContent = title;
    $('dlgBody').innerHTML = html;
    var box = $('dlgActions');
    box.innerHTML = '';
    (actions || []).forEach(function (a) {
      var b = document.createElement('button');
      b.textContent = a.label;
      if (a.cls) b.className = a.cls;
      b.onclick = a.on;
      box.appendChild(b);
    });
    $('dlg').hidden = false;
    // 焦点移进对话框；Escape / Tab 由全局 keydown 处理
    var target = $('dlgBody').querySelector('input, select, textarea') || $('dlgClose');
    try { target.focus(); } catch (e) {}
  }
  function closeDlg() {
    proposalDialogSeq++;
    stopProposalAudio();
    $('dlg').hidden = true;
    if ($('proposalDetail')) {
      // 释放按钮闭包持有的解码音频。
      $('dlgBody').textContent = '';
      $('dlgActions').textContent = '';
    }
    if (state._dlgReturn && state._dlgReturn.focus) {
      try { state._dlgReturn.focus(); } catch (e) {}
    }
    state._dlgReturn = null;
  }
  function focusableIn(root) {
    if (!root) return [];
    return Array.prototype.filter.call(
      root.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])'),
      function (el) { return !el.disabled && el.offsetParent !== null; });
  }
  function trapFocus(ev, root) {
    var list = focusableIn(root);
    if (!list.length) { ev.preventDefault(); if (root && root.focus) root.focus(); return; }
    var first = list[0], last = list[list.length - 1];
    if (ev.shiftKey && (document.activeElement === first || !root.contains(document.activeElement))) {
      ev.preventDefault(); last.focus();
    } else if (!ev.shiftKey && (document.activeElement === last || !root.contains(document.activeElement))) {
      ev.preventDefault(); first.focus();
    }
  }


  function openTrackSampleDlg() {
    fillSampleList();
    if (!state.doc) return;
    var tracks = visibleTracks();
    if (!tracks.length) { hint('没有可绑定的轨', true); return; }
    var tr = tracks[0];
    var ts = state.trackSamples[String(tr.index)] || {};
    openDlg('轨采样（轨 ' + tr.index + ' · ' + (tr.name || '未命名') + '）',
      '<div class="smpform">' +
      '<label>轨序号<input id="tsTrack" type="number" min="0" value="' + tr.index + '"></label>' +
      '<label>采样路径（music root 内）<input id="tsSrc" list="smpList" value="' + escAttr(ts.source || 'samples/kick.wav') + '"></label>' +
      '<label>root pitch<input id="tsRoot" type="number" min="0" max="127" value="' + (ts.root_pitch == null ? 60 : ts.root_pitch) + '"></label>' +
      '<label>音量（0–2）<input id="tsGain" type="number" step="0.05" min="0" max="2" value="' + (ts.gain == null ? 1 : ts.gain) + '"></label>' +
      '<label class="chk"><input id="tsLoop" type="checkbox"' + (ts.loop ? ' checked' : '') + '><span>循环</span></label>' +
      '</div>',
      [{ label: '取消', on: closeDlg },
       { label: '移除绑定', on: function () { applyTrackSample(Number($('tsTrack').value), null); } },
       { label: '应用', cls: 'primary', on: function () {
           var source = ($('tsSrc').value || '').trim();
           if (!source) { hint('采样路径不能为空', true); return; }
           applyTrackSample(Number($('tsTrack').value), { source: source,
             root_pitch: parseInt($('tsRoot').value, 10),
             gain: Number($('tsGain').value),
             loop: $('tsLoop').checked });
         } }]);
  }

  function applyTrackSample(track, spec) {
    var body = { piece: state.doc.id, track: track };
    if (spec) { body.source = spec.source; body.root_pitch = spec.root_pitch;
                body.gain = spec.gain; body.loop = spec.loop; }
    else body.remove = true;
    fetch('/api/track-samples', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body) }).then(function (r) {
        return r.json().then(function (j) { return { ok: r.ok, j: j }; });
      }).then(function (res) {
        if (!res.ok) { hint('轨采样失败：' + (res.j.detail || res.j.error || '未知错误'), true); return; }
        if (spec) state.trackSamples[String(track)] = res.j.binding;
        else delete state.trackSamples[String(track)];
        _trackBufs = {};
        preloadTrackSamples();
        closeDlg();
        hint(spec ? ('轨 ' + track + ' 已绑定采样') : ('轨 ' + track + ' 已移除采样'));
      }).catch(function () { hint('轨采样请求失败（本地服务不可达？）', true); });
  }
  function escAttr(value) {
    return esc(String(value == null ? '' : value));
  }


  function importAudioFile(file) {
    return fetch('/api/import-sample?name=' + encodeURIComponent(file.name), {
      method: 'POST',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file
    }).then(function (r) {
      return r.json().then(function (j) { return { ok: r.ok, j: j }; });
    }).then(function (res) {
      if (!res.ok) {
        hint('导入音频失败：' + (res.j.detail || res.j.error || '未知错误'), true);
        return null;
      }
      hint('已导入 ' + res.j.source + '；可在「采样…」或「轨采样…」中选择');
      var dl = $('smpList');
      if (dl) dl.innerHTML = '';
      if ($('dlg') && !$('dlg').hidden) fillSampleList();
      return res.j.source;
    }).catch(function (err) { hint('导入音频失败：' + err.message, true); return null; });
  }
  function fillSampleList() {
    var dl = $('smpList');
    if (!dl) return;
    fetch('/api/samples').then(function (r) { return r.json(); })
      .then(function (j) {
        if (!j || !j.files) return;
        dl.innerHTML = '';
        j.files.slice(0, 200).forEach(function (f) {
          var o = document.createElement('option');
          o.value = f;
          dl.appendChild(o);
        });
      }).catch(function () {});
  }
  function openSampleDlg() {
    fillSampleList();
    if (!state.doc) return;
    var ids = Object.keys(state.selected);
    if (!ids.length) { hint('先选中音符，再绑定采样', true); return; }
    var first = state.sampleBindings[ids[0]] || {};
    var src = first.source || 'samples/kick.wav';
    var gain = first.gain == null ? 1 : first.gain;
    var shift = first.pitch_shift_semitones || 0;
    var loop = !!first.loop;
    openDlg('采样绑定（' + ids.length + ' 个音符）',
      '<div class="smpform">' +
      '<label>采样路径（music root 内）<input id="smpSrc" list="smpList" value="' + escAttr(src) + '"></label>' +
      '<label>音量（0–2）<input id="smpGain" type="number" step="0.05" min="0" max="2" value="' + gain + '"></label>' +
      '<label>移调（半音）<input id="smpShift" type="number" step="1" min="-24" max="24" value="' + shift + '"></label>' +
      '<label class="chk"><input id="smpLoop" type="checkbox"' + (loop ? ' checked' : '') + '><span>循环</span></label>' +
      '</div>',
      [{ label: '取消', on: closeDlg },
       { label: '移除绑定', on: function () { applySample(ids, null); } },
       { label: '应用', cls: 'primary', on: function () {
           var source = ($('smpSrc').value || '').trim();
           if (!source) { hint('采样路径不能为空', true); return; }
           applySample(ids, { source: source,
             gain: Number($('smpGain').value),
             pitch_shift_semitones: parseInt($('smpShift').value, 10) || 0,
             loop: $('smpLoop').checked });
         } }]);
  }

  function applySample(ids, spec) {
    var jobs = ids.map(function (id) {
      var body = { piece: state.doc.id, note_id: id };
      if (spec) {
        body.source = spec.source;
        body.gain = spec.gain;
        body.pitch_shift_semitones = spec.pitch_shift_semitones;
        body.loop = spec.loop;
      } else {
        body.remove = true;
      }
      return fetch('/api/sample-bindings', { method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body) }).then(function (r) {
          return r.json().then(function (j) { return { id: id, ok: r.ok, j: j }; });
        });
    });
    Promise.all(jobs).then(function (rows) {
      var ok = rows.filter(function (x) { return x.ok; });
      var bad = rows.filter(function (x) { return !x.ok; });
      ok.forEach(function (x) {
        if (spec) state.sampleBindings[x.id] = x.j.binding;
        else delete state.sampleBindings[x.id];
      });
      if (ok.length) {
        _sampleCache = {};
        drawAll();
      }
      if (bad.length) {
        hint('部分失败：' + (bad[0].j.detail || bad[0].j.error || '未知错误') +
             '（已成功 ' + ok.length + ' / ' + rows.length + '）', true);
        return;
      }
      closeDlg();
      hint(spec ? ('已绑定 ' + ids.length + ' 个音符的采样') : '已移除采样绑定');
    }).catch(function () { hint('绑定请求失败（本地服务不可达？）', true); });
  }


  // ───────────── AI 提案：先试听改前/改后，由人决定是否另存 ─────────────
  var proposalAudio = null, proposalTimer = null, proposalPollTimer = null;
  var stopComparison = null;
  function silenceEditor() {
    state.previewSeq++; // 合成请求和 loadedmetadata 都可能晚到
    if (state.doc) stopAt(state.playT);
    auditionSeq++;
    auditionSources.forEach(function (source) { source.disconnect(); source.stop(); });
    auditionSources.clear();
  }
  function stopProposalAudio() {
    if (stopComparison) {
      stopComparison();
      stopComparison = null;
    }
    if (proposalTimer) clearTimeout(proposalTimer);
    proposalTimer = null;
    if (proposalAudio) {
      try { proposalAudio.close().catch(function () {}); } catch (e) {}
      proposalAudio = null;
    }
  }
  async function playProposalNotes(id, side) {
    stopProposalAudio();
    var request = new AbortController();
    stopComparison = function () { request.abort(); };
    stopComparison.sketch = true;
    var status = $('listenStatus');
    status.textContent = '正在核对原曲…';
    try {
      var response = await fetch('/api/proposals/audio', {
        method: 'POST', headers: {'Content-Type':'application/json'}, signal:request.signal,
        body: JSON.stringify({id:id, sketch:side})
      });
      var result = await response.json();
      if (request.signal.aborted) return;
      if (!response.ok || !result.ok) throw new Error(result.detail || result.error);
      var notes = result.notes;
      if (!notes.length) throw new Error('变化位置之后没有可试听的音符');
    } catch (e) {
      if (request.signal.aborted) return;
      stopProposalAudio();
      status.textContent = '简易试听失败：' + e.message;
      status.classList.add('listen-error');
      return;
    }
    stopComparison = null;
    var Ctx = window.AudioContext || window.webkitAudioContext;
    if (!Ctx) { hint('浏览器不支持 WebAudio 试听', true); return; }
    try { proposalAudio = new Ctx(); }
    catch (e) { hint('无法启动本地试听：' + e.message, true); return; }
    silenceEditor();
    if (proposalAudio.state === 'suspended') proposalAudio.resume().catch(function (e) {
      if (proposalAudio === ctx) { stopProposalAudio(); hint('简易试听失败：' + e.message, true); }
    });
    var ctx = proposalAudio, now = ctx.currentTime + 0.04, end = now;
    notes.slice(0, 256).forEach(function (n) {
      var o = ctx.createOscillator(), g = ctx.createGain();
      var at = now + Math.max(0, n[0]), dur = Math.max(0.04, Math.min(2.2, n[1]));
      var peak = Math.min(0.12, 0.012 + n[3] / 127 * 0.10);
      o.type = 'triangle'; o.frequency.value = 440 * Math.pow(2, (n[2] - 69) / 12);
      g.gain.setValueAtTime(0.0001, at);
      g.gain.linearRampToValueAtTime(peak, at + 0.008);
      g.gain.exponentialRampToValueAtTime(0.0001, at + dur);
      o.connect(g); g.connect(ctx.destination); o.start(at); o.stop(at + dur + 0.03);
      end = Math.max(end, at + dur + 0.08);
    });
    status.textContent = '正在简易试听 · ' + Math.min(notes.length, 256) + ' 个音符';
    status.classList.remove('listen-error');
    proposalTimer = setTimeout(function () {
      if (proposalAudio === ctx) { stopProposalAudio(); status.textContent = '简易试听完毕'; }
    }, Math.max(250, (end - now) * 1000 + 100));
  }
  // 播放中两路共用时钟，切换只改变增益。停止后重新校验源文件并获取音频。
  function addProposalComparison(root, p) {
    var panel = document.createElement('section');
    panel.className = 'proposal-card proposal-listen';
    panel.innerHTML =
      '<div class="proposal-head"><b>真实音源对比</b><span class="listen-font"></span></div>' +
      '<div class="listen-row">' +
        '<label>起始秒 <input id="listenStart" type="number" min="0" step="any" required></label>' +
        '<label>长度（秒） <input id="listenSeconds" type="number" min="2" max="30" step="any" value="8" required></label>' +
        '<button id="listenReset">回到建议位置</button>' +
      '</div>' +
      '<div class="listen-row">' +
        '<button id="listenBefore" aria-pressed="false">▶ A 改前</button>' +
        '<button id="listenAfter" aria-pressed="false">▶ B 改后</button>' +
        '<button id="listenStop">停止</button>' +
        '<label class="chk"><input id="listenLoop" type="checkbox">循环</label>' +
      '</div>' +
      '<span id="listenStatus" role="status">点击 A 或 B 生成选段，播放中可原位切换。</span>' +
      '<small>仅使用 MIDI 音源，不含额外混音和绑定采样。长度可选 2–30 秒。</small>';
    root.appendChild(panel);
    var start = $('listenStart'), seconds = $('listenSeconds'), loop = $('listenLoop');
    var status = $('listenStatus'), font = panel.querySelector('.listen-font');
    var buttons = [$('listenBefore'), $('listenAfter')];
    var suggested = Number.isFinite(p.listen_start) ? p.listen_start : 0;
    start.value = suggested;
    var sources = [], gains = [], side = 0;

    function message(text, error) {
      status.textContent = text;
      status.classList.toggle('listen-error', !!error);
    }
    function select(index) {
      side = index;
      buttons.forEach(function (btn, i) { btn.setAttribute('aria-pressed', String(i === side)); });
      if (!sources.length) return;
      var now = proposalAudio.currentTime;
      gains.forEach(function (gain, i) {
        gain.gain.setTargetAtTime(i === side ? 1 : 0, now, 0.003);
      });
      message('正在播放 ' + (side ? 'B 改后' : 'A 改前') + ' · ' + start.value + ' 秒起，共 ' + seconds.value + ' 秒');
    }
    function reset() {
      stopProposalAudio();
      font.textContent = '';
      message('选段已更改，点击 A 或 B 重新生成。');
    }
    start.oninput = seconds.oninput = reset;
    $('listenReset').onclick = function () { start.value = suggested; reset(); };
    $('listenStop').onclick = function () { stopProposalAudio(); message('已停止'); };
    loop.onchange = function () {
      sources.forEach(function (source) { source.loop = loop.checked; });
    };

    async function listen(index) {
      if (!start.checkValidity() || !seconds.checkValidity()) {
        message('起始秒不能小于 0，长度请填 2–30 秒。', true); return;
      }
      if (stopComparison && !stopComparison.sketch) { select(index); return; }
      stopProposalAudio();
      font.textContent = '';
      silenceEditor();
      var request = new AbortController();
      stopComparison = function () {
        request.abort();
        sources.forEach(function (source) { source.onended = null; source.disconnect(); });
        sources = []; gains = [];
        buttons.forEach(function (btn) { btn.setAttribute('aria-pressed', 'false'); });
        message('已停止');
      };
      select(index);
      try {
        var Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) throw new Error('浏览器不支持 WebAudio');
        var ctx = proposalAudio = new Ctx();
        if (ctx.state === 'suspended') await ctx.resume();
        if (request.signal.aborted) return;
        message('正在生成改前和改后两段音频…');
        var response = await fetch('/api/proposals/audio', {
          method: 'POST', headers: {'Content-Type':'application/json'}, signal: request.signal,
          body: JSON.stringify({id:p.id, start:start.valueAsNumber, seconds:seconds.valueAsNumber})
        });
        var result = await response.json();
        if (request.signal.aborted) return;
        if (!response.ok || !result.ok) throw new Error(result.detail || result.error || '音源不可用');
        var pair = await Promise.all([result.before, result.after].map(function (data) {
          var binary = atob(data), bytes = new Uint8Array(binary.length);
          for (var i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
          return ctx.decodeAudioData(bytes.buffer);
        }));
        if (request.signal.aborted) return;
        if (pair[0].length !== pair[1].length) throw new Error('返回的两段音频长度不一致');
        font.textContent = result.soundfont;
        pair.forEach(function (buffer, i) {
          var src = ctx.createBufferSource(), gain = ctx.createGain();
          src.buffer = buffer; src.loop = loop.checked;
          gain.gain.value = i === side ? 1 : 0;
          src.connect(gain); gain.connect(ctx.destination);
          sources.push(src); gains.push(gain);
        });
        sources[0].onended = function () {
          if (!request.signal.aborted) { stopProposalAudio(); message('选段播放完毕'); }
        };
        var when = ctx.currentTime + 0.03;
        sources.forEach(function (src) { src.start(when); });
        select(side);
      } catch (e) {
        if (request.signal.aborted) return;
        stopProposalAudio();
        message('真实音源试听失败：' + e.message, true);
      }
    }
    buttons.forEach(function (btn, i) { btn.onclick = function () { listen(i); }; });
  }

  function proposalNoteList(section, notes) {
    if (!notes.length) {
      var empty = document.createElement('small'); empty.className = 'proposal-muted';
      empty.textContent = '（此试听片段无音符）'; section.appendChild(empty); return;
    }
    notes.slice(0, 32).forEach(function (n) {
      var row = document.createElement('div'); row.className = 'proposal-note';
      row.textContent = fmtTime(n[0]) + '  ' + noteName(n[2]) + '  ×' + n[1].toFixed(2) + 's  力度 ' + n[3];
      section.appendChild(row);
    });
    if (notes.length > 32) {
      var more = document.createElement('small'); more.textContent = '另有 ' + (notes.length - 32) + ' 个音符';
      section.appendChild(more);
    }
  }
  function proposalChanges(counts) {
    var changes = [];
    [['added', '新增音符'], ['updated', '调整音符'], ['deleted', '移除音符'],
     ['track_edits', '轨道设置'], ['cc_tracks', '控制曲线涉及轨道'], ['meta_events', '乐曲设置']]
      .forEach(function (item) {
        if (counts[item[0]]) changes.push(item[1] + ' ' + counts[item[0]]);
      });
    return changes.join(' · ') || '请查看提案详情';
  }

  function showProposal(id) {
    var requestId = ++proposalDialogSeq;
    fetch('/api/proposals?id=' + encodeURIComponent(id)).then(function (r) { return r.json(); })
      .then(function (res) {
        if (requestId !== proposalDialogSeq) return;
        if (!res.proposal) { hint(res.detail || res.error || '读取提案失败', true); return; }
        var p = res.proposal;
        if (p.status !== 'pending') { showProposals(); return; }
        if (state.rec) { hint('请先结束录音再试听提案', true); return; }
        openDlg('试听后决定', '<div id="proposalDetail"></div>', [
          {label:'拒绝', on:function () { decideProposal(p.id, 'reject'); }},
          {label:'接受并另存 MIDI', cls:'primary', on:function () { decideProposal(p.id, 'accept'); }}
        ]);
        var root = $('proposalDetail');
        var head = document.createElement('div'); head.className = 'proposal-card';
        var title = document.createElement('div'); title.className = 'proposal-head';
        var strong = document.createElement('b'); strong.textContent = p.title + ' · AI 提案';
        var status = document.createElement('small'); status.textContent = '待审核'; status.title = p.base;
        title.appendChild(strong); title.appendChild(status); head.appendChild(title);
        var summary = document.createElement('p'); summary.textContent = p.summary; head.appendChild(summary);
        var counts = document.createElement('small');
        counts.textContent = proposalChanges(p.counts);
        head.appendChild(counts); root.appendChild(head);
        addProposalComparison(root, p);
        var tc = (p.preview && p.preview.track_changes) || [];
        if (tc.length) {
          var tbox = document.createElement('div'); tbox.className = 'proposal-tracks';
          var th = document.createElement('h3'); th.textContent = '轨道变更'; tbox.appendChild(th);
          tc.forEach(function (t) {
            var row = document.createElement('div'); row.className = 'proposal-note';
            var bits = Object.keys(t.changes).map(function (k) {
              var label = {program:'乐器编号', volume:'音量', pan:'声像', channel:'通道', name:'名称'}[k] || k;
              return label + ' ' + t.changes[k][0] + ' → ' + t.changes[k][1];
            });
            row.textContent = '轨 ' + t.index + ' · ' + bits.join(' · ');
            tbox.appendChild(row);
          });
          root.appendChild(tbox);
        }
        var cc = (p.preview && p.preview.cc_changes) || [];
        if (cc.length) {
          var cbox = document.createElement('div'); cbox.className = 'proposal-tracks';
          var ch = document.createElement('h3'); ch.textContent = '控制曲线'; cbox.appendChild(ch);
          cc.forEach(function (c) {
            var row = document.createElement('div'); row.className = 'proposal-note';
            row.textContent = '轨 ' + c.track + ' · CC ' + c.controller + ' · ' +
                             c.before_points + ' → ' + c.after_points + ' 个点';
            cbox.appendChild(row);
          });
          root.appendChild(cbox);
        }
        var meta = (p.preview && p.preview.meta_changes) || {};
        var metaKeys = Object.keys(meta);
        if (metaKeys.length) {
          var mbox = document.createElement('div'); mbox.className = 'proposal-tracks';
          var mh = document.createElement('h3'); mh.textContent = '元信息变更'; mbox.appendChild(mh);
          metaKeys.forEach(function (k) {
            var row = document.createElement('div'); row.className = 'proposal-note';
            var m = meta[k];
            row.textContent = (m.before_bpm != null)
              ? (k + ': ' + m.before_bpm + ' → ' + m.after_bpm + ' BPM')
              : (k + ': ' + m.before + ' → ' + m.after);
            mbox.appendChild(row);
          });
          root.appendChild(mbox);
        }
        var hasNotes = ((p.preview && p.preview.before) || []).length ||
                       ((p.preview && p.preview.after) || []).length;
        if (hasNotes) {
          var d = document.createElement('div'); d.className = 'proposal-diff';
          [['改前', p.preview.before], ['改后', p.preview.after]].forEach(function (entry) {
            var section = document.createElement('section');
            var h = document.createElement('h3'); h.textContent = '简易试听 · ' + entry[0]; section.appendChild(h);
            var play = document.createElement('button'); play.textContent = '▶ 简易播放' + entry[0]; play.disabled = !entry[1].length;
            play.onclick = function () { playProposalNotes(p.id, entry[0] === '改前' ? 'before' : 'after'); }; section.appendChild(play);
            proposalNoteList(section, entry[1]); d.appendChild(section);
          });
          root.appendChild(d);
        } else {
          var sketch = document.createElement('button');
          sketch.id = 'listenMelody';
          sketch.textContent = '▶ 简易试听 · 听旋律';
          sketch.onclick = function () { playProposalNotes(p.id, 'melody'); };
          root.appendChild(sketch);
          var explanation = document.createElement('p');
          explanation.className = 'proposal-muted';
          explanation.textContent = '改前和改后音符相同。简易试听只供定位，无法还原乐器、音量和控制器变化。';
          root.appendChild(explanation);
        }
        var note = document.createElement('p'); note.className = 'proposal-warning';
        note.textContent = (hasNotes ? '简易试听只播放变更附近的音符，选段设置仅用于真实音源对比。' : '') +
          '接受后另存完整 MIDI，原曲和当前编辑内容不变。';
        root.appendChild(note);
      }).catch(function (e) { if (requestId === proposalDialogSeq) hint('读取提案失败：' + e.message, true); });
  }
  function showProposals() {
    var requestId = ++proposalDialogSeq;
    fetch('/api/proposals').then(function (r) { return r.json(); }).then(function (res) {
      if (requestId !== proposalDialogSeq) return;
      if (!res.ok) { hint('提案队列不可用', true); return; }
      var pending = (res.proposals || []).filter(function (p) { return p.status === 'pending'; });
      var finished = (res.proposals || []).filter(function (p) {
        return p.status === 'accepted' || p.status === 'rejected';
      });
      openDlg('AI 提案 · 由你决定', '<div id="proposalList" class="proposal-list"></div>');
      var root = $('proposalList');
      if (!pending.length) {
        var empty = document.createElement('p'); empty.className = 'proposal-muted';
        empty.textContent = '没有待审核提案。你可以让 AI 提出改法，再在这里试听并选择是否另存。'; root.appendChild(empty);
      }
      pending.concat(finished).forEach(function (p) {
        if (p === finished[0]) {
          var heading = document.createElement('h3'); heading.textContent = '近期审核记录'; root.appendChild(heading);
        }
        var card = document.createElement('article'); card.className = 'proposal-card';
        var head = document.createElement('div'); head.className = 'proposal-head';
        var title = document.createElement('b'); title.textContent = p.title;
        var stateText = document.createElement('small');
        stateText.textContent = p.status === 'accepted' ? '已接受' : (p.status === 'rejected' ? '已拒绝' : '待审核');
        stateText.className = 'proposal-' + p.status;
        head.appendChild(title); head.appendChild(stateText); card.appendChild(head);
        var summary = document.createElement('p'); summary.textContent = p.summary; card.appendChild(summary);
        var counts = document.createElement('small');
        counts.textContent = proposalChanges(p.counts);
        card.appendChild(counts);
        root.appendChild(card);
        if (p.status !== 'pending') {
          if (p.piece_id) {
            var saved = document.createElement('small'); saved.textContent = '另存版本 · ' + p.piece_id;
            card.appendChild(saved);
          }
          return;
        }
        var actions = document.createElement('div'); actions.className = 'proposal-actions';
        var inspect = document.createElement('button'); inspect.textContent = '试听 / 查看';
        inspect.onclick = function () { showProposal(p.id); };
        actions.appendChild(inspect); card.appendChild(actions);
      });
    }).catch(function () { if (requestId === proposalDialogSeq) hint('提案队列连接失败', true); });
  }
  function decideProposal(id, decision) {
    stopProposalAudio();
    var requestId = proposalDialogSeq;
    var controls = $('dlg').querySelectorAll('#dlgActions button, #proposalDetail button, #proposalDetail input');
    var enabled = Array.from(controls).filter(function (el) { return !el.disabled; });
    enabled.forEach(function (el) { el.disabled = true; });
    $('listenStatus').classList.remove('listen-error');
    $('listenStatus').textContent = '正在保存决定…';
    fetch('/api/proposals/decision', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({id:id, decision:decision})
    }).then(function (r) { return r.json().then(function (v) { return {ok:r.ok, status:r.status, value:v}; }); })
      .then(function (result) {
        if (!result.ok || !result.value.ok) throw new Error(result.value.detail || result.value.error || '提案未能处理');
        if (requestId === proposalDialogSeq) closeDlg();
        if (decision === 'accept') {
          loadPieces(state.doc && state.doc.id).then(function () {
            hint('已接受并另存 AI 版本；当前编辑器保持不变以保护你的草稿，请从曲目列表打开新版本');
          }).catch(function () { hint('已另存，但曲目列表刷新失败，请稍后重新打开曲库', true); });
        } else hint('已拒绝提案，原曲未变');
        pollProposalCount();
      }).catch(function (e) {
        if (requestId === proposalDialogSeq) {
          enabled.forEach(function (el) { el.disabled = false; });
          $('listenStatus').classList.add('listen-error');
          $('listenStatus').textContent = '处理提案失败：' + e.message;
        } else hint('处理提案失败：' + e.message, true);
      });
  }
  function pollProposalCount() {
    fetch('/api/proposals').then(function (r) { return r.json(); }).then(function (res) {
      var n = (res.proposals || []).filter(function (p) { return p.status === 'pending'; }).length;
      $('proposalCount').textContent = n;
      $('btnProposals').title = n ? n + ' 个 AI 提案等你试听和决定' : '没有待审核提案，点击查看近期审核记录';
    }).catch(function () { $('proposalCount').textContent = '…'; });
  }
  function startProposalPoll() {
    pollProposalCount();
    if (proposalPollTimer) clearInterval(proposalPollTimer);
    proposalPollTimer = setInterval(pollProposalCount, 4000);
  }


  function mixQuery() {
    var gains = [], mute = [];
    allTracks().forEach(function (t) {
      gains.push(t.index + ':' + Math.round(t.volume) + ':' + Math.round(t.pan));
      if (state.muted[trackKey(t)]) mute.push(t.index);
    });
    var q = '&gains=' + encodeURIComponent(gains.join(','));
    if (mute.length) q += '&mute=' + mute.join(',');
    if (state.solo !== null) {
      var st = findTrackByKey(state.solo);
      if (st) q += '&solo=' + st.index;
    }
    return q;
  }

  function openMixer() {
    var rows = allTracks().map(function (t) {
      var k = trackKey(t);
      return '<tr data-k="' + k + '">' +
        '<td><span class="sw" style="background:' + t.color + '"></span>' +
        esc(t.name || ('轨道 ' + (t.index + 1))) + '</td>' +
        '<td class="nm">' + esc(t.is_drum ? 'Drums' : t.instrument) + '</td>' +
        '<td><input type="range" min="0" max="127" value="' + t.volume +
        '" data-f="volume"></td><td class="vv">' + t.volume + '</td>' +
        '<td><input type="range" min="0" max="127" value="' + t.pan +
        '" data-f="pan"></td><td class="pv">' + t.pan + '</td>' +
        '<td><input type="checkbox" data-f="mute"' +
        (state.muted[k] ? ' checked' : '') + '></td>' +
        '<td><input type="radio" name="soloTK" data-f="solo"' +
        (state.solo === k ? ' checked' : '') + '></td></tr>';
    }).join('');
    openDlg('混音台 · 音量/声像/静音/独奏',
      '<p class="helptip">音量与声像写回 MIDI 的 CC7/CC10；静音/独奏只影响显示、导出与试听混音。</p>' +
      '<table class="dlgtbl"><thead><tr><th>轨道</th><th>音色</th><th>音量</th><th></th>' +
      '<th>声像</th><th></th><th>静音</th><th>独奏</th></tr></thead><tbody id="mixBody">' +
      rows + '</tbody></table>',
      [
        { label: '按当前混音试听', cls: 'primary', on: function () { closeDlg(); quickPreview(mixQuery()); } },
        { label: '保存混音设置', on: saveMixSettings },
        { label: '导出混缩 WAV', on: function () { closeDlg(); exportMixdown(); } },
        { label: '分轨导出…', on: function () { closeDlg(); openStems(); } },
        { label: '取消独奏', on: function () { state.solo = null; buildTracks(); drawAll(); openMixer(); } },
      ]);
    $('mixBody').addEventListener('input', function (ev) {
      var tr = ev.target.closest('tr');
      if (!tr) return;
      var t = findTrackByKey(tr.dataset.k);
      if (!t) return;
      var f = ev.target.dataset.f;
      if (f === 'volume' || f === 'pan') {
        t[f] = +ev.target.value;
        tr.querySelector(f === 'volume' ? '.vv' : '.pv').textContent = ev.target.value;
        markDirty();
      }
    });
    $('mixBody').addEventListener('change', function (ev) {
      var tr = ev.target.closest('tr');
      if (!tr) return;
      var k = tr.dataset.k, f = ev.target.dataset.f;
      if (f === 'mute') { state.muted[k] = ev.target.checked; buildTracks(); drawAll(); }
      if (f === 'solo') {
        state.solo = ev.target.checked ? k : null;
        buildTracks(); drawAll();
      }
    });
  }

  function exportMixdown() {
    if (!state.doc) return;
    hint('按当前混音渲染混缩 WAV…（每轨要渲一遍，可能要几十秒）');
    window.location = '/api/mixdown?id=' + encodeURIComponent(state.doc.id) + mixQuery();
  }

  function saveMixSettings() {
    var settings = { muted: state.muted, solo: state.solo, hidden: state.hidden,
                     filterProgram: state.filterProgram };
    fetch('/api/project', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: state.doc.id, settings: settings })
    }).then(function (r) { return r.json(); }).then(function (res) {
      hint(res.ok ? '混音设置已存进工程文件' : '保存失败', !res.ok);
    }).catch(function (e) { hint('保存失败：' + e.message, true); });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"]/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
    });
  }

  // ───────────── 时间 / 调性 ─────────────
  var _metaDraft = null;
  function openMeta() {
    var d = state.doc;
    if (!d) return;
    _metaDraft = {
      tempo: (d.tempo_map || []).map(function (p) { return { tick: p[0], bpm: p[1] }; }),
      time_signatures: (d.time_signatures || []).map(function (s) {
        return { tick: s[3] || Math.round(secToTick(s[0])), num: s[1], den: s[2] };
      }),
      markers: (d.markers || []).map(function (m) {
        return { tick: Math.round(secToTick(m[0])), text: m[1] };
      }),
    };
    renderMeta();
  }
  function renderMeta() {
    if (!_metaDraft) return;
    var m = _metaDraft;
    function row(kind, i, cells) {
      return '<tr data-kind="' + kind + '" data-i="' + i + '">' + cells +
        '<td><button data-del="1">删</button></td></tr>';
    }
    var LIMIT = 300;
    var tempoRows = m.tempo.slice(0, LIMIT).map(function (e, i) {
      return row('tempo', i, '<td><input type="number" data-f="tick" value="' + e.tick + '"></td>' +
        '<td><input type="number" step="0.1" data-f="bpm" value="' + e.bpm + '"></td>');
    }).join('');
    if (m.tempo.length > LIMIT) {
      tempoRows += '<tr><td colspan="3">… 共 ' + m.tempo.length +
        ' 条 tempo，只显示前 ' + LIMIT + ' 条；应用时会写回全部</td></tr>';
    }
    var tempo = tempoRows || '<tr><td colspan="3">（没有 tempo 事件，默认 120）</td></tr>';
    var sigs = m.time_signatures.map(function (e, i) {
      return row('sig', i, '<td><input type="number" data-f="tick" value="' + e.tick + '"></td>' +
        '<td><input type="number" min="1" max="32" data-f="num" value="' + e.num + '"></td>' +
        '<td><input type="number" min="1" max="32" data-f="den" value="' + e.den + '"></td>');
    }).join('') || '<tr><td colspan="4">（没有拍号事件，默认 4/4）</td></tr>';
    var marks = m.markers.map(function (e, i) {
      return row('marker', i, '<td><input type="number" data-f="tick" value="' + e.tick + '"></td>' +
        '<td><input type="text" data-f="text" value="' + esc(e.text) + '"></td>');
    }).join('') || '<tr><td colspan="3">（没有标记）</td></tr>';
    openDlg('时间与调性',
      '<h3 style="margin:12px 0 4px;font-size:12px;color:var(--sub)">Tempo（tick / BPM）</h3>' +
      '<table class="dlgtbl"><thead><tr><th>tick</th><th>BPM</th><th></th></tr></thead><tbody id="mTempo">' + tempo + '</tbody></table>' +
      '<div class="dlgrow"><button id="addTempo">在播放头加 tempo</button></div>' +
      '<h3 style="margin:12px 0 4px;font-size:12px;color:var(--sub)">拍号（tick / 分子 / 分母）</h3>' +
      '<table class="dlgtbl"><thead><tr><th>tick</th><th>分子</th><th>分母</th><th></th></tr></thead><tbody id="mSig">' + sigs + '</tbody></table>' +
      '<div class="dlgrow"><button id="addSig">在播放头加拍号</button></div>' +
      '<h3 style="margin:12px 0 4px;font-size:12px;color:var(--sub)">标记（tick / 文字）</h3>' +
      '<table class="dlgtbl"><thead><tr><th>tick</th><th>文字</th><th></th></tr></thead><tbody id="mMark">' + marks + '</tbody></table>' +
      '<div class="dlgrow"><button id="addMark">在播放头加标记</button></div>',
      [
        { label: '应用并另存', cls: 'primary', on: applyMeta },
        { label: '取消', on: closeDlg },
      ]);
    $('dlgBody').addEventListener('input', onMetaInput);
    $('dlgBody').addEventListener('click', onMetaClick);
  }
  function onMetaInput(ev) {
    if (!_metaDraft) return;
    var tr = ev.target.closest('tr');
    if (!tr || !tr.dataset.kind || !ev.target.dataset.f) return;
    var kind = tr.dataset.kind, i = +tr.dataset.i, f = ev.target.dataset.f;
    var list = kind === 'tempo' ? _metaDraft.tempo
      : kind === 'sig' ? _metaDraft.time_signatures : _metaDraft.markers;
    if (!list[i]) return;
    list[i][f] = (f === 'text') ? ev.target.value
      : (f === 'bpm' ? +ev.target.value : parseInt(ev.target.value, 10) || 0);
  }
  function onMetaClick(ev) {
    if (!_metaDraft) return;
    var b = ev.target.closest('button');
    if (!b) return;
    // 这个监听挂在复用的 #dlgBody 上：别把别的对话框的按钮当成本对话框的
    var tr = ev.target.closest('tr');
    var metaRow = !!(tr && tr.dataset.kind);
    var isAdd = b.id === 'addTempo' || b.id === 'addSig' || b.id === 'addMark';
    if (!isAdd && !(b.dataset.del && metaRow)) return;
    var at = Math.max(0, Math.round(snapTick(secToTick(state.playT))));
    if (b.id === 'addTempo') { _metaDraft.tempo.push({ tick: at, bpm: 120 }); renderMeta(); return; }
    if (b.id === 'addSig') { _metaDraft.time_signatures.push({ tick: at, num: 4, den: 4 }); renderMeta(); return; }
    if (b.id === 'addMark') { _metaDraft.markers.push({ tick: at, text: 'mark' }); renderMeta(); return; }
    if (!b.dataset.del || !metaRow) return;
    var kind = tr.dataset.kind, i = +tr.dataset.i;
    var list = kind === 'tempo' ? _metaDraft.tempo
      : kind === 'sig' ? _metaDraft.time_signatures : _metaDraft.markers;
    list.splice(i, 1);
    renderMeta();
  }
  function applyMeta() {
    var m = _metaDraft;
    // 一并保存当前所有未保存改动：音符 / CC / 轨道设置 / meta
    var patch = collectPatch();
    patch.meta_edits = {
      tempo: m.tempo.map(function (e) { return { tick: e.tick, bpm: e.bpm }; }),
      time_signatures: m.time_signatures.map(function (e) {
        return { tick: e.tick, numerator: e.num, denominator: e.den };
      }),
      markers: m.markers.map(function (e) { return { tick: e.tick, text: e.text }; }),
    };
    closeDlg();
    hint('写入 tempo/拍号/标记 …');
    fetch('/api/patch', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ piece: state.doc.id, patch: patch })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (res.error) { hint('写入失败：' + (res.detail || res.error), true); return; }
      var msg = '已写入 ' + res.meta_events + ' 个 meta 事件（连同 ' +
                (res.updated + res.added + res.deleted) + ' 处音符改动 / ' +
                res.cc_tracks + ' 条 CC 轨）并另存：' + res.path;
      return loadPieces(res.piece_id)
        .then(function () { return selectPiece(res.piece_id); })
        .then(function () { hint(msg + ' ⛔ 原文件未动'); });
    }).catch(function (e) { hint('写入失败：' + e.message, true); });
  }

  // ───────────── 分轨导出 ─────────────
  function openStems() {
    openDlg('分轨导出', '<p class="helptip">按当前静音/独奏/音量，把每轨各渲一遍 WAV，再混一版。</p>' +
      '<div id="stemList" class="dlglist">渲染中…（每轨要几秒）</div>', []);
    var url = '/api/stems?id=' + encodeURIComponent(state.doc.id) + mixQuery();
    fetch(url).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) {
        $('stemList').textContent = '失败：' + (res.detail || res.error);
        return;
      }
      var list = $('stemList');
      list.innerHTML = '';
      function addRow(label, url) {
        var row = document.createElement('div'); row.className = 'stemrow';
        var name = document.createElement('span'); name.textContent = label;
        row.appendChild(name);
        var audio = document.createElement('audio'); audio.controls = true;
        audio.src = url; row.appendChild(audio);
        var link = document.createElement('a'); link.href = url; link.download = '';
        link.textContent = '下载'; row.appendChild(link);
        list.appendChild(row);
      }
      if (res.mix_url) addRow('混缩', res.mix_url);
      res.stems.forEach(function (s) { addRow(s.name, s.url); });
    }).catch(function (e) { $('stemList').textContent = '失败：' + e.message; });
  }

  // ───────────── 版本历史 ─────────────
  function openVersions() {
    openDlg('版本历史', '<div id="verList" class="dlglist">读取中…</div>', []);
    fetch('/api/history?id=' + encodeURIComponent(state.doc.id))
      .then(function (r) { return r.json(); }).then(function (res) {
        if (!res.versions || !res.versions.length) {
          $('verList').textContent = '这份曲子还没有另存版本。';
          return;
        }
        var list = $('verList');
        list.innerHTML = '';
        res.versions.slice().reverse().forEach(function (v) {
          var dt = new Date(v.at * 1000);
          var c = v.counts || {};
          var row = document.createElement('div');
          var span = document.createElement('span'); span.className = 't';
          span.textContent = dt.toLocaleString() + ' · 改' + (c.updated || 0) +
            ' 增' + (c.added || 0) + ' 删' + (c.deleted || 0) +
            (c.cc_tracks ? ' cc' + c.cc_tracks : '') +
            (c.meta_events ? ' meta' + c.meta_events : '');
          var button = document.createElement('button');
          button.dataset.open = v.piece_id; button.textContent = '打开';
          row.appendChild(span); row.appendChild(button); list.appendChild(row);
        });
        $('verList').addEventListener('click', function (ev) {
          var b = ev.target.closest('button[data-open]');
          if (!b) return;
          closeDlg();
          selectPiece(b.dataset.open).then(function () {
            hint('已打开版本 ' + b.dataset.open);
          });
        });
      }).catch(function (e) { $('verList').textContent = '失败：' + e.message; });
  }


  // ───────────── 鼓格编辑器 ─────────────
  function openDrumGrid() {
    var d = state.doc;
    if (!d) return;
    var track = null;
    visibleTracks().forEach(function (t) { if (!track && t.is_drum) track = t; });
    if (!track) allTracks().forEach(function (t) { if (!track && t.is_drum) track = t; });
    if (!track) { hint('这份 MIDI 里没有鼓轨（channel 9）', true); return; }
    var stepTicks = Math.max(1, Math.round((state.tpb || 480) / 4));
    var startTick, endTick;
    if (state.loopOn && state.loop) {
      startTick = Math.round(secToTick(state.loop.a));
      endTick = Math.round(secToTick(state.loop.b));
    } else {
      var tick = Math.round(secToTick(state.playT));
      var bar = barTicksAt(tick);
      startTick = Math.floor(tick / bar) * bar;
      endTick = startTick + bar * 2;
    }
    var steps = Math.max(1, Math.min(64, Math.round((endTick - startTick) / stepTicks)));
    var pitches = {};
    track.notes.forEach(function (n) {
      if (n[5] >= startTick && n[5] < endTick) pitches[n[2]] = 1;
    });
    [36, 38, 42, 46, 49, 51, 39, 45].forEach(function (p) { pitches[p] = 1; });
    var rows = Object.keys(pitches).map(Number).sort(function (a, b) { return b - a; });
    var names = window.DRUM_NAMES || {};
    function stepKey(i) { return startTick + i * stepTicks; }

    function render() {
      var head = '<tr><th></th>';
      for (var i = 0; i < steps; i++) {
        head += '<th class="' + ((i % 4 === 0) ? 'beat' : '') + '">' +
          (i % 4 === 0 ? (i / 4 + 1) : '·') + '</th>';
      }
      head += '</tr>';
      var body = rows.map(function (p) {
        var cells = '<tr data-p="' + p + '"><td class="nm">' +
          esc(names[p] || ('Drum ' + p)) + '</td>';
        for (var i = 0; i < steps; i++) {
          var tk = stepKey(i);
          var on = track.notes.some(function (n) {
            return n[2] === p && n[5] >= tk && n[5] < tk + stepTicks;
          });
          cells += '<td><button class="step' + (on ? ' on' : '') +
            '" data-p="' + p + '" data-t="' + tk + '"></button></td>';
        }
        return cells + '</tr>';
      }).join('');
      openDlg('鼓格 · ' + (track.name || 'Drums') + '（16 分音符，2 小节/循环区）',
        '<div style="overflow:auto"><table class="drumtbl"><thead>' + head +
        '</thead><tbody id="drumBody">' + body + '</tbody></table></div>' +
        '<p class="helptip">点格子开/关；左起第 1 格是 tick ' + startTick +
        '。改完点「关闭」再「另存 MIDI」。</p>',
        [{ label: '清空本区', on: clearRange }, { label: '关闭', cls: 'primary', on: closeDlg }]);
      $('drumBody').addEventListener('click', function (ev) {
        var b = ev.target.closest('button.step');
        if (!b) return;
        var p = +b.dataset.p, tk = +b.dataset.t;
        pushUndo();
        var idx = -1;
        track.notes.forEach(function (n, i) {
          if (n[2] === p && n[5] >= tk && n[5] < tk + stepTicks) idx = i;
        });
        if (idx >= 0) {
          track.notes.splice(idx, 1);
        } else {
          track.notes.push([tickToSec(tk),
                            Math.max(0.005, tickToSec(tk + stepTicks) - tickToSec(tk)),
                            p, 100, 'new:' + (++state.newSeq), tk, stepTicks]);
        }
        markDirty(); drawAll();
        render();
      });
    }

    function clearRange() {
      pushUndo();
      track.notes = track.notes.filter(function (n) {
        return !(n[5] >= startTick && n[5] < endTick);
      });
      markDirty(); drawAll();
      render();
    }

    render();
  }

  // ───────────── 简易实时试听（WebAudio，不依赖音源） ─────────────
  function rtNote(n, at) {
    if (!_actx) return;
    var ts = state.trackSamples[String(n.track)];
    if (ts && ts.url) {
      var key = trackSampleKey(ts), buf = _trackBufs[key];
      if (buf) {
        var src = _actx.createBufferSource(), g = _actx.createGain();
        var root = ts.root_pitch == null ? 60 : ts.root_pitch;
        var rate = Math.pow(2, ((n.pitch - root) + (ts.pitch_shift_semitones || 0)) / 12);
        src.buffer = buf;
        src.playbackRate.value = rate;
        src.loop = !!ts.loop;
        var dur = Math.max(0.05, Math.min(Math.min(4, n.dur), buf.duration / rate));
        var peak = Math.min(0.13, 0.015 + (n.vel / 127) * 0.12) * (ts.gain == null ? 1 : ts.gain);
        g.gain.setValueAtTime(0.0001, at);
        g.gain.linearRampToValueAtTime(peak, at + 0.008);
        g.gain.exponentialRampToValueAtTime(0.0001, at + dur);
        src.connect(g); g.connect(_actx.destination);
        src.start(at, Math.max(0, ts.offset_sec || 0));
        if (!src.loop) src.stop(at + dur + 0.05);
        state.rtOsc.push(src);
        return;
      }
    }
    var o = _actx.createOscillator(), g = _actx.createGain();
    o.type = 'triangle';
    o.frequency.value = 440 * Math.pow(2, (n.pitch - 69) / 12);
    var peak = Math.min(0.13, 0.015 + (n.vel / 127) * 0.12);
    var dur = Math.max(0.05, Math.min(2.2, n.dur));
    g.gain.setValueAtTime(0.0001, at);
    g.gain.linearRampToValueAtTime(peak, at + 0.008);
    g.gain.exponentialRampToValueAtTime(0.0001, at + dur);
    o.connect(g); g.connect(_actx.destination);
    o.start(at); o.stop(at + dur + 0.05);
    state.rtOsc.push(o);
    if (state.rtOsc.length > 300) state.rtOsc.splice(0, 150);
  }
  function rtSchedule() {
    if (!_actx) return;
    var list = state.rtNotes || [];
    var horizon = state.playT + 0.12;
    while (state.rtIndex < list.length && list[state.rtIndex].start <= horizon) {
      var n = list[state.rtIndex++];
      if (n.start < state.playT - 0.08) continue;
      rtNote(n, _actx.currentTime + Math.max(0, n.start - state.playT));
    }
  }
  function startRealtime() {
    if (!state.doc) return;
    try {
      _actx = _actx || new (window.AudioContext || window.webkitAudioContext)();
      if (_actx.state === 'suspended') _actx.resume();
    } catch (e) { hint('这台机器没有 WebAudio', true); return; }
    var list = [];
    allTracks().forEach(function (t) {
      if (!isAudible(t)) return;
      t.notes.forEach(function (n) {
        list.push({ start: n[0], pitch: n[2], vel: n[3], dur: n[1], track: t.index });
      });
    });
    list.sort(function (a, b) { return a.start - b.start; });
    state.rtNotes = list;
    state.rtIndex = 0;
    state.rtOsc = [];
    state.rtPlaying = true;
    state._rtLast = performance.now();
    audio.pause();
    $('btnPlay').textContent = '⏸ 暂停';
    hint('实时试听（简易三角波音源，不是成品音色）');
  }
  function stopRealtime() {
    state.rtPlaying = false;
    (state.rtOsc || []).forEach(function (o) { try { o.stop(); } catch (e) {} });
    state.rtOsc = [];
    state.rtNotes = [];
    state.rtIndex = 0;
  }


  // ───────────── 乐谱视图 ─────────────
  function fetchNotation() {
    if (!state.doc) return;
    var tr = visibleTracks()[0];
    var body = { piece: state.doc.id };
    if (tr) body.track = tr.index;
    fetch('/api/notation', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (r) { return r.json(); }).then(function (res) {
      state.notation = res;
      drawKeys();
      drawAll();
      if (res.ok) {
        var st = res.staves || [];
        var bars = st.length ? st[0].measures.length : 0;
        hint('乐谱：' + st.length + ' 个谱表 · ' + bars + ' 小节 · ' + res.note_count + ' 音符');
      }
    }).catch(function (e) { hint('乐谱载入失败：' + e.message, true); });
  }

  function drawScore() {
    var d = state.doc;
    if (!d) return;
    var W = state.viewW, H = state.viewH;
    rctx.clearRect(0, 0, W, H);
    rctx.fillStyle = '#0a0f18';
    rctx.fillRect(0, 0, W, H);
    var lay = state.notation;
    if (!lay || !lay.ok) {
      rctx.fillStyle = '#5a6b85';
      rctx.font = '12px ui-monospace, monospace';
      rctx.fillText(lay ? '乐谱不可用：' + (lay.detail || '') : '载入乐谱…', 20, 30);
      return;
    }
    var staves = lay.staves || [];
    if (!staves.length) { return; }
    var gap = Math.max(4, Math.min(10, H / 78));
    var lineGap = gap * 2;
    var bases = staves.length === 2
      ? [Math.round(H * 0.30) + 4 * lineGap, Math.round(H * 0.72) + 4 * lineGap]
      : [Math.round(H * 0.45) + 4 * lineGap];

    staves.forEach(function (staff, si) {
      var baseY = bases[si] || bases[0];
      // 五线
      rctx.strokeStyle = '#4a5a72';
      rctx.lineWidth = 1;
      for (var i = 0; i < 5; i++) {
        var y = baseY - i * lineGap;
        rctx.beginPath(); rctx.moveTo(0, y + .5); rctx.lineTo(W, y + .5); rctx.stroke();
      }
      rctx.fillStyle = '#7d8ca6';
      rctx.font = Math.round(gap * 2) + 'px ui-monospace, monospace';
      rctx.fillText(staff.clef === 'treble' ? 'G 高音' : 'F 低音', 4, baseY - 4 * gap);

      // 小节线 + 小节号（只在上谱画号）
      rctx.strokeStyle = '#2b3648';
      staff.measures.forEach(function (m, idx) {
        var x = tickToSec(m.start_tick) * state.pps;
        if (x > W) return;
        rctx.beginPath(); rctx.moveTo(x + .5, baseY - 4 * lineGap);
        rctx.lineTo(x + .5, baseY); rctx.stroke();
        if (si === 0 && idx % 2 === 0) {
          rctx.fillStyle = '#40506a';
          rctx.fillText(String(idx + 1), x + 3, baseY - 4 * lineGap - 4);
        }
      });

      // 音符
      staff.notes.forEach(function (n) {
        var m = staff.measures[n.measure];
        if (!m) return;
        var x = tickToSec(m.start_tick + n.x_beats * state.tpb) * state.pps;
        var y = baseY - n.step * gap;
        ledger_lines_js(n.step).forEach(function (s) {
          var ly = baseY - s * gap;
          rctx.strokeStyle = '#4a5a72';
          rctx.beginPath(); rctx.moveTo(x - gap, ly + .5); rctx.lineTo(x + gap, ly + .5);
          rctx.stroke();
        });
        rctx.fillStyle = '#dfe6f2';
        rctx.beginPath();
        rctx.ellipse(x, y, Math.max(2.2, gap * 0.6), Math.max(1.8, gap * 0.42),
                     -0.3, 0, Math.PI * 2);
        rctx.fill();
        rctx.strokeStyle = '#dfe6f2';
        rctx.beginPath();
        if (n.stem === 'up') {
          rctx.moveTo(x + gap * 0.55, y); rctx.lineTo(x + gap * 0.55, y - gap * 3);
        } else {
          rctx.moveTo(x - gap * 0.55, y); rctx.lineTo(x - gap * 0.55, y + gap * 3);
        }
        rctx.stroke();
        if (n.accidental) {
          rctx.fillStyle = '#f2b544';
          rctx.fillText(n.accidental > 0 ? '♯' : '♭', x - gap * 1.5, y + gap * 0.4);
        }
      });

      // 连梁
      staff.beams.forEach(function (b) {
        var xs = [], ys = [];
        b.beats.forEach(function (bt) {
          staff.notes.forEach(function (n) {
            if (n.measure === b.measure && n.x_beats === bt) {
              xs.push(tickToSec(staff.measures[b.measure].start_tick + bt * state.tpb) * state.pps);
              ys.push(baseY - n.step * gap);
            }
          });
        });
        if (xs.length < 2) return;
        var minX = Math.min.apply(null, xs), maxX = Math.max.apply(null, xs);
        var y = b.dir === 'up' ? Math.min.apply(null, ys) - gap * 3.2
                               : Math.max.apply(null, ys) + gap * 3.2;
        rctx.strokeStyle = '#dfe6f2';
        rctx.lineWidth = Math.max(1.5, gap * 0.35);
        rctx.beginPath(); rctx.moveTo(minX, y); rctx.lineTo(maxX, y); rctx.stroke();
        rctx.lineWidth = 1;
      });
    });
    rctx.fillStyle = '#5a6b85';
    rctx.font = '10px ui-monospace, monospace';
    rctx.fillText('双谱表（C4 分界）· ' + (lay.note_count || 0) + ' 音符', 6, H - 8);
  }

  function ledger_lines_js(step) {
    var out = [];
    if (step <= -2) { for (var k = -2; k >= step; k -= 2) out.push(k); }
    else if (step >= 10) { for (var j = 10; j <= step; j += 2) out.push(j); }
    return out;
  }

  // ───────────── 偏移 ─────────────
  function setOffsetValue(v, source) {
    state.offset = +v || 0;
    if (state.doc) state.doc.offset = state.offset;
    updateStats();
    fetch('/api/offset', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: state.doc.id, offset: state.offset,
                             source: source || 'manual' })
    }).catch(function () {});
  }
  // mode: auto（默认，低置信度不应用）| force（强制用估计值）| reset（归零）
  function loadOffset(force, mode) {
    if (!state.doc) return;
    if (mode === 'reset') {
      setOffsetValue(0, 'manual');
      hint('音频偏移已归零');
      return;
    }
    hint('对齐音频与 MIDI …（首次要读整段 WAV，可能要几秒）');
    fetch('/api/offset?id=' + encodeURIComponent(state.doc.id) + (force ? '&force=1' : ''))
      .then(function (r) { return r.json(); }).then(function (res) {
        if (!res.ok) {
          hint('偏移估计不可用：' + (res.detail || '未知原因'), true);
          return;
        }
        var off = +res.offset || 0, conf = +res.confidence || 0;
        var usable = mode === 'force' || conf >= 0.25 || Math.abs(off) <= 0.25;
        if (!usable) {
          hint('估计值 ' + off.toFixed(3) + 's 但置信度只有 ' + conf.toFixed(2) +
               '，未自动应用（Alt+点击「偏移」可强制应用）', true);
          return;
        }
        setOffsetValue(off, mode === 'force' ? 'manual' : 'auto');
        hint('音频偏移 ' + off.toFixed(3) + 's · 置信度 ' + conf.toFixed(2) +
             '（' + (res.method || '?') + '）');
      }).catch(function () {});
  }

  // ───────────── 导出 / 派工单 ─────────────
  function buildPayload() {
    var list = targetNotes();
    var S = state.sel;
    return {
      piece: state.doc.title, piece_id: state.doc.id, tpb: state.doc.tpb || 480,
      selection: S ? { start: +S.t0.toFixed(3), end: +S.t1.toFixed(3),
                       pitch_lo: S.p0, pitch_hi: S.p1 } : null,
      notes: list.map(function (x) {
        return { track: x.track.name, instrument: x.track.instrument,
                 program: x.track.program, start: +x.note[0].toFixed(4),
                 dur: +x.note[1].toFixed(4), pitch: x.note[2], vel: x.note[3] };
      }),
      requested_change: ($('note').value || '').trim(),
      exported_at: new Date().toISOString()
    };
  }

  function exportSel() {
    if (!state.sel && !pointedNotes().length) { hint('先框选或点选', true); return; }
    var payload = buildPayload();
    var t0 = payload.selection ? payload.selection.start : 0;
    var name = (state.doc.title || 'sel').replace(/[^\w.-]/g, '_') + '__sel_' + t0.toFixed(1) + 's.json';
    fetch('/api/export', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: name, payload: payload })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (res.ok) hint('已导出 ' + res.path + '（' + res.bytes + ' 字节）');
      else hint('导出失败', true);
    }).catch(function (e) { hint('导出失败：' + e.message, true); });
  }

  function exportSelectionMidi() {
    var payload = buildPayload();
    if (!payload.notes.length) { hint('先选音符', true); return; }
    payload.export_midi = true;
    fetch('/api/export_midi', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (res.error) { hint('导出失败：' + (res.detail || res.error), true); return; }
      hint('已导出 MIDI：' + res.path + '（' + res.bytes + ' 字节，' + res.notes + ' 音符）');
    }).catch(function (e) { hint('导出失败：' + e.message, true); });
  }

  function makeBrief() {
    var list = targetNotes();
    if (!list.length && !state.sel) { hint('先框选一段', true); return; }
    var S = state.sel;
    var byTrack = {};
    list.forEach(function (x) { (byTrack[x.track.name] = byTrack[x.track.name] || []).push(x.note); });
    var lines = [];
    lines.push('【曲目】' + state.doc.title + '（' + state.doc.id + '）');
    if (S) lines.push('【选区】' + fmtTime(S.t0) + ' – ' + fmtTime(S.t1) + '，' +
                      (S.t1 - S.t0).toFixed(2) + ' 秒');
    lines.push('【音高范围】' + noteName(S ? S.p0 : 0) + ' – ' + noteName(S ? S.p1 : 0));
    lines.push('【选中音符】共 ' + list.length + ' 个');
    Object.keys(byTrack).forEach(function (k) {
      var arr = byTrack[k];
      var ps = arr.map(function (n) { return n[2]; });
      var vs = arr.map(function (n) { return n[3]; });
      var avg = function (a) { return Math.round(a.reduce(function (x, y) { return x + y; }, 0) / a.length); };
      lines.push('  · ' + k + '（' + (list.filter(function (x) { return x.track.name === k; })[0].track.instrument) +
                 '）：' + arr.length + ' 音，' + noteName(Math.min.apply(null, ps)) + '–' +
                 noteName(Math.max.apply(null, ps)) + '，平均力度 ' + avg(vs));
    });
    var want = ($('note').value || '').trim();
    if (want) lines.push('【想要】' + want);
    var b = $('brief');
    b.textContent = lines.join('\n');
    b.hidden = false;
    copyText(lines.join('\n'));
  }

  // ───────────── 对话信箱 ─────────────
  var chatSeq = 0, chatTimer = null;
  function fmtClock(ts) {
    var d = new Date(ts * 1000);
    return ('0' + d.getHours()).slice(-2) + ':' + ('0' + d.getMinutes()).slice(-2);
  }
  function appendMsg(m) {
    var log = $('chatLog');
    var el = document.createElement('div');
    el.className = 'msg ' + (m.from === 'human' ? 'human' : (m.from === 'ai' ? 'ai' : 'sys'));
    var who = document.createElement('span');
    who.className = 'who';
    who.textContent = (m.from === 'human' ? '你' : (m.from === 'ai' ? 'AI' : '系统')) +
                      ' · ' + fmtClock(m.ts);
    el.appendChild(who);
    el.appendChild(document.createTextNode(m.text));
    if (m.payload && m.payload.selection_summary) {
      var sel = document.createElement('span');
      sel.className = 'sel';
      sel.textContent = m.payload.selection_summary;
      el.appendChild(sel);
    }
    log.appendChild(el);
    log.scrollTop = log.scrollHeight;
    while (log.children.length > 160) log.removeChild(log.firstChild);
  }
  function pollRoom() {
    if (state.chatPolling) return;              // 上一次轮询还没回来：不叠加
    state.chatPolling = true;
    function done() { state.chatPolling = false; }
    fetch('/api/room?since=' + chatSeq).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { done(); return; }
      $('chatState').textContent = '已连接';
      $('chatState').className = 'ok';
      (res.messages || []).forEach(function (m) {
        if (m.seq <= chatSeq) return;           // 同一条消息不重复上屏
        chatSeq = Math.max(chatSeq, m.seq);
        appendMsg(m);
        if (m.payload && m.payload.show) {
          var want = m.payload.show;
          var hit = state.pieces.filter(function (p) { return p.id === want || p.title === want; })[0];
          if (hit) selectPiece(hit.id);
          else hint('AI 想让窗口切到「' + want + '」，但曲库里没有', true);
        }
      });
      done();
    }).catch(function () {
      $('chatState').textContent = '断线';
      $('chatState').className = '';
      done();
    });
  }
  function startChat() {
    pollRoom();
    if (chatTimer) clearInterval(chatTimer);
    chatTimer = setInterval(pollRoom, 1500);
  }
  function selSummary() {
    var list = targetNotes();
    if (!list.length) return null;
    var byTrack = {};
    list.forEach(function (x) { byTrack[x.track.name] = (byTrack[x.track.name] || 0) + 1; });
    var parts = Object.keys(byTrack).map(function (k) { return k + ' ' + byTrack[k] + ' 音'; });
    var S = state.sel;
    return '已选 ' + list.length + ' 音' + (S ? '（' + fmtTime(S.t0) + '–' + fmtTime(S.t1) +
           ' / ' + noteName(S.p0) + '–' + noteName(S.p1) + '）' : '') +
           '：' + parts.join('，');
  }
  function sendChat(withSel) {
    var t = ($('chatText').value || '').trim();
    if (!t && !withSel) { hint('先说点什么', true); return; }
    var payload = null;
    if (withSel) {
      var list = targetNotes();
      if (!list.length) { hint('还没有选区', true); return; }
      payload = buildPayload();
      payload.selection_summary = selSummary();
      var name = (state.doc.title || 'sel').replace(/[^\w.-]/g, '_') +
                 '__sel_' + Date.now() + '.json';
      fetch('/api/export', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name, payload: payload })
      }).catch(function () {});
    }
    fetch('/api/say', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ from: 'human', text: t || '（发送了选区）',
                             kind: 'text', payload: payload })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { hint('发送失败', true); return; }
      $('chatText').value = '';
      pollRoom();
      hint(withSel ? '已发送（含选区），AI 的 listen 会收到' : '已发送');
    }).catch(function (e) { hint('发送失败：' + e.message, true); });
  }

  function copyText(t) {
    if (navigator.clipboard) {
      navigator.clipboard.writeText(t).then(function () {
        hint('已复制到剪贴板');
      }).catch(function () { hint('已生成，可手动复制'); });
    } else hint('已生成，可手动复制');
  }

  // ───────────── 重载 ─────────────
  function reloadMidi() {
    if (!state.doc) return;
    if (!confirmDiscard('重新读取')) return;
    hint('重新读取 MIDI …');
    fetch('/api/reload?id=' + encodeURIComponent(state.doc.id))
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (res.error) { hint('重载失败：' + res.error, true); return; }
        var id = state.doc.id;
        return selectPiece(id, { force: true }).then(function () {
          hint('已重载：' + res.note_count + ' 音符，' + res.tracks + ' 轨，' +
               res.duration.toFixed(1) + ' 秒');
        });
      }).catch(function (e) { hint('重载失败：' + e.message, true); });
  }

  // ───────────── 写完即刷新（无 SSE，用廉价的 rev 轮询） ─────────────
  var _lastRev = null, _revTimer = null;
  function pollRev() {
    if (state.revPolling) return;
    state.revPolling = true;
    function done() { state.revPolling = false; }
    fetch('/api/rev').then(function (r) { return r.json(); }).then(function (res) {
      if (!res || !res.files) { done(); return; }
      if (state.doc) {
        var cur = res.files[state.doc.id];
        if (cur && state.doc.rev && cur !== state.doc.rev) {
          if (!state.dirty) {
            var at = state.playT;
            state.doc.rev = cur;
            selectPiece(state.doc.id).then(function () {
              seek(at);
              hint('这份 MIDI 在别处更新了，已自动重载（未保存改动为 0）');
            });
          } else if (!state._conflictNoticed) {
            state._conflictNoticed = true;
            hint('⚠ 这份 MIDI 已在别处改动；你有未保存改动，请先「另存」或「重载」', true);
          }
        }
      }
      if (_lastRev !== null && res.rev !== _lastRev) {
        loadPieces(state.doc && state.doc.id);
      }
      _lastRev = res.rev;
      done();
    }).catch(function () { done(); });
  }
  function startRevPoll() {
    pollRev();
    if (_revTimer) clearInterval(_revTimer);
    _revTimer = setInterval(pollRev, 2500);
  }

  // ───────────── 统计 ─────────────
  function updateStats() {
    var d = state.doc;
    if (!d) return;
    // 本地重算：编辑后 d.note_count 还是载入时的旧值
    var total = 0;
    allTracks().forEach(function (t) { total += t.notes.length; });
    d.note_count = total;
    $('statNotes').innerHTML = '音符 <b>' + total + '</b>';
    $('statDur').innerHTML = '时长 <b>' + fmtTime(d.duration) + '</b>';
    $('statOffset').textContent = '偏移 ' + (state.offset >= 0 ? '+' : '') +
      state.offset.toFixed(2) + 's';
    var w = $('statWarn');
    if (d.warnings && d.warnings.length) {
      w.hidden = false;
      w.innerHTML = '⚠ <b>' + d.warnings.length + '</b>';
      w.title = d.warnings.join('\n');
    } else w.hidden = true;
  }

  // ───────────── 绑定 ─────────────
  function parseParams(s) {
    var out = {};
    if (!s) return out;
    s.split(',').forEach(function (kv) {
      var i = kv.indexOf(':');
      if (i < 0) return;
      var k = kv.slice(0, i).trim(), v = kv.slice(i + 1).trim();
      if (v === 'true') out[k] = true;
      else if (v === 'false') out[k] = false;
      else if (v !== '' && !isNaN(Number(v))) out[k] = Number(v);
      else out[k] = v;
    });
    return out;
  }

  function bind() {
    $('pieceSelect').onchange = function () { selectPiece(this.value); };
    $('btnPlay').onclick = play;
    $('btnStop').onclick = function () { stopAt(0); };
    $('volume').oninput = function () { audio.volume = this.value / 100; };
    audio.volume = 0.85;
    $('zoomX').oninput = function () { state.ppsWanted = +this.value; state.pps = +this.value; layout(); drawAll(); updateSel(); };
    $('zoomY').oninput = function () { state.rowH = +this.value; layout(); drawAll(); updateSel(); };
    $('btnFit').onclick = fitAll;
    $('btnLoop').onclick = toggleLoop;
    $('snap').onchange = function () {
      state.snap = this.value;
      hint('网格：' + (this.value === 'off' ? '关（自由拖动）' : this.value));
    };
    $('tool').onchange = function () {
      state.tool = this.value;
      roll.style.cursor = this.value === 'draw' ? 'copy'
        : this.value === 'erase' ? 'not-allowed' : 'crosshair';
      hint(this.value === 'draw' ? '画笔：在空白处拖动加音符'
        : this.value === 'erase' ? '擦除：点音符即删' : '选择：拖框圈选 / 拖音符移动');
    };
    $('followChk').onchange = function () { state._wantScrollPlayhead = this.checked; };
    $('metroChk').onchange = function () {
      state.metroOn = this.checked;
      state.metroIdx = 0;
      if (this.checked && !_actx) {
        try { _actx = new (window.AudioContext || window.webkitAudioContext)(); } catch (e) {}
      }
      if (this.checked && _actx && _actx.state === 'suspended') _actx.resume();
      hint(this.checked ? '节拍器开（按 tempo map 打点）' : '节拍器关');
    };
    $('scoreChk').onchange = function () {
      state.view = this.checked ? 'score' : 'roll';
      if (state.view === 'score') fetchNotation();
      drawKeys();
      drawAll();
      hint(this.checked ? '乐谱视图（第一可见轨）' : '钢琴卷帘视图');
    };
    $('rtChk').onchange = function () {
      state.realtime = this.checked;
      if (!this.checked && state.rtPlaying) {
        stopRealtime();
        $('btnPlay').textContent = '▶ 播放';
      }
      hint(this.checked ? '实时试听开：播放用 WebAudio 合成（简易音色）'
                        : '实时试听关：播放用音频文件 / 时间轴');
    };
    $('btnMidi').onclick = connectMidi;
    $('midiIn').onchange = function () {
      var id = this.value;
      if (!state.midi.access) return;
      state.midi.access.inputs.forEach(function (i) {
        i.onmidimessage = (i.id === id) ? onMidiMessage : null;
      });
      state.midi.active = id;
      hint('MIDI 输入切换完成');
    };
    $('btnRec').onclick = toggleRecord;
    $('laneSel').onchange = function () {
      state.lane = this.value;
      state.ccDrag = null;
      drawAll();
      hint('车道：' + (this.value === 'velocity' ? '力度' : laneLabel()));
    };

    $('btnUndo').onclick = undo;
    $('btnRedo').onclick = redo;
    $('btnSave').onclick = saveEdits;
    $('btnReload').onclick = reloadMidi;
    $('btnQuick').onclick = function () { quickPreview(); };
    $('btnMixer').onclick = openMixer;
    $('btnMeta').onclick = openMeta;
    $('btnStems').onclick = openStems;
    $('btnMark').onclick = function () { toggleMarkerComposer(); };
    $('btnMark').title = '标记选区，无选区时标记播放头附近（Shift+M）';
    var markHere = document.createElement('button');
    markHere.id = 'btnMarkHere'; markHere.textContent = '标记此处';
    markHere.title = '标记播放头前后各 2 秒，保留当前选区';
    markHere.onclick = function () { toggleMarkerComposer(true, true); };
    var markerBar = document.querySelector('.markerbar');
    if (markerBar) markerBar.appendChild(markHere);
    $('markerFilter').onchange = function () {
      state.markerFilter = this.value;
      renderAnnotations();
    };
    $('btnMarkerRefresh').onclick = function () { refreshAnnotations(); };
    $('btnMarkerSubmit').onclick = submitMarker;
    $('btnMarkerCancel').onclick = function () { toggleMarkerComposer(false); };
    $('markerText').addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) {
        ev.preventDefault(); submitMarker();
      } else if (ev.key === 'Escape') {
        ev.preventDefault(); toggleMarkerComposer(false);
      }
    });
    $('btnVersions').onclick = openVersions;
    $('btnProposals').onclick = showProposals;
    $('dlgClose').onclick = closeDlg;
    $('dlg').onclick = function (ev) { if (ev.target === $('dlg')) closeDlg(); };
    if ($('btnExport')) $('btnExport').onclick = exportSel;
    $('btnExportMidi').onclick = exportSelectionMidi;
    if ($('btnCopy')) $('btnCopy').onclick = makeBrief;
    $('btnBrief').onclick = makeBrief;
    $('btnCopyNotes').onclick = copyNotes;
    $('btnPasteNotes').onclick = pasteNotes;
    $('btnDupNotes').onclick = function () { duplicateSelected(currentGridTicks()); };
    $('btnDelNotes').onclick = removeSelected;
    $('btnSample').onclick = openSampleDlg;
    $('btnTrackSample').onclick = openTrackSampleDlg;
    $('btnImportAudio').onclick = function () { $('audioFile').click(); };
    $('audioFile').onchange = function () {
      Array.prototype.forEach.call(this.files || [], importAudioFile);
      this.value = '';
    };

    $('btnSelAll').onclick = function () {
      if (!state.doc) return;
      state.sel = { t0: 0, t1: state.doc.duration, p0: 0, p1: 127 };
      state.selected = {};
      updateSel(); drawAll();
    };
    $('btnSelInvert').onclick = function () {
      var all = [];
      visibleTracks().forEach(function (t) {
        t.notes.forEach(function (n) {
          if (n[2] >= 0 && n[2] <= 127) all.push(n);
        });
      });
      var cur = {};
      targetNotes().forEach(function (x) { cur[x.note[4]] = true; });
      state.selected = {}; state.sel = null;
      all.forEach(function (n) { if (!cur[n[4]]) state.selected[n[4]] = true; });
      updateSel(); drawAll();
    };
    $('btnSelTrack').onclick = function () {
      if (!state.sel) { hint('先框选一段', true); return; }
      state.sel.t0 = 0; state.sel.t1 = state.doc.duration;
      updateSel(); drawAll();
    };
    $('btnSelBar').onclick = function () {
      if (!state.sel) { hint('先框选一段', true); return; }
      var bars = state.doc.bars || [];
      if (!bars.length) { hint('这份 MIDI 没有小节信息', true); return; }
      var t0 = state.sel.t0, t1 = state.sel.t1, best0 = 0, best1 = t1, d0 = 1e18, d1 = 1e18;
      bars.forEach(function (b) {
        var a = b[1], e = b[1] + b[2];
        var dd0 = Math.abs(a - t0), dd1 = Math.abs(e - t1);
        if (dd0 < d0) { d0 = dd0; best0 = a; }
        if (dd1 < d1) { d1 = dd1; best1 = e; }
      });
      state.sel.t0 = best0; state.sel.t1 = best1;
      updateSel(); drawAll();
    };
    $('btnClearSel').onclick = function () {
      state.sel = null; state.selected = {}; updateSel(); drawAll();
    };

    // 轨道筛选
    $('filterInst').onchange = function () {
      state.filterProgram = this.value === '' ? null : this.value;
      buildTracks(); drawAll(); updateSel();
    };
    $('filterText').oninput = function () {
      state.filterText = this.value.trim();
      buildTracks(); drawAll();
    };
    $('filterClear').onclick = function () {
      state.filterProgram = null; state.filterText = '';
      $('filterInst').value = ''; $('filterText').value = '';
      buildTracks(); drawAll(); updateSel();
    };
    $('btnShowAll').onclick = function () { state.hidden = {}; buildTracks(); drawAll(); };
    $('btnHideAll').onclick = function () {
      allTracks().forEach(function (t) { state.hidden[trackKey(t)] = true; });
      buildTracks(); drawAll();
    };
    $('btnUnsolo').onclick = function () { state.solo = null; buildTracks(); drawAll(); };
    $('btnUnmute').onclick = function () { state.muted = {}; buildTracks(); drawAll(); };

    // 变换按钮
    Array.prototype.forEach.call(document.querySelectorAll('button[data-op]'), function (b) {
      b.onclick = function () {
        runOp(b.getAttribute('data-op'), parseParams(b.getAttribute('data-p')));
      };
    });

    $('statOffset').onclick = function (ev) {
      if (ev.shiftKey) { loadOffset(false, 'reset'); return; }
      loadOffset(true, ev.altKey ? 'force' : 'auto');
    };
    $('statOffset').title = '点击 = 重新估计音频/MIDI 偏移（音频时间 = MIDI 时间 + 偏移）；' +
      'Shift+点击 = 归零；Alt+点击 = 强制采用估计值';
    $('moreOps').onchange = function () {
      var v = this.value;
      this.value = '';
      try { handleMore(v); } catch (e) { hint('操作失败：' + e.message, true); }
    };
    $('btnHelp').onclick = function () {
      state._helpReturn = document.activeElement;
      $('help').hidden = false;
      try { $('btnHelpClose').focus(); } catch (e) {}
    };
    $('btnHelpClose').onclick = function () {
      $('help').hidden = true;
      if (state._helpReturn && state._helpReturn.focus) {
        try { state._helpReturn.focus(); } catch (e) {}
      }
      state._helpReturn = null;
    };
    $('help').onclick = function (ev) { if (ev.target === $('help')) $('btnHelpClose').click(); };

    $('btnChatSend').onclick = function () { sendChat(false); };
    $('btnChatSel').onclick = function () { sendChat(true); };
    $('chatText').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendChat(false); }
    });

    document.addEventListener('keydown', function (ev) {
      var tag = (ev.target && ev.target.tagName) || '';
      // 有模态框打开时：只处理 Escape 与 Tab 焦点陷阱，其余快捷键不作用于背景
      var dlgOpen = !$('dlg').hidden, helpOpen = !$('help').hidden;
      if (dlgOpen || helpOpen) {
        if (ev.key === 'Escape') {
          ev.preventDefault();
          if (dlgOpen) closeDlg(); else $('btnHelpClose').click();
          return;
        }
        if (ev.key === 'Tab') {
          trapFocus(ev, dlgOpen ? $('dlg') : $('help'));
          return;
        }
        return;
      }
      if (tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'SELECT') return;
      var mod = ev.ctrlKey || ev.metaKey;
      if (mod && ev.key.toLowerCase() === 'z') {
        ev.preventDefault(); ev.shiftKey ? redo() : undo(); return;
      }
      if (mod && ev.key.toLowerCase() === 'y') { ev.preventDefault(); redo(); return; }
      if (mod && ev.key.toLowerCase() === 'a') { ev.preventDefault(); $('btnSelAll').click(); return; }
      if (mod && ev.key.toLowerCase() === 'c') { ev.preventDefault(); copyNotes(); return; }
      if (mod && ev.key.toLowerCase() === 'v') { ev.preventDefault(); pasteNotes(); return; }
      if (mod && ev.key.toLowerCase() === 'd') { ev.preventDefault(); duplicateSelected(currentGridTicks()); return; }
      if (mod && ev.key.toLowerCase() === 'e') { ev.preventDefault(); exportSelectionMidi(); return; }
      if (mod && ev.key.toLowerCase() === 's') { ev.preventDefault(); saveEdits(); return; }
      if (ev.key === 'Delete' || ev.key === 'Backspace') { ev.preventDefault(); removeSelected(); return; }
      if (ev.key === 'q' || ev.key === 'Q') { runOp('quantize', {}); return; }
      if (ev.key === 'r' || ev.key === 'R') { toggleRecord(); return; }
      if (ev.shiftKey && !mod && (ev.key === 'M' || ev.key === 'm')) {
        ev.preventDefault(); toggleMarkerComposer(); return;
      }
      if (ev.key === 'm' || ev.key === 'M') {
        var mc = $('metroChk'); mc.checked = !mc.checked;
        mc.dispatchEvent(new Event('change'));
        return;
      }
      if (ev.key === 'l' || ev.key === 'L') { toggleLoop(); return; }
      if (ev.key === 'f' || ev.key === 'F') { fitAll(); return; }
      if (ev.key === '?') { $('help').hidden ? $('btnHelp').click() : $('btnHelpClose').click(); return; }
      if (ev.code === 'Space') { ev.preventDefault(); play(); return; }
      if (ev.key === 'Home') { stopAt(0); return; }
      if (ev.key === 'Escape') {
        if (!$('markerComposer').hidden) { toggleMarkerComposer(false); return; }
        state.sel = null; state.selected = {}; updateSel(); drawAll();
        return;
      }
      if (ev.key === 'ArrowUp' || ev.key === 'ArrowDown') {
        var dir = ev.key === 'ArrowUp' ? 1 : -1;
        var semi = ev.shiftKey ? 12 * dir : dir;
        runOp('transpose', { semitones: semi });
        return;
      }
      var nk = ['1', '2', '3', '4', '5', '6', '7'];
      if (nk.indexOf(ev.key) >= 0) {
        var vals = ['1/64', '1/32', '1/16', '1/8', '1/4', '1/2', 'bar'];
        state.snap = vals[nk.indexOf(ev.key)];
        $('snap').value = state.snap;
        hint('网格：' + state.snap);
      }
    });

    $('rollScroll').addEventListener('scroll', function () {
      drawKeys();
      $('timelineWrap').scrollLeft = $('rollScroll').scrollLeft;
      $('velWrap').scrollLeft = $('rollScroll').scrollLeft;
    });
    window.addEventListener('resize', function () { layout(); drawAll(); });

    // 拖文件进来直接打开
    document.addEventListener('dragover', function (e) { e.preventDefault(); });
    document.addEventListener('drop', function (e) {
      e.preventDefault();
      var files = Array.prototype.slice.call(
        (e.dataTransfer && e.dataTransfer.files) || []);
      if (!files.length) return;
      var audioExt = ['wav', 'mp3', 'ogg', 'flac', 'm4a'];
      files.forEach(function (f) {
        var x = f.name.slice(f.name.lastIndexOf('.') + 1).toLowerCase();
        if (audioExt.indexOf(x) >= 0) importAudioFile(f);
      });
      var midi = null;
      for (var i = 0; i < files.length; i++) {
        var ext = files[i].name.slice(files[i].name.lastIndexOf('.') + 1).toLowerCase();
        if (ext === 'mid' || ext === 'midi') { midi = files[i]; break; }
      }
      if (!midi) {
        if (!files.some(function (f) {
          var x = f.name.slice(f.name.lastIndexOf('.') + 1).toLowerCase();
          return audioExt.indexOf(x) >= 0;
        })) hint('只支持 MIDI 或音频文件', true);
        return;
      }
      var f = midi;
      f.arrayBuffer().then(function (buf) {
        return fetch('/api/upload?name=' + encodeURIComponent(f.name), {
          method: 'POST',
          headers: { 'Content-Type': 'application/octet-stream' },
          body: buf
        });
      }).then(function (r) { return r.json(); }).then(function (res) {
        if (!res.ok) { hint('导入失败：' + res.error, true); return; }
        return loadPieces(res.piece_id).then(function () { return selectPiece(res.piece_id); });
      }).catch(function (err) { hint('导入失败：' + err.message, true); });
    });
  }

  // 外部（MCP/HTTP/CLI）改绑后，窗口 regains focus 时刷新绑定，不必手动重载。
  window.addEventListener('focus', function () {
    if (!state.doc) return;
    var pid = state.doc.id;
    fetch('/api/sample-bindings?piece=' + encodeURIComponent(pid))
      .then(function (r) { return r.json(); })
      .then(function (j) {
        // Ignore a stale response if the user switched pieces meanwhile.
        if (!state.doc || state.doc.id !== pid) return;
        if (!j || !j.bindings) return;
        state.sampleBindings = j.bindings;
        _sampleCache = {};
        drawAll();
      }).catch(function () {});
    fetch('/api/track-samples?piece=' + encodeURIComponent(pid))
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (!state.doc || state.doc.id !== pid) return;
        if (!j || !j.bindings) return;
        state.trackSamples = j.bindings;
        _trackBufs = {};
        preloadTrackSamples();
      }).catch(function () {});
  });
  // 给自动化 / agent 留一个只读+试音的钩子（不改变任何默认行为）
  window.__studioTest = {
    state: state,
    // 标记：纯格式化函数 + 列表刷新，方便无浏览器时单独验证
    // 端到端测试（tools/e2e_playwright.mjs）需要的内部钩子：都是本文件里已有的函数
    layout: layout,
    stepPlayhead: stepPlayhead,
    metroSchedule: metroSchedule,
    updateStats: updateStats,
    hitTest: hitTest,
    barBeatAt: barBeatAt,
    fmtBarBeat: fmtBarBeat,
    fmtBarBeatSpan: fmtBarBeatSpan,
    markerSpanLabel: markerSpanLabel,
    markerKeyLabel: markerKeyLabel,
    markerChordLabel: markerChordLabel,
    markerStatusLabel: markerStatusLabel,
    markerSelectionInfo: markerSelectionInfo,
    refreshAnnotations: refreshAnnotations,
    midiNoteOn: midiNoteOn,
    midiNoteOff: midiNoteOff,
    collectPatch: collectPatch,
    selectPiece: selectPiece,
    tickToSec: tickToSec,
    secToTick: secToTick,
    saveProjectSettings: saveProjectSettings
  };

  // 有未保存改动时别让关窗口/刷新悄悄丢掉
  window.addEventListener('beforeunload', function (e) {
    if (!state.dirty) return;
    e.preventDefault();
    e.returnValue = '';
  });

  // ───────────── 启动 ─────────────
  bind();
  fetch('/api/instruments').then(function (r) { return r.json(); })
    .then(function (d) { window.GM_NAMES = {}; (d.programs || []).forEach(function (n, i) { window.GM_NAMES[i] = n; }); })
    .catch(function () {});
  loadPieces().then(function (id) {
    if (id) return selectPiece(id);
    hint('曲库里没有 .mid。用 --root 指向你的音乐目录，或把 .mid 拖进窗口。', true);
  }).then(startChat).then(startProposalPoll).then(startRevPoll)
    .catch(function (e) { hint('曲库读取失败：' + e.message, true); });
})();
