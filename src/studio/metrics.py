# -*- coding: utf-8 -*-
"""Objective music metrics for self-checking agent edits.

Pure functions over aimusic note dicts (see ops.NOTE_KEYS). No numpy, no IO.

The formulas are ported from muspy's evaluation metrics
(https://github.com/salu133445/muspy, MIT, Copyright (c) 2020 Hao-Wen Dong).
muspy works on its own Music object; here the input is our flat note list, and
the drum filter is decided by the caller (analyze() does it from a document).
"""
from __future__ import annotations

import math
from collections import Counter
from itertools import pairwise

__all__ = [
    'analyze',
    'empty_beat_rate',
    'empty_measure_rate',
    'groove_consistency',
    'n_pitch_classes_used',
    'n_pitches_used',
    'pitch_class_entropy',
    'pitch_entropy',
    'pitch_in_scale_rate',
    'pitch_range',
    'polyphony',
    'polyphony_rate',
    'scale_consistency',
]

_MAJOR = [1, 0, 1, 0, 1, 1, 0, 1, 0, 1, 0, 1]
_MINOR = [1, 0, 1, 1, 0, 1, 0, 1, 1, 0, 1, 0]


def _span(note: dict) -> tuple[int, int]:
    start = int(note['start_tick'])
    return start, start + max(1, int(note['duration_ticks']))


def _length(notes: list[dict]) -> int:
    return max((_span(n)[1] for n in notes), default=0)


def n_pitches_used(notes: list[dict]) -> int:
    return len({int(n['pitch']) for n in notes})


def n_pitch_classes_used(notes: list[dict]) -> int:
    return len({int(n['pitch']) % 12 for n in notes})


def pitch_range(notes: list[dict]) -> int:
    if not notes:
        return 0
    pitches = [int(n['pitch']) for n in notes]
    return max(pitches) - min(pitches)


def _covered_rate(notes: list[dict], resolution: int) -> float:
    length = _length(notes)
    if length < 1 or resolution < 1:
        return math.nan
    slots = length // resolution + 1
    covered: set[int] = set()
    for note in notes:
        start, end = _span(note)
        covered.update(range(start // resolution, end // resolution + 1))
    return 1 - len(covered) / slots


def empty_beat_rate(notes: list[dict], tpb: int) -> float:
    return _covered_rate(notes, int(tpb))


def empty_measure_rate(notes: list[dict], measure_ticks: int) -> float:
    return _covered_rate(notes, int(measure_ticks))


def _overlap_segments(notes: list[dict]):
    """Yield (duration, active_count) for each constant-overlap segment."""
    events = []
    for note in notes:
        start, end = _span(note)
        events.append((start, 1))
        events.append((end, -1))
    events.sort(key=lambda e: (e[0], e[1]))   # at one tick, close before open
    active, previous = 0, None
    for tick, delta in events:
        if previous is not None and tick > previous:
            yield tick - previous, active
        active += delta
        previous = tick


def polyphony(notes: list[dict]) -> float:
    numerator = denominator = 0
    for duration, active in _overlap_segments(notes):
        if active > 0:
            numerator += duration * active
            denominator += duration
    return math.nan if denominator < 1 else numerator / denominator


def polyphony_rate(notes: list[dict], threshold: int = 2) -> float:
    total = _length(notes)
    if total < 1:
        return math.nan
    busy = sum(duration for duration, active in _overlap_segments(notes)
               if active > threshold)
    return busy / total


def _scale_mask(root: int, mode: str) -> list[bool]:
    mode = mode.lower()
    if mode not in ('major', 'minor'):
        raise ValueError("mode must be 'major' or 'minor'")
    base = _MAJOR if mode == 'major' else _MINOR
    return [bool(base[(pc - root) % 12]) for pc in range(12)]


def pitch_in_scale_rate(notes: list[dict], root: int, mode: str) -> float:
    if not notes:
        return math.nan
    mask = _scale_mask(int(root) % 12, mode)
    return sum(1 for n in notes if mask[int(n['pitch']) % 12]) / len(notes)


def scale_consistency(notes: list[dict]) -> float:
    if not notes:
        return math.nan
    return max(pitch_in_scale_rate(notes, root, mode)
               for mode in ('major', 'minor') for root in range(12))


def _entropy(values: list[int], size: int) -> float:
    if not values:
        return math.nan
    counts = Counter(values)
    total = len(values)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


def pitch_entropy(notes: list[dict]) -> float:
    return _entropy([int(n['pitch']) for n in notes], 128)


def pitch_class_entropy(notes: list[dict]) -> float:
    return _entropy([int(n['pitch']) % 12 for n in notes], 12)


def groove_consistency(notes: list[dict], measure_ticks: int) -> float:
    if measure_ticks < 1:
        raise ValueError('measure_ticks must be positive')
    length = _length(notes)
    measures = length // measure_ticks + 1
    if measures < 2:
        return math.nan
    patterns = [set() for _ in range(measures)]
    for note in notes:
        measure, position = divmod(_span(note)[0], measure_ticks)
        patterns[measure].add(position)
    distance = sum(len(a ^ b) for a, b in pairwise(patterns))
    return 1 - distance / (measure_ticks * (measures - 1))


def _json_safe(value):
    return None if isinstance(value, float) and math.isnan(value) else value


def analyze(doc: dict, *, measure_ticks: int | None = None,
            root: int | None = None, mode: str = 'major') -> dict:
    """Compute every metric for one midi document (drum tracks excluded)."""
    from . import ops

    drums = {int(t['index']) for t in doc.get('tracks') or [] if t.get('is_drum')}
    notes = [n for n in ops.notes_from_doc(doc) if n['track'] not in drums]
    tpb = int(doc.get('tpb') or 480)
    if measure_ticks is None:
        bars = doc.get('bars') or []
        measure_ticks = (int(bars[0][6]) - int(bars[0][5])) if bars else tpb * 4
    result = {
        'notes': len(notes),
        'n_pitches_used': n_pitches_used(notes),
        'n_pitch_classes_used': n_pitch_classes_used(notes),
        'pitch_range': pitch_range(notes),
        'empty_beat_rate': empty_beat_rate(notes, tpb),
        'empty_measure_rate': empty_measure_rate(notes, measure_ticks),
        'polyphony': polyphony(notes),
        'polyphony_rate': polyphony_rate(notes),
        'pitch_in_scale_rate': pitch_in_scale_rate(notes, root or 0, mode),
        'scale_consistency': scale_consistency(notes),
        'pitch_entropy': pitch_entropy(notes),
        'pitch_class_entropy': pitch_class_entropy(notes),
        'groove_consistency': groove_consistency(notes, measure_ticks),
    }
    return {key: _json_safe(value) for key, value in result.items()}
