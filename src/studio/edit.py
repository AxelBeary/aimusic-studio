"""Apply edits to a MIDI file — always save-as, never overwrite the source.

Why absolute ticks, not delta-time
----------------------------------
MIDI event times are deltas from the previous event. Nudging one note's start
changes every later event in that track. Measured on a real file: editing 3
notes rewrote 87. So we flatten the track to absolute ticks, edit, then
recompute the deltas. Only the named notes move.

Why a patch object instead of a list of "edits"
-----------------------------------------------
The first version could only *change* notes that already existed. Copy/paste,
pencil-drawn notes and Delete all need to add and remove notes, and a real
editor also needs to rename a track or change its instrument. So the write
path takes one all-or-nothing patch:

    {
      "updates":     [{"id": "0:12", "pitch": 61, ...}],
      "deletes":     ["0:13", ...],
      "adds":        [{"track": 0, "start_tick": 0, "duration_ticks": 480,
                       "pitch": 60, "velocity": 100, "channel": 0}],
      "track_edits": [{"index": 0, "name": "Strings", "program": 48,
                       "channel": 2, "volume": 100, "pan": 64}]
    }

Unknown ids are a hard error: saving a partial file would silently drop edits
the human just made.
"""
from __future__ import annotations

import io
import json
import time
from pathlib import Path

import mido

NOTE_FIELDS = ('pitch', 'start_tick', 'duration_ticks', 'velocity')


def _is_off(msg) -> bool:
    return msg.type == 'note_off' or (msg.type == 'note_on' and msg.velocity == 0)


def _flatten(track) -> list[list]:
    """[abs_tick, msg-with-zero-time] so we can move events freely."""
    out, tick = [], 0
    for msg in track:
        tick += msg.time
        out.append([tick, msg.copy(time=0)])
    return out


def _pack(flat: list[list], moved_ons: set[int], moved_offs: set[int],
          tokens: dict[int, object] | None = None,
          pairs: dict[int, int] | None = None):
    """Pack edited events without reordering untouched controllers or note pairs.

    When *tokens* is supplied (id(message in *flat*) -> provenance token), the
    return value is ``(track, token_at)``; ``token_at`` maps the packed message
    index of every note-on to that note's token.  prepare_patch uses it to
    report old id -> new id without guessing identity from attributes.
    """
    from itertools import groupby

    end_events = [(tick, msg) for tick, msg in flat if msg.type == 'end_of_track']
    events_flat = [(tick, msg) for tick, msg in flat if msg.type != 'end_of_track']
    tr, prev = mido.MidiTrack(), 0
    token_at: dict[int, object] = {}
    for tick, events in groupby(sorted(events_flat, key=lambda pair: pair[0]), key=lambda pair: pair[0]):
        bucket = [msg for _, msg in events]
        # A note end that moved onto a same-key onset must precede that onset.
        for off in [m for m in bucket if _is_off(m) and id(m) in moved_offs]:
            key = (off.channel, off.note)
            on_index = next((i for i, msg in enumerate(bucket)
                             if msg.type == 'note_on' and msg.velocity > 0
                             and (msg.channel, msg.note) == key), None)
            off_index = next(i for i, msg in enumerate(bucket) if msg is off)
            partner = pairs.get(id(off)) if pairs else None
            if partner is not None:
                partner_pos = next((i for i, msg in enumerate(bucket)
                                    if id(msg) == partner), None)
                if partner_pos is not None:
                    # An off must close its own onset, and no later same-key
                    # onset may sit between the two (LIFO would pop the wrong
                    # note).  Place it right after its partner.
                    bucket.pop(off_index)
                    partner_pos = next(i for i, msg in enumerate(bucket)
                                       if id(msg) == partner)
                    bucket.insert(partner_pos + 1, off)
                    continue
            if on_index is not None and off_index > on_index:
                bucket.pop(off_index)
                on_index = next(i for i, msg in enumerate(bucket)
                                if msg.type == 'note_on' and msg.velocity > 0
                                and (msg.channel, msg.note) == key)
                bucket.insert(on_index, off)
        # Relocate a moved onset after the existing same-key event block only;
        # untouched events retain order, including CC64/program changes and
        # zero-length on/off pairs.
        for onset in [m for m in bucket if m.type == 'note_on' and m.velocity > 0
                      and id(m) in moved_ons]:
            onset_index = next(i for i, msg in enumerate(bucket) if msg is onset)
            bucket.pop(onset_index)
            key = (onset.channel, onset.note)
            own_off = pairs.get(id(onset)) if pairs else None
            same_key = [i for i, msg in enumerate(bucket)
                        if hasattr(msg, 'channel') and hasattr(msg, 'note')
                        and (msg.channel, msg.note) == key
                        and (msg.type == 'note_on' or _is_off(msg))
                        and id(msg) != own_off]
            at = same_key[-1] + 1 if same_key else min(onset_index, len(bucket))
            if own_off is not None:
                off_pos = next((i for i, msg in enumerate(bucket)
                                if id(msg) == own_off), None)
                if off_pos is not None:
                    at = min(at, off_pos)
            bucket.insert(at, onset)
        for msg in bucket:
            if tokens is not None and msg.type == 'note_on' and msg.velocity > 0:
                tok = tokens.get(id(msg))
                if tok is not None:
                    token_at[len(tr)] = tok
            tr.append(msg.copy(time=tick - prev))
            prev = tick
    if end_events:
        end_tick = max([prev, *(tick for tick, _ in end_events)])
        for _, msg in end_events:
            tr.append(msg.copy(time=end_tick - prev))
            prev = end_tick
    else:
        tr.append(mido.MetaMessage('end_of_track', time=0))
    return (tr, token_at) if tokens is not None else tr


def note_id(track_index: int, start_tick: int, pitch: int, channel: int,
             occurrence: int) -> str:
    """Stable note identity: entity attributes, never a message index.

    D-025 §3 / DESIGN 20261207-stable-note-id §2.2.  The id is built from the
    note's own attributes plus its occurrence inside a group of otherwise
    identical notes, so:

    * re-parsing the same bytes yields the same ids (unlike UUIDs);
    * editing velocity / duration keeps the id (those fields are not part of
      it), so a client can hold an id across several edits;
    * moving a note or changing its pitch gives it a new identity, because the
      note at the old position no longer exists;
    * two notes with identical (track, start, pitch, channel) stay distinct
      via `occurrence`.

    Nothing here depends on MIDI message indices, which is what keeps the door
    open for sampled regions to use the same identity scheme later.
    """
    return f'{track_index}:{start_tick}:{pitch}:{channel}:{occurrence}'


def _note_rec(ti: int, idx: int, track_name: str, channel: int, pitch: int,
              start: int, end: int, velocity: int,
              occurrence: int = 0) -> dict:
    return {'id': note_id(ti, start, pitch, channel, occurrence),
            'track_index': ti, 'track_name': track_name,
            'channel': channel, 'pitch': pitch, 'start_tick': start,
            'duration_ticks': end - start, 'velocity': velocity,
            # Internal only: where the pair lives in the event list, so the
            # writer can find it again.  Never sent to clients.
            'on_index': idx, 'off_index': None, 'occurrence': occurrence}


def scan_track(track, ti: int):
    """Single pairing rule for the whole product (D-025 §3, DESIGN §2.1).

    Returns (records, last_tick).  Each record is a dict with start_tick,
    end_tick, on_index, off_index (None when the note never got a note_off),
    channel, pitch, velocity, occurrence.

    Rules, in one place so the reader and the writer can never disagree again:

    * same (channel, pitch) note_on events go on a **stack**; a note_off closes
      the **top** of that stack (LIFO) — the behaviour of real synths, and the
      rule the Rust kernel already uses;
    * a note that never gets a note_off is closed at the track's last tick;
    * **nothing is dropped**: overlapping same-pitch notes are kept as separate
      notes, and a zero-length note (note_on and note_off at the same tick) is
      a legal note with duration 0.
    """
    tick, open_notes = 0, {}
    raw = []
    for mi, msg in enumerate(track):
        tick += msg.time
        if msg.type == 'note_on' and msg.velocity > 0:
            open_notes.setdefault((msg.channel, msg.note), []).append(
                (tick, msg.velocity, mi))
        elif _is_off(msg):
            key = (msg.channel, msg.note)
            stack = open_notes.get(key)
            if stack:
                st, vel, on_idx = stack.pop()
                raw.append((st, on_idx, tick, mi, msg.channel, msg.note, vel))
    for (ch, pitch), rest in open_notes.items():
        for st, vel, on_idx in rest:
            raw.append((st, on_idx, tick, None, ch, pitch, vel))

    # Occurrence disambiguates notes that share (track, start, pitch, channel).
    # Ordered by note_on position in the file so the result is deterministic
    # for identical bytes.
    raw.sort(key=lambda r: (r[0], r[1]))
    seen: dict[tuple, int] = {}
    out = []
    for st, on_idx, end, off_idx, ch, pitch, vel in raw:
        key = (st, pitch, ch)
        occ = seen.get(key, 0)
        seen[key] = occ + 1
        out.append({'start_tick': st, 'end_tick': end, 'on_index': on_idx,
                    'off_index': off_idx, 'channel': ch, 'pitch': pitch,
                    'velocity': vel, 'occurrence': occ})
    return out, tick


# Kept as a thin alias so existing call sites keep working.
def _scan(track, ti: int):
    return scan_track(track, ti)


def read_notes(path) -> dict:
    """Parse notes with a stable, attribute-derived id (see `note_id`).

    Ids no longer encode message indices, so editing one note no longer
    invalidates every id after it.  Overlapping same-pitch notes and
    zero-length notes are both preserved.
    """
    mid = mido.MidiFile(str(path))
    tracks = []
    for ti, tr in enumerate(mid.tracks):
        recs, _ = scan_track(tr, ti)
        notes = [_note_rec(ti, r['on_index'], tr.name or '', r['channel'],
                           r['pitch'], r['start_tick'], r['end_tick'],
                           r['velocity'], r['occurrence'])
                 for r in recs]
        for note, rec in zip(notes, recs):
            note['off_index'] = rec['off_index']
        if notes:
            tracks.append({'index': ti, 'name': tr.name or '', 'notes': notes})
    return {'tpb': mid.ticks_per_beat, 'type': mid.type, 'tracks': tracks}


def _normalize_patch(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise ValueError('patch must be an object')
    out = {
        'updates': list(patch.get('updates') or []),
        'deletes': [str(x) for x in (patch.get('deletes') or [])],
        'adds': list(patch.get('adds') or []),
        'track_edits': list(patch.get('track_edits') or []),
        'cc_edits': list(patch.get('cc_edits') or []),
        'meta_edits': dict(patch.get('meta_edits') or {}),
    }
    for key in ('updates', 'adds', 'track_edits'):
        for item in out[key]:
            if not isinstance(item, dict):
                raise ValueError(f'{key} entries must be objects')
    for item in out['updates']:
        if not item.get('id'):
            raise ValueError('every update needs an id')
        for f in NOTE_FIELDS:
            if f in item and not isinstance(item[f], (int, float)):
                raise ValueError(f'update {item["id"]}: {f} must be a number')
    for item in out['adds']:
        for f in ('track', 'start_tick', 'duration_ticks', 'pitch', 'velocity'):
            if f not in item:
                raise ValueError(f'every add needs {f}')
    for item in out['cc_edits']:
        if not isinstance(item, dict) or 'index' not in item or 'controller' not in item:
            raise ValueError('every cc_edit needs index, controller and points')
        if not isinstance(item.get('points'), list):
            raise ValueError('cc_edit.points must be a list of [tick, value]')
    if out['meta_edits'] and not isinstance(out['meta_edits'], dict):
        raise ValueError('meta_edits must be an object')
    return out



_KEY_BY_FIFTHS = ['Cb', 'Gb', 'Db', 'Ab', 'Eb', 'Bb', 'F', 'C',
                  'G', 'D', 'A', 'E', 'B', 'F#', 'C#']


def _lane_events(controller, value, channel):
    """One CC / pitch-bend event for (controller, 0..127 or 0..16383)."""
    if str(controller).upper() == 'PB':
        return mido.Message('pitchwheel', channel=channel,
                            pitch=max(-8192, min(8191, int(value) - 8192)), time=0)
    c = max(0, min(127, int(controller)))
    v = max(0, min(127, int(value)))
    return mido.Message('control_change', channel=channel, control=c, value=v, time=0)


def _apply_cc_edits(cc_edits, flat_by_track):
    """Replace one controller lane on one track with the given points."""
    touched = set()
    for item in cc_edits:
        ti = int(item['index'])
        flat = flat_by_track.get(ti)
        if flat is None:
            raise ValueError(f'cc_edit: track index {ti} out of range')
        controller = item['controller']
        is_pb = str(controller).upper() == 'PB'
        ch = int(item.get('channel', _dominant_channel(flat)))
        if is_pb:
            keep = [p for p in flat if p[1].type != 'pitchwheel' or p[1].channel != ch]
        else:
            c = int(controller)
            keep = [p for p in flat
                    if not (p[1].type == 'control_change' and p[1].channel == ch
                            and p[1].control == c)]
        points = []
        for pair in item['points']:
            try:
                tick, value = int(pair[0]), int(pair[1])
            except (TypeError, IndexError, ValueError):
                raise ValueError('cc_edit points must be [tick, value] pairs')
            points.append((max(0, tick), value))
        points.sort(key=lambda p: p[0])
        for tick, value in points:
            keep.append([tick, _lane_events(controller, value, ch)])
        flat_by_track[ti] = keep
        touched.add(ti)
    return len(touched)


def _apply_meta_edits(meta, flat_by_track):
    """Replace whole event families (tempo / time sig / markers / key)."""
    if not meta:
        return 0
    kinds = {
        'tempo': 'set_tempo',
        'time_signatures': 'time_signature',
        'markers': 'marker',
        'key_signatures': 'key_signature',
    }
    if not flat_by_track:
        return 0
    host = 0
    applied = 0
    for key, msg_type in kinds.items():
        if key not in meta:
            continue
        entries = meta[key] or []
        for ti, flat in flat_by_track.items():
            flat_by_track[ti] = [p for p in flat if p[1].type != msg_type]
        host_flat = flat_by_track[host]
        for e in entries:
            if not isinstance(e, dict):
                raise ValueError(f'{key} entries must be objects')
            tick = max(0, int(e.get('tick') or 0))
            if key == 'tempo':
                if 'bpm' not in e:
                    raise ValueError('tempo entry needs bpm')
                bpm = float(e['bpm'])
                if bpm <= 0:
                    raise ValueError('tempo must be > 0')
                msg = mido.MetaMessage('set_tempo', tempo=round(60e6 / bpm), time=0)
            elif key == 'time_signatures':
                if 'numerator' not in e or 'denominator' not in e:
                    raise ValueError('time_signature entry needs numerator and denominator')
                num = int(e['numerator'])
                den = int(e['denominator'])
                if num <= 0 or den <= 0:
                    raise ValueError('time_signature numerator/denominator must be > 0')
                msg = mido.MetaMessage('time_signature', numerator=num,
                                       denominator=den, time=0)
            elif key == 'markers':
                if not isinstance(e.get('text'), str):
                    raise ValueError('marker entry needs a text string')
                msg = mido.MetaMessage('marker', text=e['text'][:120], time=0)
            else:
                if type(e.get('fifths')) is not int or not -7 <= e['fifths'] <= 7:
                    raise ValueError('key_signature fifths must be an integer in -7..7')
                name = _KEY_BY_FIFTHS[e['fifths'] + 7]
                msg = mido.MetaMessage('key_signature', key=name, time=0)
            host_flat.append([tick, msg])
            applied += 1
    return applied

def save_patch(src, patch, out_path) -> dict:
    """Apply one all-or-nothing patch and write a NEW file.

    The source is never opened for writing. On any validation error nothing is
    written — a half-saved file would silently lose the human's edits.
    """
    raw, counts, id_changes = prepare_patch(Path(src).read_bytes(), patch)
    res = write_new_midi(out_path, raw, counts)
    res.update(id_changes)
    return res


def prepare_patch(source: bytes, patch: dict) -> tuple[bytes, dict, dict]:
    """Validate and serialize without opening any output path.

    Returns ``(raw_bytes, counts, id_changes)``.  ``id_changes`` is
    ``{'id_map': {old_id: new_id}, 'added_ids': [...], 'deleted_ids': [...]}``
    so a caller that keeps note-keyed state (a sample sidecar) can migrate it
    in the same request.  Apply ``deleted_ids`` first, then ``id_map``.
    """
    p = _normalize_patch(patch)
    mid = mido.MidiFile(file=io.BytesIO(source))
    n_tracks = len(mid.tracks)

    # --- index every note in the file -------------------------------
    # One pairing rule for reader and writer (scan_track), so there is nothing
    # left to cross-check: an id that exists here is the same note the browser
    # sees.  The former "overlap ambiguously" refusal existed only to hide the
    # two parsers disagreeing; with a single rule it would reject notes that are
    # perfectly editable, so it is gone (DESIGN §2.3).
    index: dict[str, tuple[int, int, int | None, int, int, int, int]] = {}
    flat_by_track: dict[int, list[list]] = {}
    token_by_index: dict[int, dict[int, str]] = {}
    token_by_msg: dict[int, object] = {}
    for ti, tr in enumerate(mid.tracks):
        flat = _flatten(tr)
        flat_by_track[ti] = flat
        token_by_index[ti] = {}
        recs, _ = scan_track(tr, ti)
        for r in recs:
            nid = note_id(ti, r['start_tick'], r['pitch'], r['channel'],
                          r['occurrence'])
            index[nid] = (ti, r['on_index'], r['off_index'], r['start_tick'],
                          r['end_tick'], r['pitch'], r['velocity'])
            token_by_index[ti][r['on_index']] = nid
            # _flatten copies messages, so tag the copy the writer will move.
            token_by_msg[id(flat[r['on_index']][1])] = nid

    pairs: dict[int, int] = {}
    for ti, on_idx, off_idx, *_rest in index.values():
        if off_idx is not None:
            on_id = id(flat_by_track[ti][on_idx][1])
            off_id = id(flat_by_track[ti][off_idx][1])
            pairs[on_id] = off_id
            pairs[off_id] = on_id

    ids_to_check = [str(e['id']) for e in p['updates']] + list(p['deletes'])
    unknown = [i for i in ids_to_check if i not in index]
    if unknown:
        raise ValueError(f'{len(unknown)} note id(s) not in this MIDI '
                         f'(e.g., {", ".join(unknown[:5])}); refusing to save a partial file')
    for a in p['adds']:
        ti = int(a['track'])
        if not (0 <= ti < n_tracks):
            raise ValueError(f'add: track index {ti} out of range (0..{n_tracks - 1})')

    # Note IDs are indices into the original event lists. Resolve all edits
    # using those indices before any operation that removes/reorders events.
    moved_ons: set[int] = set()
    moved_offs: set[int] = set()
    edited_tracks = _apply_notes(p, index, flat_by_track, moved_ons, moved_offs,
                                 token_by_msg)

    # --- track-level edits (rename / instrument / channel / mixer) ---
    touched: set[int] = set()
    for te in p['track_edits']:
        if 'index' not in te:
            raise ValueError('track_edits entries need index')
        ti = int(te['index'])
        if not (0 <= ti < n_tracks):
            raise ValueError(f'track_edits: index {ti} out of range')
        touched.add(ti)
        flat = flat_by_track[ti]
        if 'name' in te:
            # drop any existing track_name, put the new one at tick 0
            flat[:] = [[t, m] for (t, m) in flat if m.type != 'track_name']
            flat.append([0, mido.MetaMessage('track_name', name=str(te['name'])[:120], time=0)])
        if 'channel' in te:
            ch = max(0, min(15, int(te['channel'])))
            for pair in flat:
                if hasattr(pair[1], 'channel'):
                    pair[1].channel = ch
        if 'program' in te:
            prog = max(0, min(127, int(te['program'])))
            ch = int(te.get('channel', _dominant_channel(flat)))
            for pair in flat:
                if pair[1].type == 'program_change' and pair[1].channel == ch:
                    pair[1].program = prog
                    break
            else:
                program = [0, mido.Message('program_change', channel=ch,
                                           program=prog, time=0)]
                bank_end = max((i + 1 for i, (tick, msg) in enumerate(flat)
                                if tick == 0 and msg.type == 'control_change'
                                and msg.channel == ch and msg.control in (0, 32)), default=0)
                flat.insert(bank_end, program)
        for cc, key, lo, hi in ((7, 'volume', 0, 127), (10, 'pan', 0, 127)):
            if key in te:
                val = max(lo, min(hi, int(te[key])))
                ch = int(te.get('channel', _dominant_channel(flat)))
                for pair in flat:
                    m = pair[1]
                    if m.type == 'control_change' and m.channel == ch and m.control == cc:
                        m.value = val
                        break
                else:
                    flat.append([0, mido.Message('control_change', channel=ch,
                                                 control=cc, value=val, time=0)])

    # --- controller lanes and file-wide meta -------------------------
    cc_tracks = _apply_cc_edits(p['cc_edits'], flat_by_track)
    meta_count = _apply_meta_edits(p['meta_edits'], flat_by_track)

    # --- rebuild -----------------------------------------------------
    new_tracks = []
    token_at_by_track: dict[int, dict[int, object]] = {}
    for ti, tr in enumerate(mid.tracks):
        if flat_by_track[ti] == _flatten(tr):
            new_tracks.append(tr)
            token_at_by_track[ti] = dict(token_by_index[ti])
        else:
            packed, token_at = _pack(flat_by_track[ti], moved_ons, moved_offs,
                                     token_by_msg, pairs)
            new_tracks.append(packed)
            token_at_by_track[ti] = token_at
    mid.tracks = new_tracks
    buf = io.BytesIO()
    mid.save(file=buf)
    counts = {**edited_tracks, 'cc_tracks': cc_tracks,
              'meta_events': meta_count, 'track_edits': len(touched),
              'tracks_touched': len(touched | {int(a['track']) for a in p['adds']})}
    return buf.getvalue(), counts, _id_changes(mid, token_at_by_track, index)


def _id_changes(mid, token_at_by_track, previous_index):
    """Old id -> new id, plus the notes that appeared or disappeared.

    Identity comes from the token attached to each note-on, never from
    attribute matching: two notes with the same (track, start, pitch, channel)
    differ only by occurrence, and a deleted twin shifts the survivor's id.
    """
    id_map: dict[str, str] = {}
    added: dict[int, str] = {}
    for ti, tr in enumerate(mid.tracks):
        recs, _ = scan_track(tr, ti)
        lookup = token_at_by_track.get(ti, {})
        for r in recs:
            nid = note_id(ti, r['start_tick'], r['pitch'], r['channel'],
                          r['occurrence'])
            tok = lookup.get(r['on_index'])
            if tok is None:
                continue
            if isinstance(tok, tuple):
                added[int(tok[1])] = nid
            else:
                id_map[str(tok)] = nid
    return {'id_map': id_map,
            'added_ids': [added[i] for i in sorted(added)],
            'deleted_ids': [old for old in previous_index if old not in id_map]}


def write_new_midi(out_path, raw: bytes, counts: dict) -> dict:
    """Publish a complete file exclusively; never overwrite any MIDI."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open('xb') as f:
        try:
            f.write(raw)
            f.flush()
        except OSError:
            f.close()
            out_path.unlink(missing_ok=True)
            raise
    return {'ok': True, 'path': str(out_path), 'bytes': len(raw), **counts}


def _apply_notes(p, index, flat_by_track, moved_ons, moved_offs, token_by_msg=None):
    # Project the final note-event set before mutation. Include every update,
    # delete, add, and track-channel rewrite so validation is order-independent
    # and matches the writer's eventual channel/pitch/tick values.
    deleted_ids = {str(nid) for nid in p['deletes']}
    replaced = {}
    planned = []
    final_track_channels = {}
    for te in p['track_edits']:
        if 'channel' in te:
            final_track_channels[int(te['index'])] = max(0, min(15, int(te['channel'])))

    for nid in deleted_ids:
        ti, on_idx, off_idx = index[nid][0], index[nid][1], index[nid][2]
        replaced.setdefault(ti, set()).add(on_idx)
        if off_idx is not None:
            replaced[ti].add(off_idx)
    for e in p['updates']:
        nid = str(e['id'])
        if nid in deleted_ids:
            continue
        ti, on_idx, off_idx, st, end, old_pitch, vel = index[nid]
        flat = flat_by_track[ti]
        m_on = flat[on_idx][1]
        if m_on is None:
            continue
        replaced.setdefault(ti, set()).add(on_idx)
        if off_idx is not None:
            replaced[ti].add(off_idx)
        new_start = max(0, int(e.get('start_tick', st)))
        if 'duration_ticks' in e:
            new_dur = max(0, int(e['duration_ticks']))
        else:
            new_dur = max(0, end - st)
        if new_dur == 0 and new_start != st:
            new_dur = 1   # a moved zero-length note would lose its off in the packer
        new_pitch = max(0, min(127, int(e.get('pitch', old_pitch))))
        channel = final_track_channels.get(ti, m_on.channel)
        planned.append((ti, on_idx, off_idx, channel, new_start,
                        new_start + new_dur, new_pitch, new_pitch != old_pitch))

    # Determine each add's actual channel after deletes and track_edits, using
    # the same dominant-channel rule as the later mutation pass.
    deleted_indices = {}
    for nid in deleted_ids:
        ti, on_idx, off_idx = index[nid][0], index[nid][1], index[nid][2]
        deleted_indices.setdefault(ti, set()).add(on_idx)
        if off_idx is not None:
            deleted_indices[ti].add(off_idx)
    add_plans = []
    dominant_states = {}
    for ti in {int(add['track']) for add in p['adds']}:
        dominant_flat = [[tick, msg.copy(time=0)]
                         for i, (tick, msg) in enumerate(flat_by_track[ti])
                         if i not in deleted_indices.get(ti, set()) and msg is not None]
        if ti in final_track_channels:
            ch = final_track_channels[ti]
            for pair in dominant_flat:
                if hasattr(pair[1], 'channel'):
                    pair[1].channel = ch
        dominant_states[ti] = dominant_flat

    for add_idx, add in enumerate(p['adds']):
        ti = int(add['track'])
        dominant_flat = dominant_states[ti]
        add_channel = int(add.get('channel', _dominant_channel(dominant_flat)))
        add_channel = max(0, min(15, add_channel))
        # Track edits run after adds in the writer and rewrite every channel-
        # bearing message, including explicitly-channelled new notes.
        add_channel = final_track_channels.get(ti, add_channel)
        start = max(0, int(add['start_tick']))
        duration = max(1, int(add['duration_ticks']))
        pitch = max(0, min(127, int(add['pitch'])))
        add_plans.append((ti, len(flat_by_track[ti]) + add_idx, add_channel,
                          start, start + duration, pitch))
        # The writer appends each add before choosing the next default channel;
        # project this note-on so later implicit-channel adds see the same mix.
        dominant_flat.extend((
            [start, mido.Message('note_on', channel=add_channel, note=pitch,
                                 velocity=max(1, min(127, int(add['velocity']))), time=0)],
            [start + duration, mido.Message('note_off', channel=add_channel,
                                            note=pitch, velocity=0, time=0)],
        ))

    final_events = []
    for ti, flat in flat_by_track.items():
        for i, (tick, msg) in enumerate(flat):
            if i in replaced.get(ti, set()) or msg is None:
                continue
            if msg.type == 'note_on' and msg.velocity > 0:
                kind = 'on'
            elif _is_off(msg):
                kind = 'off'
            else:
                continue
            channel = final_track_channels.get(ti, msg.channel)
            final_events.append((ti, tick, channel, msg.note, i, kind))
    for ti, on_idx, off_idx, channel, start, end, pitch, retuned in planned:
        final_events.append((ti, start, channel, pitch, on_idx, 'on'))
        if off_idx is not None:
            final_events.append((ti, end, channel, pitch, off_idx, 'off'))
    for ti, token, channel, start, end, pitch in add_plans:
        final_events.append((ti, start, channel, pitch, token, 'on'))
        final_events.append((ti, end, channel, pitch, token, 'off'))

    for ti, on_idx, off_idx, channel, start, end, pitch, retuned in planned:
        if not retuned:
            continue
        for boundary in (start, end):
            collision = any(event_ti == ti and tick == boundary
                            and event_channel == channel and event_pitch == pitch
                            and not ((event_idx == on_idx and kind == 'on')
                                     or (off_idx is not None and event_idx == off_idx
                                         and kind == 'off'))
                            for event_ti, tick, event_channel, event_pitch, event_idx, kind
                            in final_events)
            if collision:
                raise ValueError('pitch change collides with same-tick events at the target pitch')

    # --- deletes -----------------------------------------------------
    deleted = 0
    for nid in p['deletes']:
        ti, on_idx, off_idx = index[nid][0], index[nid][1], index[nid][2]
        flat = flat_by_track[ti]
        for i in (on_idx, off_idx):
            if i is not None and i < len(flat):
                flat[i] = [flat[i][0], None]
        deleted += 1

    # --- updates -----------------------------------------------------
    updated = 0
    for e in p['updates']:
        ti, on_idx, off_idx, st, end, pitch, vel = index[str(e['id'])]
        flat = flat_by_track[ti]
        m_on = flat[on_idx][1]
        if m_on is None:          # deleted in the same patch; update is moot
            continue
        new_start = max(0, int(e.get('start_tick', st)))
        if 'duration_ticks' in e:
            new_dur = max(0, int(e['duration_ticks']))
        else:
            new_dur = max(0, end - st)
        if new_dur == 0 and new_start != st:
            new_dur = 1   # a moved zero-length note would lose its off in the packer
        new_pitch = max(0, min(127, int(e.get('pitch', pitch))))
        new_vel = int(e.get('velocity', vel))
        m_on.note = new_pitch
        m_on.velocity = max(1, min(127, new_vel))
        if new_start != st:
            moved_ons.add(id(m_on))
        flat[on_idx][0] = new_start
        if off_idx is not None and flat[off_idx][1] is not None:
            m_off = flat[off_idx][1]
            m_off.note = m_on.note
            new_end = new_start + new_dur
            flat[off_idx][0] = new_end
            if new_end != end or m_on.note != pitch:
                moved_offs.add(id(m_off))
        updated += 1

    # --- adds --------------------------------------------------------
    added = 0
    for add_idx, a in enumerate(p['adds']):
        ti = int(a['track'])
        ch = int(a.get('channel', _dominant_channel(flat_by_track[ti])))
        ch = max(0, min(15, ch))
        st = max(0, int(a['start_tick']))
        dur = max(1, int(a['duration_ticks']))
        pitch = max(0, min(127, int(a['pitch'])))
        vel = max(1, min(127, int(a['velocity'])))
        flat = flat_by_track[ti]
        on = mido.Message('note_on', channel=ch, note=pitch, velocity=vel, time=0)
        off = mido.Message('note_off', channel=ch, note=pitch, velocity=0, time=0)
        if token_by_msg is not None:
            token_by_msg[id(on)] = ('add', add_idx)
        moved_ons.add(id(on))
        moved_offs.add(id(off))
        flat.extend(([st, on], [st + dur, off]))
        added += 1

    for ti, flat in flat_by_track.items():
        flat_by_track[ti] = [pair for pair in flat if pair[1] is not None]
    return {'updated': updated, 'added': added, 'deleted': deleted}


def _dominant_channel(flat: list[list]) -> int:
    counts: dict[int, int] = {}
    for _, m in flat:
        if m is not None and m.type == 'note_on' and m.velocity > 0:
            counts[m.channel] = counts.get(m.channel, 0) + 1
    if not counts:
        for _, m in flat:
            if m is not None and hasattr(m, 'channel'):
                counts[m.channel] = counts.get(m.channel, 0) + 1
    if not counts:
        return 0
    if counts.get(9) and counts[9] * 2 >= sum(counts.values()):
        return 9
    return max(counts.items(), key=lambda kv: (kv[1], -kv[0]))[0]


def save_edited(src, edits: list[dict], out_path) -> dict:
    """Backwards-compatible wrapper: a list of updates is just a patch."""
    res = save_patch(src, {'updates': edits}, out_path)
    res['applied'] = res['updated']
    return res


def log_edit(data_dir: Path, record: dict) -> None:
    log = Path(data_dir) / 'edit_log.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('a', encoding='utf-8') as f:
        f.write(json.dumps({**record, 'at': time.time()}, ensure_ascii=False) + '\n')
