"""Session-local MIDI suggestions. Only the Studio writer publishes a version."""
from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass

import mido

from . import midi
from .edit import NOTE_FIELDS, prepare_patch

MAX_PENDING = 16
MAX_FINISHED = 64
MAX_MIDI_BYTES = 4 * 1024 * 1024
PREVIEW_SECONDS = 8
PREVIEW_NOTES = 256


@dataclass
class Proposal:
    info: dict
    source_hash: str
    raw: bytes


def stage(source: bytes, patch: dict) -> tuple[bytes, dict, dict]:
    fields = {'updates', 'adds', 'deletes'}
    if not isinstance(patch, dict) or set(patch) - fields:
        raise ValueError('a proposal supports only note updates, adds and deletes')
    if any(not isinstance(items, list) for items in patch.values()):
        raise ValueError('each patch field must be an array')
    if not 0 < sum(map(len, patch.values())) <= 10000:
        raise ValueError('a proposal must contain 1–10000 note changes')
    ranges = {'pitch': (0, 127), 'velocity': (1, 127), 'channel': (0, 15),
              'track': (0, 65534), 'start_tick': (0, 0x0FFFFFFF),
              'duration_ticks': (1, 0x0FFFFFFF)}
    for key in ('updates', 'adds'):
        allowed = set(NOTE_FIELDS) | ({'id'} if key == 'updates' else {'track', 'channel'})
        for item in patch.get(key, []):
            if not isinstance(item, dict) or set(item) - allowed:
                raise ValueError(f'invalid {key} entry')
            for name, value in item.items():
                if name == 'id':
                    continue
                lo, hi = ranges[name]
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
    raw, counts = prepare_patch(source, patch)
    if len(raw) > MAX_MIDI_BYTES:
        raise ValueError('staged MIDI is too large')
    staged = mido.MidiFile(file=io.BytesIO(raw))
    if _overlaps(staged) - _overlaps(src):
        raise ValueError('the patch creates overlapping notes on the same channel and pitch')
    after = midi.document(staged)
    old, new = (_notes(doc) for doc in (before, after))
    old_counts, new_counts = Counter(old), Counter(new)
    changed = (old_counts - new_counts) | (new_counts - old_counts)
    if not changed:
        raise ValueError('the patch makes no audible note changes')
    first = min(n[0] for n in changed)
    start = max(0, first - 0.35)
    end = start + PREVIEW_SECONDS

    def excerpt(rows):
        out = []
        for t, d, p, v, _ in rows:
            if t < end and t + d > start:
                at = max(t, start)
                out.append([round(at - start, 4), round(min(t+d, end) - at, 4), p, v])
        return out

    a, b = excerpt(old), excerpt(new)
    return raw, counts, {'before': a[:PREVIEW_NOTES], 'after': b[:PREVIEW_NOTES],
                         'start': round(start, 3), 'seconds': PREVIEW_SECONDS,
                         'partial': max(n[0]+n[1] for n in changed) > end
                                    or max(len(a), len(b)) > PREVIEW_NOTES}


def _overlaps(mid):
    overlaps = Counter()
    for ti, track in enumerate(mid.tracks):
        tick, active = 0, {}
        for msg in track:
            tick += msg.time
            if msg.type not in ('note_on', 'note_off'):
                continue
            key = (msg.channel, msg.note)
            if msg.type == 'note_on' and msg.velocity:
                if active.get(key):
                    overlaps[(ti, *key, tick)] += 1
                active[key] = active.get(key, 0) + 1
            elif active.get(key):
                active[key] -= 1
    return overlaps


def _notes(doc):
    return sorted((n[0], n[1], n[2], n[3], track['index'])
                  for track in doc['tracks'] for n in track['notes'])
