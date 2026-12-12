# -*- coding: utf-8 -*-
"""MIDI -> JSON for the browser. Read-only; never touches the source file.

Output shape (schema v4):

    {
      "duration": seconds to the last event (tempo map applied),
      "tpb": ticks_per_beat,
      "tempos": [[start_sec, bpm], ...],
      "tempo_map": [[tick, bpm], ...],          # so the client can do tick<->sec
      "time_signatures": [[sec, num, den, tick], ...],
      "key_signatures": [[sec, fifths, key], ...],
      "markers": [[sec, text], ...],
      "bars": [[index, start_sec, dur_sec, num, den], ...],
      "tracks": [{"id", "index", "name", "channel", "program", "instrument",
                  "category", "is_drum", "color", "volume", "pan",
                  "notes": [[start_s, dur_s, pitch, velocity, id, start_tick,
                             dur_ticks]]}],
      "note_count": N, "warnings": [...]
    }

Times are seconds with the tempo map already applied; the tick fields exist so
edits can round-trip. The client never re-derives tempo — it asks for it.
"""
from __future__ import annotations

import bisect
import json
from pathlib import Path

import mido

from .instruments import is_drum_channel, program_category, program_name


def _scan_notes(track, ti: int):
    """Deferred import: edit.py imports this module, so importing it at module
    scope would be circular.  The pairing rule itself lives in edit.scan_track
    so that the reader and the writer can never drift apart again."""
    from .edit import scan_track
    return scan_track(track, ti)


def note_id(track_index: int, start_tick: int, pitch: int, channel: int,
            occurrence: int) -> str:
    """Same id scheme as the writer (edit.note_id).  Re-exported here so the
    browser document and the patch path cannot disagree about identity."""
    from .edit import note_id as _note_id
    return _note_id(track_index, start_tick, pitch, channel, occurrence)


# 与既有 pianoroll.png 的配色保持一致，用户一眼认得
COLORS = [
    '#f0f0f0', '#78dcff', '#ffff78', '#ffc850', '#78ff8c', '#ff8c3c',
    '#c85a3c', '#ff5a78', '#e66eaa', '#be78dc', '#8282ff', '#5a5ac8',
    '#96c8c8', '#a0a0a0', '#ffffff', '#c8ffff', '#c8a078',
]

_KEY_FIFTHS = {
    'Cb': -7, 'Gb': -6, 'Db': -5, 'Ab': -4, 'Eb': -3, 'Bb': -2, 'F': -1,
    'C': 0, 'G': 1, 'D': 2, 'A': 3, 'E': 4, 'B': 5, 'F#': 6, 'C#': 7,
    'Abm': -7, 'Ebm': -6, 'Bbm': -5, 'Fm': -4, 'Cm': -3, 'Gm': -2, 'Dm': -1,
    'Am': 0, 'Em': 1, 'Bm': 2, 'F#m': 3, 'C#m': 4, 'G#m': 5, 'D#m': 6, 'A#m': 7,
}


def _is_off(msg) -> bool:
    return msg.type == 'note_off' or (msg.type == 'note_on' and msg.velocity == 0)


def _tempo_map(mid: mido.MidiFile):
    """Merge every track's set_tempo into [(tick, tempo_us), ...] ascending."""
    pts = []
    for tr in mid.tracks:
        tick = 0
        for msg in tr:
            tick += msg.time
            if msg.type == 'set_tempo':
                pts.append((tick, msg.tempo))
    pts.sort()
    merged = []
    for t, v in pts:
        if merged and merged[-1][0] == t:
            merged[-1] = (t, v)
        else:
            merged.append((t, v))
    if not merged or merged[0][0] > 0:
        merged.insert(0, (0, 500000))
    return merged


def _tick_to_sec_fn(tempos, tpb):
    """Return tick -> seconds (piecewise integration over the tempo map)."""
    ticks = [t for t, _ in tempos]
    secs = [0.0]
    for i in range(1, len(tempos)):
        d = tempos[i][0] - tempos[i - 1][0]
        secs.append(secs[-1] + mido.tick2second(d, tpb, tempos[i - 1][1]))

    def fn(tick):
        i = max(0, bisect.bisect_right(ticks, tick) - 1)
        return secs[i] + mido.tick2second(tick - ticks[i], tpb, tempos[i][1])

    return fn


def _sec_to_tick_fn(tempos, tpb):
    ticks = [t for t, _ in tempos]
    secs = [0.0]
    for i in range(1, len(tempos)):
        d = tempos[i][0] - tempos[i - 1][0]
        secs.append(secs[-1] + mido.tick2second(d, tpb, tempos[i - 1][1]))

    def fn(sec):
        i = max(0, bisect.bisect_right(secs, sec) - 1)
        if i >= len(ticks) - 1:
            return int(ticks[-1] + mido.second2tick(sec - secs[-1], tpb, tempos[-1][1]))
        return int(ticks[i] + mido.second2tick(sec - secs[i], tpb, tempos[i][1]))

    return fn


def _time_signatures(mid, t2s):
    """Every time signature in the file, deduped by tick, with its tick kept."""
    out = []
    for tr in mid.tracks:
        tick = 0
        for msg in tr:
            tick += msg.time
            if msg.type == 'time_signature':
                key = (tick, int(msg.numerator), int(msg.denominator))
                if key not in out:
                    out.append(key)
    out.sort()
    return [[round(t2s(t), 4), n, d, int(t)] for (t, n, d) in out]


def _key_signatures(mid, t2s):
    out = []
    for tr in mid.tracks:
        tick = 0
        for msg in tr:
            tick += msg.time
            if msg.type == 'key_signature':
                key = str(getattr(msg, 'key', 'C'))
                entry = (tick, _KEY_FIFTHS.get(key, 0), key)
                if entry not in out:
                    out.append(entry)
    out.sort()
    return [[round(t2s(t), 4), f, k] for (t, f, k) in out]


def _markers(mid, t2s):
    out = []
    for tr in mid.tracks:
        tick = 0
        for msg in tr:
            tick += msg.time
            if msg.type == 'marker':
                out.append((tick, getattr(msg, 'text', '') or ''))
    out.sort()
    return [[round(t2s(t), 4), text] for (t, text) in out]


def _bars(time_sigs, tempos, tpb, t2s, duration):
    """Bar grid that follows time-signature changes (this is what P2 was missing)."""
    if not time_sigs:
        time_sigs = [[0.0, 4, 4, 0]]
    bars = []
    ticks = [int(s[3]) for s in time_sigs]
    max_bars = 20000
    for i, (sec, num, den, tick) in enumerate(time_sigs):
        nxt = ticks[i + 1] if i + 1 < len(ticks) else None
        bar_ticks = max(1, round(tpb * num * 4 / max(1, den)))
        t = tick
        while len(bars) < max_bars:
            if nxt is not None and t >= nxt:
                break
            start = t2s(t)
            if start > duration + 1e-6:
                return bars
            end = t2s(t + bar_ticks)
            bars.append([len(bars), round(start, 4), round(end - start, 4), num, den,
                         int(t), int(t + bar_ticks)])
            t += bar_ticks
            if nxt is None and end > duration + 1e-6:
                break
    return bars


def _track_info(tr, ti, t2s, tpb):
    warnings: list[str] = []
    programs: dict[int, int] = {}
    controls: dict[int, dict[int, int]] = {}
    # full CC / pitch-bend lanes: {"7": [[tick, value], ...], "PB": [[tick, 8192], ...]}
    lanes: dict[str, list[list[int]]] = {}
    name = tr.name or ''
    tick = 0
    for msg in tr:
        tick += msg.time
        if msg.type == 'program_change':
            programs[msg.channel] = msg.program
        elif msg.type == 'control_change':
            controls.setdefault(msg.channel, {})[msg.control] = msg.value
            lane = lanes.setdefault(str(msg.control), [])
            if lane and lane[-1][0] == tick:
                lane[-1][1] = msg.value
            else:
                lane.append([int(tick), int(msg.value)])
        elif msg.type == 'pitchwheel':
            lane = lanes.setdefault('PB', [])
            val = int(msg.pitch) + 8192
            if lane and lane[-1][0] == tick:
                lane[-1][1] = val
            else:
                lane.append([int(tick), val])

    # Notes come from the ONE pairing rule shared with the writer
    # (edit.scan_track): LIFO, nothing dropped.  This used to be a second,
    # disagreeing implementation that truncated overlapping notes and discarded
    # zero-length ones, which is why the writer had to refuse edits.
    recs, _ = _scan_notes(tr, ti)
    notes = []
    for r in recs:
        st, en = r['start_tick'], r['end_tick']
        notes.append((st, en, r['pitch'], r['velocity'],
                      note_id(ti, st, r['pitch'], r['channel'], r['occurrence']),
                      r['channel']))
        if r['off_index'] is None:
            warnings.append(f'tr{ti}: unterminated note {r["pitch"]} at tick {st} (extended)')
        if en == st:
            warnings.append(f'tr{ti}: zero-length note {r["pitch"]} at tick {st} (kept)')

    if not notes:
        return None, warnings

    ch_count: dict[int, int] = {}
    for st, en, pitch, vel, oi, ch in notes:
        ch_count[ch] = ch_count.get(ch, 0) + 1
    channel = max(ch_count.items(), key=lambda kv: (kv[1], -kv[0]))[0]
    program = programs.get(channel, next(iter(programs.values()), 0))
    cc = controls.get(channel, {})
    return {
        'id': f't{ti}',
        'index': ti,
        'name': name,
        'channel': channel,
        'program': program,
        'instrument': program_name(program),
        'category': program_category(program),
        'is_drum': is_drum_channel(channel),
        'color': COLORS[ti % len(COLORS)],
        'volume': cc.get(7, 100),
        'pan': cc.get(10, 64),
        'programs': sorted(set(programs.values())),
        'cc': {k: v for k, v in lanes.items() if v},
        'notes': notes,
    }, warnings


def build(midi_path, warnings_sink=None) -> dict:
    """Parse one MIDI file into the browser document. Pure: no output file."""
    return document(mido.MidiFile(str(midi_path)))


def document(mid: mido.MidiFile) -> dict:
    """Build the browser document from a parsed source or staged score."""
    warnings: list[str] = []
    if mid.type == 2:
        return {'duration': 0.0, 'tpb': mid.ticks_per_beat, 'type': 2,
                'tempos': [], 'tempo_map': [], 'time_signatures': [],
                'key_signatures': [], 'markers': [], 'bars': [], 'tracks': [],
                'note_count': 0,
                'warnings': ['MIDI type 2 is not supported (independent tracks)']}

    tpb = mid.ticks_per_beat
    tempos = _tempo_map(mid)
    t2s = _tick_to_sec_fn(tempos, tpb)

    time_sigs = _time_signatures(mid, t2s)
    key_sigs = _key_signatures(mid, t2s)
    markers = _markers(mid, t2s)

    tracks_out = []
    max_sec = 0.0
    for ti, tr in enumerate(mid.tracks):
        info, warns = _track_info(tr, ti, t2s, tpb)
        warnings.extend(warns)
        if not info:
            continue
        packed = []
        # (start_tick, end_tick, pitch, velocity, id, channel) — the id is the
        # stable one built in _track_info; do NOT rebuild it here, or the
        # browser and the patch path would disagree about identity again.
        for st, en, pitch, vel, nid, _ch in sorted(info.pop('notes')):
            s0, s1 = t2s(st), t2s(en)
            # A zero-length note is legal and kept; the 0.01s floor is display
            # only (a zero-width note would be invisible), the tick fields
            # below stay exact so the note round-trips unchanged.
            packed.append([round(s0, 4), round(max(0.01, s1 - s0), 4),
                           int(pitch), int(vel), nid,
                           int(st), int(en - st)])
            max_sec = max(max_sec, s1)
        info['notes'] = packed
        tracks_out.append(info)

    tempo_list = [[round(t2s(t), 4), round(6e7 / v, 2)] for t, v in tempos]
    tempo_map = [[int(t), round(6e7 / v, 4)] for t, v in tempos]
    duration = round(max_sec, 3)
    doc = {
        'duration': duration,
        'tpb': tpb,
        'type': mid.type,
        'tempos': tempo_list,
        'tempo_map': tempo_map,
        'time_signatures': time_sigs,
        'key_signatures': key_sigs,
        'markers': markers,
        'bars': _bars(time_sigs, tempos, tpb, t2s, duration) if duration else [],
        'tracks': tracks_out,
        'note_count': sum(len(t['notes']) for t in tracks_out),
        'warnings': warnings,
    }
    return doc


def convert(paths, out_path) -> dict:
    """Legacy helper: build a doc and write it to out_path."""
    if len(paths) != 1:
        raise ValueError('convert() handles one MIDI file; use build() per file')
    doc = build(paths[0])
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(json.dumps(doc, ensure_ascii=False),
                              encoding='utf-8')
    return doc


def to_doc(midi_path, warnings_sink: list | None = None) -> dict:
    """Parse one MIDI file into the browser document (no file IO on the way out)."""
    return build(midi_path)
