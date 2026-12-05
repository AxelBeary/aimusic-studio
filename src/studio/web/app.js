/* MIDI 工作台 —— 卷帘 + 时间线 + 力度 + 轨道 + 编辑。零依赖，纯 canvas。 */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var state = {
    pieces: [], doc: null, sel: null, trackOff: {},
    zoomX: 36, zoomY: 11, pps: 36, rowH: 11,
    pitchLo: 21, pitchHi: 108,
    dragging: null, playT: 0, rafId: null,
    // 编辑
    undo: [], redo: [], dirty: false, velH: 112,
    origNotes: {}, origMeta: {},
    clipboard: null, newSeq: 0,
    hover: null, noteDrag: null,
    selected: {},                 // noteId -> true（点选）
    // 网格 / 循环 / 轨道
    snap: '1/16', loop: null, loopOn: false,
    hidden: {}, muted: {}, solo: null,
    filterProgram: null, filterText: '',
    tool: 'select',
    offset: 0, audioIsPreview: false,
    tmTicks: [0], tmSecs: [0], bpmAt: [120],
    _wantScrollPlayhead: true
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

  function selectPiece(id) {
    if (!id) return Promise.resolve();
    hint('载入 ' + id + ' …');
    $('pieceSelect').value = id;
    return fetch('/api/piece/' + encodeURIComponent(id)).then(function (r) { return r.json(); })
      .then(function (doc) {
        if (doc.error) { hint('载入失败：' + doc.error, true); return; }
        state.doc = doc;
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
        state.trackOff = {}; state.hidden = {}; state.muted = {}; state.solo = null;
        state.filterProgram = null; state.filterText = '';
        $('filterText').value = '';
        $('filterInst').value = '';
        buildTempoIndex();
        state.offset = +(doc.offset || 0);
        state.audioIsPreview = false;
        if (doc.has_audio) { audio.src = doc.wav; audio.load(); }
        else { audio.removeAttribute('src'); audio.load(); }
        fitPitch();
        buildTracks();
        fitAll();
        scrollToNotes();
        drawAll(); updateStats(); updateSel(); updateDirtyBadge();
        hint(doc.title + ' · ' + fmtTime(doc.duration) + ' · ' +
             doc.tracks.length + ' 轨 · ' + doc.note_count + ' 音符');
      }).catch(function (e) { hint('载入失败：' + e.message, true); });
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
  function layout() {
    var d = state.doc;
    if (!d) return;
    var sc = $('rollScroll');
    var availW = sc.clientWidth, availH = sc.clientHeight;
    var needW = d.duration * state.pps;
    var rows = state.pitchHi - state.pitchLo + 1;
    var needH = rows * state.rowH;
    var w = Math.max(needW, availW);
    var h = Math.max(needH, availH);
    var dprv = dpr();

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
    state.pps = Math.max(4, (sc.clientWidth - 4) / Math.max(1, d.duration));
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
        if (w < 3.5) {
          rctx.fillStyle = t.color;
          rctx.fillRect(x, y + 1, Math.max(2, w), h - 1);
        } else {
          rctx.fillStyle = t.color;
          rctx.fillRect(x, y + 1, w, h - 1);
          rctx.fillStyle = 'rgba(0,0,0,0.18)';
          rctx.fillRect(x, y + h - 3, w, 2);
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

    // 轨道泳道
    var tracks = visibleTracks();
    var laneH = Math.max(8, Math.min(26, (H - rulerH - 8) / Math.max(1, tracks.length)));
    var y = rulerH + 4;
    tracks.forEach(function (t) {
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

  function drawAll() { if (!state.doc) return; drawRoll(); drawTimeline(); drawVelocity(); }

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

      row.onclick = function (ev) {
        if (ev.target === nm) return;
        state.hidden[k] = !state.hidden[k];
        buildTracks(); drawAll(); updateSel();
      };
      bEye.onclick = function (ev) { ev.stopPropagation(); state.hidden[k] = !state.hidden[k]; buildTracks(); drawAll(); };
      bM.onclick = function (ev) { ev.stopPropagation(); state.muted[k] = !state.muted[k]; buildTracks(); drawAll(); };
      bS.onclick = function (ev) {
        ev.stopPropagation();
        state.solo = (state.solo === k) ? null : k;
        buildTracks(); drawAll();
      };
      nm.ondblclick = function (ev) {
        ev.stopPropagation();
        var v = window.prompt('轨道名', t.name || '');
        if (v === null) return;
        t.name = v.trim();
        markDirty(); buildTracks();
      };
      inst.onclick = function (ev) {
        ev.stopPropagation();
        var p = window.prompt('GM 音色号 (0-127)', String(t.program));
        if (p === null) return;
        var n = parseInt(p, 10);
        if (!isFinite(n)) { hint('需要 0-127 的数字', true); return; }
        n = clamp(n, 0, 127);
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

  // ───────────── 撤销 / 重做（快照） ─────────────
  function snapshot() {
    return {
      notes: allTracks().map(function (t) {
        return { key: trackKey(t), arr: t.notes.map(function (n) { return n.slice(); }) };
      }),
      meta: allTracks().map(function (t) {
        return { key: trackKey(t), name: t.name, program: t.program,
                 instrument: t.instrument, volume: t.volume, pan: t.pan };
      })
    };
  }
  function restore(snap) {
    snap.notes.forEach(function (s) {
      var t = findTrackByKey(s.key);
      if (t) t.notes = s.arr.map(function (n) { return n.slice(); });
    });
    snap.meta.forEach(function (s) {
      var t = findTrackByKey(s.key);
      if (t) { t.name = s.name; t.program = s.program; t.instrument = s.instrument;
               t.volume = s.volume; t.pan = s.pan; }
    });
  }
  function pushUndo() {
    state.undo.push(snapshot());
    if (state.undo.length > 40) state.undo.shift();
    state.redo = [];
  }
  function undo() {
    if (!state.undo.length) { hint('没有可撤销的操作', true); return; }
    state.redo.push(snapshot());
    restore(state.undo.pop());
    state.dirty = true; updateDirtyBadge(); buildTracks(); drawAll(); updateSel();
    hint('已撤销（' + state.undo.length + ' 步可撤销）');
  }
  function redo() {
    if (!state.redo.length) { hint('没有可重做的操作', true); return; }
    state.undo.push(snapshot());
    restore(state.redo.pop());
    state.dirty = true; updateDirtyBadge(); buildTracks(); drawAll(); updateSel();
    hint('已重做');
  }
  function markDirty() { state.dirty = true; updateDirtyBadge(); pushPending(); }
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
    var patch = { updates: [], adds: [], deletes: [], track_edits: [] };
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
    var pos = canvasPos(ev);
    var hit = hitTest(pos.x, pos.y);
    if (hit) { pushUndo(); removeNote(hit.track, hit.note); afterChange('已删除 1 个音符'); }
  });

  roll.addEventListener('dblclick', function (ev) {
    if (!state.doc) return;
    var pos = canvasPos(ev);
    if (hitTest(pos.x, pos.y)) return;
    var pp = xyToPos(pos.x, pos.y);
    pushUndo();
    addNoteAt(pp.p, snapTNoAlt(pp.t, ev));
    afterChange('已加音符 ' + noteName(pp.p) + ' @ ' + fmtTime(snapT(pp.t)));
  });

  roll.addEventListener('pointerdown', function (ev) {
    if (!state.doc || ev.button !== 0) return;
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
      audition(hit.note[2], hit.note[3]);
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
        state.undo.push(g.beforeSnap);
        if (state.undo.length > 40) state.undo.shift();
        state.redo = [];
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
        audition(g.set[0].note[2], g.set[0].note[3]);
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
      if (g.moved) { markDirty(); }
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
    var hits = nearestNotesAt(pos.x, 14);
    if (!hits.length) { hint('在力度区点音符的柱子', true); return; }
    state.velDrag = { notes: hits, value: yToVel(pos.y), before: snapshot() };
    hits.forEach(function (h) { h.note[3] = state.velDrag.value; });
    drawAll();
  });
  velC.addEventListener('pointermove', function (ev) {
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
  velC.addEventListener('wheel', function (ev) {
    if (Math.abs(ev.deltaY) > Math.abs(ev.deltaX)) {
      $('rollScroll').scrollLeft += ev.deltaY;
      ev.preventDefault();
    }
  }, { passive: false });

  // ───────────── 时间线点击 = 定位 ─────────────
  tl.addEventListener('pointerdown', function (ev) {
    if (!state.doc) return;
    var r = tl.getBoundingClientRect();
    seek(Math.max(0, Math.min(state.doc.duration, (ev.clientX - r.left) / state.pps)));
    drawAll();
  });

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
    audition(n[2], n[3]);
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
    callTransform(noteDicts(list), op, params, function (after) {
      pushUndo();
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
    callTransform(noteDicts(list), op, params, function (after) {
      pushUndo();
      var changed = applyOpResult(list, after, { allowDelete: !!allowDelete });
      afterChange(changed ? ('已应用 ' + op) : ('没有变化（' + op + '）'));
    });
  }


  // ───────────── WebAudio 试音（本机合成，不加依赖） ─────────────
  var _actx = null, _lastAud = 0, _lastAudPitch = -1;
  function audition(pitch, vel) {
    if (!$('sndChk') || !$('sndChk').checked) return;
    var now = Date.now();
    if (now - _lastAud < 55 && pitch === _lastAudPitch) return;
    _lastAud = now; _lastAudPitch = pitch;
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
      o.start(t); o.stop(t + 0.45);
    } catch (e) { /* 没有音频设备也照样编辑 */ }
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
    fetch('/api/chord', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ spec: spec, octave: 4, start_tick: at,
                             duration_ticks: dur, velocity: 90,
                             track: tr.index, channel: tr.channel })
    }).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) { hint('和弦失败：' + (res.detail || res.error), true); return; }
      pushUndo();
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
    var patch = collectPatch();
    var total = patch.updates.length + patch.adds.length + patch.deletes.length +
                patch.track_edits.length;
    if (!total) { hint('没有改动', true); return; }
    hint('保存中…（改 ' + patch.updates.length + ' / 增 ' + patch.adds.length +
         ' / 删 ' + patch.deletes.length + ' / 轨 ' + patch.track_edits.length + '）');
    fetch('/api/patch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ piece: state.doc.id, patch: patch,
                             base: state.doc.rev })
    }).then(function (r) { return r.json().then(function (j) { j._status = r.status; return j; }); })
    .then(function (res) {
      if (res.error === 'conflict') {
        hint('保存被拒：这份 MIDI 已在别处被改过（' + res.detail +
             '）。请先点「重载」再改，避免覆盖别人的改动。', true);
        return;
      }
      if (res.error) { hint('保存失败：' + (res.detail || res.error), true); return; }
      var msg = '已另存：' + res.path + '（' + res.bytes + ' 字节，改 ' + res.updated +
                ' 增 ' + res.added + ' 删 ' + res.deleted + '）⛔ 原文件未动';
      hint(msg);
      return loadPieces(res.piece_id)
        .then(function () { return selectPiece(res.piece_id); })
        .then(function () { hint(msg); });
    }).catch(function (e) { hint('保存失败：' + e.message, true); });
  }

  // ───────────── 播放（含音频偏移） ─────────────
  function seek(t) {
    state.playT = clamp(t, 0, state.doc ? state.doc.duration : 0);
    if (audio.src) {
      var at = state.playT + (state.audioIsPreview ? 0 : state.offset);
      try { audio.currentTime = Math.max(0, at); } catch (e) {}
    }
    drawAll();
    if (state._rafId) followPlayhead();
  }

  function tick() {
    if (!state.doc) return;
    if (state.loopOn && state.loop && !audio.paused && audio.src) {
      var cur = audio.currentTime - (state.audioIsPreview ? 0 : state.offset);
      if (cur >= state.loop.b || cur < state.loop.a - 0.4) {
        audio.currentTime = state.loop.a + (state.audioIsPreview ? 0 : state.offset);
      }
    }
    if (audio.src && !audio.paused) {
      state.playT = Math.max(0, audio.currentTime - (state.audioIsPreview ? 0 : state.offset));
    } else if (!audio.src) {
      state.playT += 0.016;
      if (state.playT > state.doc.duration) { stopAt(0); return; }
    }
    if (state.loopOn && state.loop) {
      if (state.playT >= state.loop.b) {
        if (audio.src && !audio.paused) {
          audio.currentTime = state.loop.a + (state.audioIsPreview ? 0 : state.offset);
        } else {
          state.playT = state.loop.a;
        }
      }
    }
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
        state.playT = 0;
        $('btnPlay').textContent = '⏸ 暂停';
      } else {
        $('btnPlay').textContent = '▶ 播放';
        state._rafId = null;
        drawAll();
        return;
      }
    }
    state._rafId = requestAnimationFrame(tick);
  }

  function stopAt(t) {
    state.playT = t || 0;
    if (audio.src) { audio.pause(); try { audio.currentTime = 0; } catch (e) {} }
    $('btnPlay').textContent = '▶ 播放';
    if (state._rafId) { cancelAnimationFrame(state._rafId); state._rafId = null; }
    drawAll();
  }

  audio.addEventListener('ended', function () { stopAt(0); });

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
  function quickPreview() {
    if (!state.doc) return;
    var muted = [];
    allTracks().forEach(function (t) {
      if (!isAudible(t)) muted.push(t.index);
    });
    var solo = state.solo !== null ? [findTrackByKey(state.solo).index] : null;
    var url = '/api/preview?id=' + encodeURIComponent(state.doc.id) + '&v=' + Date.now();
    if (muted.length) url += '&mute=' + muted.join(',');
    if (solo) url += '&solo=' + solo.join(',');
    hint('合成中（几秒）…');
    $('btnQuick').disabled = true;
    fetch(url).then(function (r) { return r.json(); }).then(function (res) {
      $('btnQuick').disabled = false;
      if (!res.ok) { hint('合成失败：' + (res.detail || res.error), true); return; }
      var t = state.playT;
      state.audioIsPreview = true;
      audio.src = res.url + '?t=' + Date.now();
      audio.load();
      audio.addEventListener('loadedmetadata', function once() {
        audio.removeEventListener('loadedmetadata', once);
        try { audio.currentTime = Math.min(t, audio.duration || 0); } catch (e) {}
        audio.play().catch(function () {});
        $('btnPlay').textContent = '⏸ 暂停';
        hint('试听就绪（' + Math.round(res.bytes / 1024) + ' KB）。⚠ 直接合成，没走正式混音/母带。');
      }, { once: true });
    }).catch(function (e) {
      $('btnQuick').disabled = false;
      hint('合成失败：' + e.message, true);
    });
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
    fetch('/api/room?since=' + chatSeq).then(function (r) { return r.json(); }).then(function (res) {
      if (!res.ok) return;
      $('chatState').textContent = '已连接';
      $('chatState').className = 'ok';
      (res.messages || []).forEach(function (m) {
        chatSeq = Math.max(chatSeq, m.seq);
        appendMsg(m);
        if (m.payload && m.payload.show) {
          var want = m.payload.show;
          var hit = state.pieces.filter(function (p) { return p.id === want || p.title === want; })[0];
          if (hit) selectPiece(hit.id);
          else hint('AI 想让窗口切到「' + want + '」，但曲库里没有', true);
        }
      });
    }).catch(function () {
      $('chatState').textContent = '断线';
      $('chatState').className = '';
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
    hint('重新读取 MIDI …');
    fetch('/api/reload?id=' + encodeURIComponent(state.doc.id))
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (res.error) { hint('重载失败：' + res.error, true); return; }
        var id = state.doc.id;
        return selectPiece(id).then(function () {
          hint('已重载：' + res.note_count + ' 音符，' + res.tracks + ' 轨，' +
               res.duration.toFixed(1) + ' 秒');
        });
      }).catch(function (e) { hint('重载失败：' + e.message, true); });
  }

  // ───────────── 写完即刷新（无 SSE，用廉价的 rev 轮询） ─────────────
  var _lastRev = null, _revTimer = null;
  function pollRev() {
    fetch('/api/rev').then(function (r) { return r.json(); }).then(function (res) {
      if (!res || !res.files) return;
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
    }).catch(function () {});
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
    $('statNotes').innerHTML = '音符 <b>' + d.note_count + '</b>';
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
    $('zoomX').oninput = function () { state.pps = +this.value; layout(); drawAll(); updateSel(); };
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

    $('btnUndo').onclick = undo;
    $('btnRedo').onclick = redo;
    $('btnSave').onclick = saveEdits;
    $('btnReload').onclick = reloadMidi;
    $('btnQuick').onclick = quickPreview;
    if ($('btnExport')) $('btnExport').onclick = exportSel;
    $('btnExportMidi').onclick = exportSelectionMidi;
    if ($('btnCopy')) $('btnCopy').onclick = makeBrief;
    $('btnBrief').onclick = makeBrief;
    $('btnCopyNotes').onclick = copyNotes;
    $('btnPasteNotes').onclick = pasteNotes;
    $('btnDupNotes').onclick = function () { duplicateSelected(currentGridTicks()); };
    $('btnDelNotes').onclick = removeSelected;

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
    $('btnHelp').onclick = function () { $('help').hidden = false; };
    $('btnHelpClose').onclick = function () { $('help').hidden = true; };
    $('help').onclick = function (ev) { if (ev.target === $('help')) $('help').hidden = true; };

    $('btnChatSend').onclick = function () { sendChat(false); };
    $('btnChatSel').onclick = function () { sendChat(true); };
    $('chatText').addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); sendChat(false); }
    });

    document.addEventListener('keydown', function (ev) {
      var tag = (ev.target && ev.target.tagName) || '';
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
      if (ev.key === 'l' || ev.key === 'L') { toggleLoop(); return; }
      if (ev.key === 'f' || ev.key === 'F') { fitAll(); return; }
      if (ev.key === '?') { $('help').hidden = !$('help').hidden; return; }
      if (ev.code === 'Space') { ev.preventDefault(); play(); return; }
      if (ev.key === 'Home') { stopAt(0); return; }
      if (ev.key === 'Escape') {
        state.sel = null; state.selected = {}; updateSel(); drawAll();
        $('help').hidden = true; return;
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
      var f = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (!f) return;
      if (!/\.(mid|midi)$/i.test(f.name)) { hint('只支持 .mid / .midi', true); return; }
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

  // ───────────── 启动 ─────────────
  bind();
  fetch('/api/instruments').then(function (r) { return r.json(); })
    .then(function (d) { window.GM_NAMES = {}; (d.programs || []).forEach(function (n, i) { window.GM_NAMES[i] = n; }); })
    .catch(function () {});
  loadPieces().then(function (id) {
    if (id) return selectPiece(id);
    hint('曲库里没有 .mid。用 --root 指向你的音乐目录，或把 .mid 拖进窗口。', true);
  }).then(startChat).then(startRevPoll)
    .catch(function (e) { hint('曲库读取失败：' + e.message, true); });
})();
