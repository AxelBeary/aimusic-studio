"""Music markers: a human points at a span and leaves one instruction.

Why this exists: an agent editing MIDI usually receives either a whole file or
a bare list of notes.  A marker carries the *musical* context the human already
has in their head (key, chords per bar, scale degrees, range, velocity, bar/beat,
track) together with the sentence they wrote, so "make this part less boring"
is actionable without dumping the note table.

Markers stay in memory unless the caller supplies a per-library data directory.
"""
from __future__ import annotations

import hashlib
import json
import threading
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from . import ops, theory
from .review_store import read_snapshot, write_snapshot

__all__ = [
    'CONTEXT_BUDGET',
    'INSTRUCTION_FIELDS',
    'MAX_COMMENT',
    'MAX_FINISHED',
    'MAX_NOTE_IDS',
    'MAX_PENDING',
    'STATUSES',
    'TIME_SPACES',
    'Annotation',
    'AnnotationStore',
    'ConflictError',
    'build_context',
]

TIME_SPACES = ('project', 'source', 'object', 'none')
STATUSES = ('pending', 'completed', 'dismissed')
# Only these fields shape the request.  A change bumps request_version and
# clears an earlier completion; everything else (context snapshot, timestamps)
# must not invalidate an agent's confirmation.
INSTRUCTION_FIELDS = ('comment', 'time_space', 'start_tick', 'end_tick',
                      'track', 'note_ids')

MAX_PENDING = 64
MAX_FINISHED = 128
MAX_COMMENT = 4000
MAX_NOTE_IDS = 10000
MAX_TICK = 0x0FFFFFFF
MAX_TRACK = 65534
CONTEXT_BUDGET = 24 * 1024
# One marker's compact form samples this many note ids; the count is always kept.
NOTE_SAMPLE = 64
MAX_CONTEXT_BARS = 64


class ConflictError(RuntimeError):
    """The marker changed after the caller read it (request_version mismatch)."""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec='seconds')


def _json_size(obj) -> int:
    # Same encoder as server's _json (default separators), so "fits" means the
    # bytes the agent actually receives fit.
    return len(json.dumps(obj, ensure_ascii=False).encode('utf-8'))


def _check_text(value, name: str, *, limit: int, required: bool = False) -> str:
    if value is None and not required:
        return ''
    if not isinstance(value, str):
        raise ValueError(f'{name} must be a string')
    if required and not value.strip():
        raise ValueError(f'{name} is required')
    if len(value) > limit:
        raise ValueError(f'{name} is limited to {limit} characters')
    return value


def _check_piece(value) -> str:
    return _check_text(value, 'piece', limit=200, required=True)


def _check_comment(value) -> str:
    return _check_text(value, 'comment', limit=MAX_COMMENT)


def _check_actor(value) -> str:
    return _check_text(value or 'human', 'actor', limit=200)


def _check_note(value):
    if value is None:
        return None
    return _check_text(value, 'note', limit=MAX_COMMENT)


def _check_note_ids(value) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError('note_ids must be an array')
    if len(value) > MAX_NOTE_IDS:
        raise ValueError(f'note_ids is limited to {MAX_NOTE_IDS} entries')
    out, seen = [], set()
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValueError('note_ids must contain non-empty strings')
        if item not in seen:
            seen.add(item)
            out.append(item)
    # Sorted so reordering the same selection is not an instruction change.
    return sorted(out)


def _check_tick(value, name: str):
    if value is None:
        return None
    if type(value) is not int:
        raise ValueError(f'{name} must be an integer')
    if not 0 <= value <= MAX_TICK:
        raise ValueError(f'{name} must be in 0..{MAX_TICK}')
    return value


def _check_track(value):
    if value is None:
        return None
    if type(value) is not int:
        raise ValueError('track must be an integer')
    if not 0 <= value <= MAX_TRACK:
        raise ValueError(f'track must be in 0..{MAX_TRACK}')
    return value


def _check_span(start, end):
    if start is not None and end is not None and end < start:
        raise ValueError('end_tick must be greater than or equal to start_tick')


def _check_time_space(value, *, start, end, note_ids) -> str:
    if value is None:
        if start is not None or end is not None:
            return 'project'
        return 'object' if note_ids else 'none'
    if value not in TIME_SPACES:
        raise ValueError(f'time_space must be one of {", ".join(TIME_SPACES)}')
    return value


def _check_status(value):
    if value is not None and value not in STATUSES:
        raise ValueError(f'status must be one of {", ".join(STATUSES)}')
    return value


def _instruction_digest(instruction: dict) -> str:
    raw = json.dumps(instruction, sort_keys=True, ensure_ascii=False,
                     separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass
class Annotation:
    """One marker.  ``context`` is a read-only snapshot, not an instruction."""

    id: str
    piece_id: str
    created_at: str
    updated_at: str
    actor: str
    time_space: str
    start_tick: int | None
    end_tick: int | None
    track: int | None
    note_ids: list[str]
    comment: str
    context: dict | None
    request_version: int
    instruction_hash: str
    status: str
    completion: dict | None

    def instruction(self) -> dict:
        return {'comment': self.comment, 'time_space': self.time_space,
                'start_tick': self.start_tick, 'end_tick': self.end_tick,
                'track': self.track, 'note_ids': list(self.note_ids)}

    def to_dict(self) -> dict:
        return {
            'id': self.id,
            'piece_id': self.piece_id,
            'created_at': self.created_at,
            'updated_at': self.updated_at,
            'actor': self.actor,
            'time_space': self.time_space,
            'start_tick': self.start_tick,
            'end_tick': self.end_tick,
            'track': self.track,
            'note_ids': list(self.note_ids),
            'comment': self.comment,
            'context': deepcopy(self.context),
            'request_version': self.request_version,
            'instruction_hash': self.instruction_hash,
            'status': self.status,
            'completion': deepcopy(self.completion),
        }


# ────────────────────────── musical context ──────────────────────────
def _bar_beat(doc: dict, tick: int) -> list:
    """[bar, beat] (1-based) for an absolute tick, following the bar grid."""
    bars = doc.get('bars') or []
    tpb = int(doc.get('tpb') or 480)
    if not bars:
        return [None, None]
    if tick < bars[0][5]:
        return [bars[0][0] + 1, 1]
    for bar in bars:
        index, _start, _dur, _num, den, b0, b1 = bar[:7]
        if b0 <= tick < b1:
            beat_ticks = max(1, tpb * 4 // max(1, den))
            return [index + 1, 1 + (tick - b0) // beat_ticks]
    index, _start, _dur, _num, den, b0, _b1 = bars[-1][:7]
    beat_ticks = max(1, tpb * 4 // max(1, den))
    return [index + 1, 1 + max(0, tick - b0) // beat_ticks]


def _chord_label(pitches: list[int]) -> dict | None:
    """Best chord name for a pitch-class set, or None when nothing matches."""
    pcs = {int(p) % 12 for p in pitches}
    best = None
    for root in range(12):
        for quality, steps in theory.CHORDS.items():
            tones = {(root + s) % 12 for s in steps}
            overlap = len(pcs & tones)
            extra = len(pcs - tones)
            score = overlap - 0.5 * extra
            if best is None or score > best[0] or (score == best[0] and extra < best[1]):
                best = (score, extra, root, quality)
    if not best or best[0] <= 0:
        return None
    _score, _extra, root, quality = best
    name = theory.pc_name(root)
    return {'root': name, 'quality': quality,
            'label': name + ('' if quality == 'maj' else quality)}


def _degree_histogram(notes: list[dict], key: dict) -> dict:
    if not key.get('ok'):
        return {}
    scale = theory.scale_pitch_classes(key['root_name'], key['scale'])
    hist: dict[int, int] = {}
    for n in notes:
        pc = int(n['pitch']) % 12
        degree = scale.index(pc) + 1 if pc in scale else 0   # 0 = outside the key
        hist[degree] = hist.get(degree, 0) + 1
    return {str(k): v for k, v in sorted(hist.items())}


def _track_info(doc: dict, track, notes: list[dict]):
    if track is None and notes:
        counts: dict[int, int] = {}
        for n in notes:
            counts[int(n['track'])] = counts.get(int(n['track']), 0) + 1
        track = max(counts, key=lambda k: (counts[k], -k))
    if track is None:
        return None
    meta = {int(t.get('index', 0)): t for t in doc.get('tracks') or []}.get(int(track), {})
    return {'index': int(track), 'name': meta.get('name'),
            'instrument': meta.get('instrument'),
            'category': meta.get('category'),
            'channel': meta.get('channel'),
            'is_drum': bool(meta.get('is_drum'))}


def build_context(doc: dict, note_ids=None, start_tick=None, end_tick=None,
                  track=None) -> dict:
    """Summarise the musical context of a selection.

    ``note_ids`` wins when present; otherwise notes whose start falls inside
    ``[start_tick, end_tick]`` are used.  The result never contains the note
    table itself: only aggregates and per-bar chord labels.
    """
    start_tick = _check_tick(start_tick, 'start_tick')
    end_tick = _check_tick(end_tick, 'end_tick')
    track = _check_track(track)
    _check_span(start_tick, end_tick)
    wanted_ids = _check_note_ids(note_ids)
    all_notes = ops.notes_from_doc(doc)

    if wanted_ids:
        wanted = set(wanted_ids)
        selected = [n for n in all_notes if n['id'] in wanted]
        missing = len(wanted - {n['id'] for n in selected})
    else:
        missing = 0
        lo = start_tick if start_tick is not None else -(1 << 62)
        hi = end_tick if end_tick is not None else (1 << 62)
        selected = [n for n in all_notes if lo <= int(n['start_tick']) <= hi]
        if track is not None:
            selected = [n for n in selected if int(n['track']) == track]

    if selected:
        note_lo = min(int(n['start_tick']) for n in selected)
        note_hi = max(int(n['start_tick']) + int(n['duration_ticks'])
                      for n in selected)
    else:
        note_lo = note_hi = None
    span_start = start_tick if start_tick is not None else note_lo
    span_end = end_tick if end_tick is not None else note_hi
    _check_span(span_start, span_end)
    has_span = bool(selected) or start_tick is not None or end_tick is not None

    key = theory.detect_key(selected)
    key_out = {name: key.get(name) for name in
               ('ok', 'root', 'root_name', 'scale', 'confidence')}
    scale_pcs = (sorted(theory.scale_pitch_classes(key['root_name'], key['scale']))
                 if key.get('ok') else [])

    chords, truncated = [], False
    bars = doc.get('bars') or []
    if bars and has_span:
        lo = span_start if span_start is not None else bars[0][5]
        hi = span_end if span_end is not None else bars[-1][6]
        for bar in bars:
            index, _start, _dur, _num, _den, b0, b1 = bar[:7]
            if b1 <= lo or b0 > hi:
                continue
            inside = [n for n in selected
                      if int(n['start_tick']) < b1
                      and int(n['start_tick']) + int(n['duration_ticks']) > b0]
            if not inside:
                continue
            label = _chord_label([int(n['pitch']) for n in inside])
            if label:
                if len(chords) == MAX_CONTEXT_BARS:
                    truncated = True
                    break
                chords.append({'bar': index + 1, 'start_tick': b0, **label})

    pitch_range = ([min(int(n['pitch']) for n in selected),
                    max(int(n['pitch']) for n in selected)] if selected else None)
    if selected:
        vels = [int(n['velocity']) for n in selected]
        velocity = {'min': min(vels), 'max': max(vels),
                    'mean': round(sum(vels) / len(vels), 1)}
    else:
        velocity = None

    return {
        'key': key_out,
        'scale_pitch_classes': scale_pcs,
        'chords': chords,
        'chords_truncated': truncated,
        'degree_histogram': _degree_histogram(selected, key),
        'pitch_range': pitch_range,
        'velocity': velocity,
        'bar_beat': {'start': _bar_beat(doc, span_start) if span_start is not None else [None, None],
                     'end': _bar_beat(doc, span_end) if span_end is not None else [None, None]},
        'track': _track_info(doc, track, selected),
        'note_count': len(selected),
        'missing_note_ids': missing,
    }


# ────────────────────────── store ──────────────────────────
class AnnotationStore:
    """Thread-safe marker queue for one Studio process.

    Version protocol: ``request_version`` starts at 1 and only bumps when an
    instruction field changes; that bump also reopens the marker and clears its
    completion.  Deciding ``complete`` requires echoing the current version.
    """

    def __init__(self, data_dir: Path | None = None):
        self._items: dict[str, Annotation] = {}   # insertion order = age
        self._lock = threading.RLock()
        self._last: dict | None = None            # context dedupe snapshot

        self._path = None if data_dir is None else Path(data_dir) / 'annotations.json'
        if self._path is not None:
            for record in read_snapshot(self._path):
                try:
                    a = Annotation(**record)
                    if (not isinstance(a.id, str) or not a.id or a.id in self._items
                            or a.status not in STATUSES or type(a.request_version) is not int
                            or a.request_version < 1 or not isinstance(a.note_ids, list)
                            or a.instruction_hash != _instruction_digest(a.instruction())
                            or (a.status == 'pending') != (a.completion is None)
                            or (a.completion is not None and (
                                not isinstance(a.completion, dict)
                                or a.completion.get('status') != a.status
                                or a.completion.get('request_version') != a.request_version))):
                        raise ValueError('invalid marker identity, instruction or decision')
                    self._items[a.id] = a
                except (TypeError, ValueError) as exc:
                    raise ValueError(f'invalid annotations.json: {exc}') from exc

    def _commit_locked(self, changed: Annotation) -> dict:
        # The changed marker is a new object. Stage trims too, so a failed write
        # leaves both the old marker and any eviction candidates untouched.
        items = self._items.copy()
        items[changed.id] = changed
        pending = changed.status == 'pending'
        limit = MAX_PENDING if pending else MAX_FINISHED
        peers = [k for k, a in items.items()
                 if k != changed.id and (a.status == 'pending') == pending]
        for key in peers[:max(0, len(peers) + 1 - limit)]:
            del items[key]
        if self._path is not None:
            write_snapshot(self._path, [a.to_dict() for a in items.values()])
        self._items = items
        return changed.to_dict()

    # ---- create / read / update ----
    def create(self, piece_id, *, comment='', note_ids=None, start_tick=None,
               end_tick=None, track=None, time_space=None, actor='human',
               context=None, context_factory=None) -> dict:
        piece = _check_piece(piece_id)
        comment = _check_comment(comment)
        ids = _check_note_ids(note_ids)
        start = _check_tick(start_tick, 'start_tick')
        end = _check_tick(end_tick, 'end_tick')
        _check_span(start, end)
        track = _check_track(track)
        space = _check_time_space(time_space, start=start, end=end, note_ids=ids)
        actor = _check_actor(actor)
        now = _now()
        a = Annotation(id='a-' + uuid4().hex[:12], piece_id=piece,
                       created_at=now, updated_at=now, actor=actor,
                       time_space=space, start_tick=start, end_tick=end,
                       track=track, note_ids=ids, comment=comment,
                       context=deepcopy(context), request_version=1,
                       instruction_hash='', status='pending', completion=None)
        if context_factory is not None:
            a.context = context_factory(a.instruction())
        a.instruction_hash = _instruction_digest(a.instruction())
        with self._lock:
            return self._commit_locked(a)

    def list(self, piece=None, status=None) -> list[dict]:
        if piece is not None:
            piece = _check_piece(piece)
        status = _check_status(status)
        with self._lock:
            return [a.to_dict() for a in reversed(list(self._items.values()))
                    if (piece is None or a.piece_id == piece)
                    and (status is None or a.status == status)]

    def get(self, annotation_id) -> dict:
        with self._lock:
            a = self._items.get(annotation_id)
            if a is None:
                raise KeyError(annotation_id)
            return a.to_dict()

    def update(self, annotation_id, *, context_factory=None, **fields) -> dict:
        allowed = set(INSTRUCTION_FIELDS) | {'context'}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f'unknown annotation field(s): {", ".join(sorted(unknown))}')
        with self._lock:
            a = self._items.get(annotation_id)
            if a is None:
                raise KeyError(annotation_id)

            # Validate into locals first so a rejected field leaves a untouched.
            comment = _check_comment(fields['comment']) if 'comment' in fields else a.comment
            ids = _check_note_ids(fields['note_ids']) if 'note_ids' in fields else list(a.note_ids)
            start = _check_tick(fields['start_tick'], 'start_tick') if 'start_tick' in fields else a.start_tick
            end = _check_tick(fields['end_tick'], 'end_tick') if 'end_tick' in fields else a.end_tick
            _check_span(start, end)
            track = _check_track(fields['track']) if 'track' in fields else a.track
            space = (_check_time_space(fields['time_space'], start=start, end=end,
                                       note_ids=ids)
                     if 'time_space' in fields else a.time_space)
            context = deepcopy(fields['context']) if 'context' in fields else a.context
            instruction = {
                'comment': comment, 'time_space': space, 'start_tick': start,
                'end_tick': end, 'track': track, 'note_ids': ids,
            }
            if context_factory is not None:
                context = context_factory(instruction)
            digest = _instruction_digest(instruction)

            if digest == a.instruction_hash and context == a.context:
                return a.to_dict()
            a = replace(a, comment=comment, note_ids=ids, start_tick=start, end_tick=end,
                        track=track, time_space=space, context=context, updated_at=_now())
            if digest != a.instruction_hash:
                a.instruction_hash = digest
                a.request_version += 1
                a.completion = None
                a.status = 'pending'
            return self._commit_locked(a)

    # ---- decisions ----
    def decide(self, annotation_id, *, action, request_version=None,
               note=None, actor='agent') -> dict:
        if action not in ('complete', 'dismiss'):
            raise ValueError('action must be complete or dismiss')
        if request_version is not None and type(request_version) is not int:
            raise ValueError('request_version must be an integer')
        note = _check_note(note)
        actor = _check_actor(actor)
        with self._lock:
            a = self._items.get(annotation_id)
            if a is None:
                raise KeyError(annotation_id)
            if action == 'complete':
                if request_version is None:
                    raise ValueError('request_version is required to complete')
                if request_version != a.request_version:
                    raise ConflictError(
                        f'request_version {request_version} does not match '
                        f'the current version {a.request_version}')
                if (a.status == 'completed' and a.completion
                        and a.completion.get('request_version') == request_version):
                    return a.to_dict()          # idempotent retry
                if a.status != 'pending':
                    raise ConflictError(f'annotation is already {a.status}')
                a = replace(a, status='completed')
                a.completion = {'status': 'completed',
                                'request_version': request_version,
                                'note': note, 'actor': actor, 'at': _now()}
            else:
                if a.status == 'dismissed':
                    return a.to_dict()          # idempotent retry
                if a.status != 'pending':
                    raise ConflictError(f'annotation is already {a.status}')
                a = replace(a, status='dismissed')
                a.completion = {'status': 'dismissed',
                                'request_version': a.request_version,
                                'note': note, 'actor': actor, 'at': _now()}
            a.updated_at = _now()
            return self._commit_locked(a)

    # ---- agent-facing context ----
    @staticmethod
    def _compact(a: Annotation) -> dict:
        ctx = a.context if isinstance(a.context, dict) else None
        summary = None
        if ctx:
            key = ctx.get('key') or {}
            summary = {
                'key': {k: key.get(k) for k in ('ok', 'root_name', 'scale', 'confidence')},
                'chords': [{'bar': c.get('bar'), 'label': c.get('label')}
                           for c in (ctx.get('chords') or [])[:8]],
                'pitch_range': ctx.get('pitch_range'),
                'velocity': ctx.get('velocity'),
                'bar_beat': ctx.get('bar_beat'),
                'track': ({k: (ctx.get('track') or {}).get(k)
                           for k in ('index', 'name', 'instrument')}
                          if ctx.get('track') else None),
                'note_count': ctx.get('note_count'),
            }
        return {
            'id': a.id,
            'piece_id': a.piece_id,
            'request_version': a.request_version,
            'instruction_hash': a.instruction_hash,
            'time_space': a.time_space,
            'start_tick': a.start_tick,
            'end_tick': a.end_tick,
            'track': a.track,
            'note_count': len(a.note_ids),
            'note_ids': a.note_ids[:NOTE_SAMPLE],
            'note_ids_truncated': len(a.note_ids) > NOTE_SAMPLE,
            'comment': a.comment,
            'updated_at': a.updated_at,
            'context': summary,
        }

    @staticmethod
    def _version(piece, budget, pending) -> str:
        payload = {'piece': piece, 'budget': budget,
                   'items': [[a.id, a.request_version, a.instruction_hash]
                             for a in pending]}
        raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()
        return hashlib.sha256(raw).hexdigest()[:16]

    def context(self, piece=None, *, budget=CONTEXT_BUDGET) -> dict:
        """Compressed pending markers for an agent, capped at ``budget`` bytes.

        Never claims completeness: when the compact payload does not fit, the
        marker details are dropped and ``complete`` is false.  Repeating the
        same call for the same version returns an ``unchanged`` marker instead
        of the same details again.
        """
        if type(budget) is not int or budget < 256:
            raise ValueError('budget must be an integer of at least 256 bytes')
        if piece is not None:
            piece = _check_piece(piece)
        with self._lock:
            pending = [a for a in self._items.values()
                       if a.status == 'pending'
                       and (piece is None or a.piece_id == piece)]
            version = self._version(piece, budget, pending)
            count = len(pending)
            if self._last and self._last['version'] == version:
                reply = {'ok': True, 'complete': self._last['complete'],
                         'unchanged': True, 'version': version,
                         'pending_count': count, 'budget': budget}
                if not self._last['complete']:
                    reply['detail'] = self._last.get('detail')
                    reply['hint'] = self._last.get('hint')
                return reply

            base = {'ok': True, 'complete': True, 'unchanged': False,
                    'version': version, 'pending_count': count,
                    'budget': budget,
                    'markers': [self._compact(a) for a in pending]}
            if _json_size(base) <= budget:
                self._last = {'version': version, 'complete': True}
                return base

            reply = {'ok': True, 'complete': False, 'unchanged': False,
                     'version': version, 'pending_count': count,
                     'budget': budget, 'markers': [],
                     'detail': 'marker details exceed the context budget and were dropped',
                     'hint': ('read one marker at a time with '
                              'GET /api/annotations?piece=<id>&status=pending')}
            self._last = {'version': version, 'complete': False,
                          'detail': reply['detail'], 'hint': reply['hint']}
            return reply
