"""Session-local MIDI suggestions. Only the Studio writer publishes a version."""
from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass

import mido

from . import midi
from .edit import NOTE_FIELDS, prepare_patch, scan_track

MAX_PENDING = 16
MAX_FINISHED = 64
MAX_MIDI_BYTES = 4 * 1024 * 1024
PREVIEW_SECONDS = 8
PREVIEW_NOTES = 256
NOTE_RANGES = {'pitch': (0, 127), 'velocity': (1, 127), 'channel': (0, 15),
               'track': (0, 65534), 'start_tick': (0, 0x0FFFFFFF),
               'duration_ticks': (1, 0x0FFFFFFF)}


@dataclass
class Proposal:
    info: dict
    source_hash: str
    raw: bytes
    id_changes: dict


def stage(source: bytes, patch: dict) -> tuple[bytes, dict, dict, dict]:
    fields = {'updates', 'adds', 'deletes', 'track_edits', 'cc_edits', 'meta_edits'}
    if not isinstance(patch, dict) or set(patch) - fields:
        raise ValueError('a proposal supports notes, track_edits, cc_edits and meta_edits')
    for key, items in patch.items():
        if key == 'meta_edits':
            continue
        if not isinstance(items, list):
            raise ValueError(f'{key} must be an array')
    if not 0 < sum(map(len, patch.values())) <= 10000:
        raise ValueError('a proposal must contain 1–10000 changes')
    allowed_track = {'index', 'name', 'program', 'channel', 'volume', 'pan'}
    for te in patch.get('track_edits') or []:
        if not isinstance(te, dict) or set(te) - allowed_track:
            raise ValueError('invalid track_edits entry')
        if type(te.get('index')) is not int or te['index'] < 0:
            raise ValueError('track_edits entry needs a non-negative integer index')
        if not any(k in te for k in ('name', 'program', 'channel', 'volume', 'pan')):
            raise ValueError('track_edits entry changes nothing')
        for name, lo, hi in (('program', 0, 127), ('channel', 0, 15),
                             ('volume', 0, 127), ('pan', 0, 127)):
            if name in te and (type(te[name]) is not int or not lo <= te[name] <= hi):
                raise ValueError(f'{name} must be an integer in {lo}..{hi}')
        if 'name' in te and not isinstance(te['name'], str):
            raise ValueError('track name must be a string')
    if not isinstance(patch.get('cc_edits') or [], list):
        raise ValueError('cc_edits must be an array')
    for ce in patch.get('cc_edits') or []:
        if not isinstance(ce, dict):
            raise ValueError('invalid cc_edits entry')
        if type(ce.get('index')) is not int or ce['index'] < 0:
            raise ValueError('cc_edits entry needs a non-negative integer index')
        ctl = ce.get('controller')
        if not ((isinstance(ctl, str) and ctl.upper() == 'PB')
                or (type(ctl) is int and 0 <= ctl <= 127)):
            raise ValueError('cc_edits controller must be 0..127 or PB')
        if not isinstance(ce.get('points'), list):
            raise ValueError('cc_edits points must be an array')
    meta = patch.get('meta_edits') or {}
    if not isinstance(meta, dict):
        raise ValueError('meta_edits must be an object')
    allowed_meta = {'tempo', 'time_signatures', 'markers', 'key_signatures'}
    if set(meta) - allowed_meta:
        raise ValueError('meta_edits supports tempo/time_signatures/markers/key_signatures')
    for value in meta.values():
        if not isinstance(value, list):
            raise ValueError('each meta_edits field must be an array')
    for key in ('updates', 'adds'):
        allowed = set(NOTE_FIELDS) | ({'id'} if key == 'updates' else {'track', 'channel'})
        for item in patch.get(key, []):
            if not isinstance(item, dict) or set(item) - allowed:
                raise ValueError(f'invalid {key} entry')
            for name, value in item.items():
                if name == 'id':
                    continue
                lo, hi = NOTE_RANGES[name]
                if type(value) is not int or not lo <= value <= hi:
                    raise ValueError(f'{name} must be an integer in {lo}..{hi}')
    if any(not isinstance(n, str) for n in patch.get('deletes', [])):
        raise ValueError('deletes must contain note IDs')
    ids = [item.get('id') for item in patch.get('updates', [])] + patch.get('deletes', [])
    if any(not isinstance(n, str) or not n for n in ids) or len(set(ids)) != len(ids):
        raise ValueError('each affected existing note needs a unique ID')

    src = mido.MidiFile(file=io.BytesIO(source))
    before = midi.document(src)
    if before['type'] == 2:
        raise ValueError('independent-track MIDI is not supported')
    raw, counts, id_changes = prepare_patch(source, patch)
    if len(raw) > MAX_MIDI_BYTES:
        raise ValueError('staged MIDI is too large')
    staged = mido.MidiFile(file=io.BytesIO(raw))
    before_peak = _peak_overlap(src)
    after_peak = _peak_overlap(staged)
    if any(count > max(1, before_peak.get(key, 0))
           for key, count in after_peak.items()):
        raise ValueError('the patch creates overlapping notes on the same channel and pitch')
    after = midi.document(staged)
    old, new = (_notes(doc) for doc in (before, after))
    old_counts, new_counts = Counter(old), Counter(new)
    changed = (old_counts - new_counts) | (new_counts - old_counts)
    track_keys = ('name', 'channel', 'program', 'volume', 'pan')
    before_tracks = {t['index']: t for t in before['tracks']}
    after_tracks = {t['index']: t for t in after['tracks']}
    track_changes = []
    for ti in sorted(set(before_tracks) | set(after_tracks)):
        old_track = before_tracks.get(ti, {})
        new_track = after_tracks.get(ti, {})
        diff = {k: [old_track.get(k), new_track.get(k)]
                for k in track_keys if old_track.get(k) != new_track.get(k)}
        if diff:
            track_changes.append({'index': ti, 'changes': diff})
    cc_changes = []
    before_cc = {t['index']: t.get('cc') or {} for t in before['tracks']}
    after_cc = {t['index']: t.get('cc') or {} for t in after['tracks']}
    for ti in sorted(set(before_cc) | set(after_cc)):
        bcc = before_cc.get(ti, {})
        acc = after_cc.get(ti, {})
        for controller in sorted(set(bcc) | set(acc), key=str):
            bp = bcc.get(controller) or []
            ap = acc.get(controller) or []
            if bp != ap:
                cc_changes.append({'track': ti, 'controller': controller,
                                   'before_points': len(bp), 'after_points': len(ap)})
    meta_changes = {}
    for prop_key, doc_key in (('tempo', 'tempos'),
                              ('time_signatures', 'time_signatures'),
                              ('markers', 'markers'),
                              ('key_signatures', 'key_signatures')):
        bval = before.get(doc_key) or []
        aval = after.get(doc_key) or []
        if bval != aval:
            info = {'before': len(bval), 'after': len(aval)}
            if prop_key == 'tempo':
                info['before_bpm'] = round(bval[0][1], 2) if bval else None
                info['after_bpm'] = round(aval[0][1], 2) if aval else None
            meta_changes[prop_key] = info
    if not changed and not track_changes and not cc_changes and not meta_changes:
        raise ValueError('the patch makes no audible, track, CC or meta changes')

    def excerpt(rows):
        out = []
        for t, d, p, v, _ in rows:
            if t < end and t + d > start:
                at = max(t, start)
                out.append([round(at - start, 4), round(min(t+d, end) - at, 4), p, v])
        return out

    if changed:
        first = min(n[0] for n in changed)
        start = max(0, first - 0.35)
        end = start + PREVIEW_SECONDS
        a, b = excerpt(old), excerpt(new)
        partial = (max(n[0] + n[1] for n in changed) > end
                   or max(len(a), len(b)) > PREVIEW_NOTES)
    else:
        start, end, a, b, partial = 0.0, PREVIEW_SECONDS, [], [], False
    return raw, counts, {'before': a[:PREVIEW_NOTES], 'after': b[:PREVIEW_NOTES],
                         'start': round(start, 3), 'seconds': PREVIEW_SECONDS,
                         'partial': partial, 'track_changes': track_changes,
                         'cc_changes': cc_changes, 'meta_changes': meta_changes}, id_changes


def _peak_overlap(mid):
    """Highest number of simultaneous notes per (channel, pitch).

    Presence is what a synth hears, so the key is global (not per track) and
    the onset tick does not matter: moving an existing overlap group keeps the
    peak, while adding a note that overlaps an existing one raises it.  This
    replaces the old absolute-onset-tick counter, which refused whole-group
    moves and missed cross-track overlaps (rev-cowrite O-1/O-2).
    """
    events: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for ti, track in enumerate(mid.tracks):
        recs, _ = scan_track(track, ti)
        for r in recs:
            if r['end_tick'] <= r['start_tick']:
                continue
            key = (r['channel'], r['pitch'])
            events.setdefault(key, []).extend(
                ((r['start_tick'], 1), (r['end_tick'], -1)))
    peak: dict[tuple[int, int], int] = {}
    for key, points in events.items():
        points.sort()  # note-off (-1) sorts before note-on (+1) at the same tick
        current = high = 0
        for _, delta in points:
            current += delta
            high = max(high, current)
        peak[key] = high
    return peak


def _notes(doc):
    return sorted((n[0], n[1], n[2], n[3], track['index'])
                  for track in doc['tracks'] for n in track['notes'])
