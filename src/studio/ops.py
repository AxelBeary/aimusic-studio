"""One operation layer, three faces: HTTP API, CLI, MCP.

Why this exists
---------------
The browser can transpose a selection, the CLI should be able to do the same to
a whole track, and an agent drives both through MCP. If each face re-implements
"transpose", they drift. So every face calls this module, and this module calls
the pure functions in studio.transform.

Data shape: a note is a plain dict

    {"id", "pitch", "start_tick", "duration_ticks", "velocity", "track", "channel"}

which is exactly what the browser document carries (see midi.py), so a
selection can travel UI -> server -> UI without a translation layer.
"""
from __future__ import annotations

from . import theory, transform

NOTE_KEYS = ('id', 'pitch', 'start_tick', 'duration_ticks', 'velocity',
             'track', 'channel')


def notes_from_doc(doc: dict) -> list[dict]:
    """Flatten a midi.py document into editable note dicts (absolute ticks)."""
    out = []
    for t in doc.get('tracks') or []:
        idx = int(t.get('index', 0))
        ch = int(t.get('channel', 0))
        for n in t.get('notes') or []:
            out.append({'id': n[4], 'pitch': int(n[2]), 'start_tick': int(n[5]),
                        'duration_ticks': int(n[6]), 'velocity': int(n[3]),
                        'track': idx, 'channel': ch})
    return out


def track_meta(doc: dict) -> dict[int, dict]:
    return {int(t.get('index', 0)): t for t in doc.get('tracks') or []}


def select(doc: dict, *, tracks=None, programs=None, categories=None,
           name_contains=None, is_drum=None, pitch_lo=None, pitch_hi=None,
           tick_lo=None, tick_hi=None, vel_lo=None, vel_hi=None) -> list[dict]:
    """Pick notes by track / instrument / pitch / time / velocity.

    Instrument filtering matches the GM program of the note's track, which is
    what "show me only the strings" means in practice.
    """
    notes = notes_from_doc(doc)
    meta = track_meta(doc)
    keep_tracks = None
    if tracks is not None:
        keep_tracks = {int(t) for t in tracks}
    filtered = []
    for n in notes:
        m = meta.get(n['track'], {})
        if keep_tracks is not None and n['track'] not in keep_tracks:
            continue
        if programs is not None and int(m.get('program', 0)) not in {int(p) for p in programs}:
            continue
        if categories is not None and str(m.get('category', '')) not in set(categories):
            continue
        if name_contains and name_contains.lower() not in str(m.get('name', '')).lower():
            continue
        if is_drum is not None and bool(m.get('is_drum', False)) != bool(is_drum):
            continue
        filtered.append(n)
    return transform.filter_notes(
        filtered, pitch_lo=pitch_lo, pitch_hi=pitch_hi,
        tick_lo=tick_lo, tick_hi=tick_hi, vel_lo=vel_lo, vel_hi=vel_hi)


def apply(notes: list[dict], op: str, **params) -> list[dict]:
    """Run one named transform (note ops first, then the theory ops)."""
    try:
        return transform.apply_op(op, notes, **params)
    except ValueError:
        return theory.apply_op(op, notes, **params)


def diff(before: list[dict], after: list[dict]) -> dict:
    """Turn 'list before' + 'list after' into a save_patch fragment.

    Handles all three kinds of change at once: changed fields -> updates,
    ids that disappeared -> deletes, ids that appear -> adds (a duplicated
    note has id None, so it always shows up as an add).
    """
    b = {n['id']: n for n in before if n.get('id')}
    updates, adds = [], []
    seen = set()
    for n in after:
        nid = n.get('id')
        if nid and nid in b:
            seen.add(nid)
            old = b[nid]
            upd = {'id': nid}
            for f in ('pitch', 'start_tick', 'duration_ticks', 'velocity'):
                if int(old[f]) != int(n[f]):
                    upd[f] = int(n[f])
            if len(upd) > 1:
                updates.append(upd)
        else:
            adds.append({'track': int(n['track']), 'start_tick': int(n['start_tick']),
                         'duration_ticks': int(n['duration_ticks']),
                         'pitch': int(n['pitch']), 'velocity': int(n['velocity']),
                         'channel': int(n.get('channel', 0))})
    deletes = [nid for nid in b if nid not in seen]
    return {'updates': updates, 'adds': adds, 'deletes': deletes}


def op_menu() -> list[dict]:
    """What the UI/MCP can offer, straight from transform.OPS."""
    merged = dict(transform.OPS)
    merged.update(theory.OPS)
    return [{'name': k, 'help': v} for k, v in sorted(merged.items())]
