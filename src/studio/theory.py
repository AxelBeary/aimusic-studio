"""Music theory: scales, key detection, chords, diatonic harmony.

Why this exists: without a theory layer, "write this harmony in C major" is a
prompt, not an operation — the model improvises and the result drifts. These
are small, testable functions so the browser, the CLI and the agent all snap to
the same scale and build the same chords.

Pitches are MIDI numbers (0-127); pitch classes are 0-11 with C = 0.
"""
from __future__ import annotations

import math

__all__ = [
    'NOTE_NAMES', 'SCALES', 'CHORDS', 'CHORD_ALIASES',
    'note_name', 'pc_name', 'parse_note', 'scale_pitches', 'scale_pitch_classes',
    'scale_degree', 'detect_key', 'snap_to_scale', 'chord_pitches', 'parse_chord',
    'diatonic_chords', 'analyze_chords', 'voice_leading_cost', 'check_parallels',
    'apply_op', 'OPS',
]

NOTE_NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B']

# semitone offsets from the root
SCALES = {
    'major':            [0, 2, 4, 5, 7, 9, 11],
    'minor':            [0, 2, 3, 5, 7, 8, 10],
    'natural_minor':    [0, 2, 3, 5, 7, 8, 10],
    'harmonic_minor':   [0, 2, 3, 5, 7, 8, 11],
    'melodic_minor':    [0, 2, 3, 5, 7, 9, 11],
    'dorian':           [0, 2, 3, 5, 7, 9, 10],
    'phrygian':         [0, 1, 3, 5, 7, 8, 10],
    'lydian':           [0, 2, 4, 6, 7, 9, 11],
    'mixolydian':       [0, 2, 4, 5, 7, 9, 10],
    'locrian':          [0, 1, 3, 5, 6, 8, 10],
    'pentatonic_major': [0, 2, 4, 7, 9],
    'pentatonic_minor': [0, 3, 5, 7, 10],
    'blues':            [0, 3, 5, 6, 7, 10],
    'whole_tone':       [0, 2, 4, 6, 8, 10],
    'chromatic':        list(range(12)),
}

CHORDS = {
    'maj':    [0, 4, 7],
    'min':    [0, 3, 7],
    'dim':    [0, 3, 6],
    'aug':    [0, 4, 8],
    'sus2':   [0, 2, 7],
    'sus4':   [0, 5, 7],
    'maj7':   [0, 4, 7, 11],
    'min7':   [0, 3, 7, 10],
    'dom7':   [0, 4, 7, 10],
    'm7b5':   [0, 3, 6, 10],
    'dim7':   [0, 3, 6, 9],
    'mmaj7':  [0, 3, 7, 11],
    'maj9':   [0, 4, 7, 11, 14],
    'dom9':   [0, 4, 7, 10, 14],
    'min9':   [0, 3, 7, 10, 14],
    'add9':   [0, 4, 7, 14],
    'six':    [0, 4, 7, 9],
    'min6':   [0, 3, 7, 9],
    '5':      [0, 7],
}

CHORD_ALIASES = {
    '': 'maj', 'maj': 'maj', 'major': 'maj', 'M': 'maj',
    'm': 'min', 'min': 'min', 'minor': 'min', '-': 'min',
    'dim': 'dim', 'o': 'dim', 'aug': 'aug', '+': 'aug',
    'sus2': 'sus2', 'sus4': 'sus4', 'sus': 'sus4',
    'maj7': 'maj7', 'M7': 'maj7', 'Δ7': 'maj7',
    'm7': 'min7', 'min7': 'min7', '-7': 'min7',
    '7': 'dom7', 'dom7': 'dom7',
    'm7b5': 'm7b5', 'ø': 'm7b5', 'half-dim': 'm7b5',
    'dim7': 'dim7', 'o7': 'dim7',
    'mmaj7': 'mmaj7', 'mM7': 'mmaj7',
    'maj9': 'maj9', 'M9': 'maj9', '9': 'dom9', 'dom9': 'dom9',
    'm9': 'min9', 'min9': 'min9', 'add9': 'add9',
    '6': 'six', 'add6': 'six', 'm6': 'min6', 'min6': 'min6',
    '5': '5', 'power': '5',
}

# Krumhansl-Schmuckler key profiles.
_MAJOR_PROFILE = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09,
                  2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
_MINOR_PROFILE = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53,
                  2.54, 4.75, 3.98, 2.69, 3.34, 3.17]


# ────────────────────────── names ──────────────────────────
def pc_name(pc: int) -> str:
    return NOTE_NAMES[int(pc) % 12]


def note_name(pitch: int) -> str:
    """64 -> 'E4' (MIDI octave numbering, C4 = 60)."""
    p = int(pitch)
    return NOTE_NAMES[p % 12] + str(p // 12 - 1)


def parse_note(name: str) -> int:
    """'C' -> 0, 'F#' -> 6, 'Bb' -> 10. Also accepts a plain integer 0-11."""
    s = str(name).strip()
    try:
        value = int(s)
    except ValueError:
        pass
    else:
        if not 0 <= value <= 11:
            raise ValueError(f'pitch class must be 0..11, got {value}')
        return value
    if not s:
        raise ValueError('empty note name')
    letter = s[0].upper()
    table = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}
    if letter not in table:
        raise ValueError(f'unknown note name: {name!r}')
    pc = table[letter]
    for ch in s[1:]:
        if ch == '#':
            pc += 1
        elif ch == 'b':
            pc -= 1
        else:
            raise ValueError(f'unknown note name: {name!r}')
    return pc % 12


# ────────────────────────── scales ──────────────────────────
def _scale_def(name: str) -> list[int]:
    key = str(name).strip().lower().replace(' ', '_')
    if key not in SCALES:
        raise ValueError(f'unknown scale: {name!r} (try {", ".join(sorted(SCALES))})')
    return SCALES[key]


def scale_pitch_classes(root, scale='major') -> list[int]:
    r = parse_note(root)
    return sorted({(r + step) % 12 for step in _scale_def(scale)})


def scale_pitches(root, scale='major', low=0, high=127) -> list[int]:
    """Every MIDI pitch inside [low, high] that belongs to the scale."""
    pcs = set(scale_pitch_classes(root, scale))
    return [p for p in range(max(0, int(low)), min(127, int(high)) + 1) if p % 12 in pcs]


def _nearest_scale_pitch(pitch: int, pcs: set[int], lo: int = 0, hi: int = 127) -> int:
    for delta in range(13):
        for cand in (pitch + delta, pitch - delta):
            if lo <= cand <= hi and cand % 12 in pcs:
                return cand
    return max(lo, min(hi, pitch))


def snap_to_scale(notes, root, scale='major', *, lo=0, hi=127) -> list[dict]:
    """Move every note to the nearest pitch of the scale inside [lo, hi]."""
    lo, hi = max(0, int(lo)), min(127, int(hi))
    if lo > hi:
        raise ValueError('lo must not be greater than hi')
    pcs = set(scale_pitch_classes(root, scale))
    out = []
    for n in notes:
        m = dict(n)
        m['pitch'] = _nearest_scale_pitch(int(m['pitch']), pcs, lo, hi)
        out.append(m)
    return out


# ────────────────────────── scale degrees ──────────────────────────
def _degree_info(pc: int, root, steps: list[int]) -> tuple[int, int, bool]:
    """(1-based degree, semitone alteration, in_key) for a pitch class."""
    rel = (int(pc) - parse_note(root)) % 12
    best = None
    for idx, step in enumerate(steps):
        diff = (rel - step) % 12
        if diff > 6:
            diff -= 12
        dist = abs(diff)
        if dist == 0:
            rank = 0
        elif len(steps) == 7 and idx == 3:
            # in a diatonic scale the tritone reads as #4 rather than b5
            rank = 0 if diff > 0 else 1
        else:
            # elsewhere a flat spelling is the safer default (b3, b6, b7 ...)
            rank = 0 if diff < 0 else 1
        cand = (dist, rank, idx, diff)
        if best is None or cand < best:
            best = cand
    _, _, idx, diff = best
    return idx + 1, diff, diff == 0


def scale_degree(pitch, root, scale='major') -> dict:
    """Where a pitch sits in a scale.

    Returns {degree, alteration, label, in_key}: degree is 1-based, alteration
    is the semitone offset from that degree (0 when the pitch is in the scale)
    and label is the degree with a #/b prefix, e.g. '3', '#4', 'b6'. Ties
    between two degrees prefer the flat spelling, except around the tritone
    (#4). Out-of-range MIDI numbers are reduced to their pitch class.
    """
    steps = _scale_def(scale)
    pc = parse_note(pitch) if isinstance(pitch, str) else int(pitch) % 12
    degree, alt, in_key = _degree_info(pc, root, steps)
    mark = '#' * alt if alt > 0 else 'b' * -alt
    return {'degree': degree, 'alteration': alt, 'label': f'{mark}{degree}',
            'in_key': in_key}


# ────────────────────────── key detection ──────────────────────────
def _corr(a, b) -> float:
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((x - mb) ** 2 for x in b))
    return num / (da * db) if da and db else 0.0


# Weight (fit vs. lead) of the two terms that make up detect_key confidence.
_CONFIDENCE_MARGIN = 0.18
_CONFIDENCE_FIT_WEIGHT = 0.6


def detect_key(notes) -> dict:
    """Best major/minor key for a note list (duration-weighted pitch-class histogram).

    Returns {ok, root, root_name, scale, score, confidence, alternatives,
    detail}. confidence combines the absolute correlation of the winner with
    its lead over the runner-up (both squashed to 0..1); alternatives holds the
    next 2-3 candidate roots as {root, root_name, scale, score}. This is a
    heuristic (Krumhansl-Schmuckler), good enough to preselect a UI key.
    """
    if not notes:
        return {'ok': False, 'detail': 'no notes', 'root': 0, 'root_name': 'C',
                'scale': 'major', 'score': 0.0, 'confidence': 0.0,
                'alternatives': []}
    hist = [0.0] * 12
    for n in notes:
        dur = float(n.get('duration_ticks') or 1)
        weight = max(1.0, dur) * (0.4 + float(n.get('velocity') or 64) / 127.0)
        hist[int(n['pitch']) % 12] += weight
    scored = []
    for root in range(12):
        rot_major = [_MAJOR_PROFILE[(i - root) % 12] for i in range(12)]
        rot_minor = [_MINOR_PROFILE[(i - root) % 12] for i in range(12)]
        scored.append((_corr(hist, rot_major), root, 'major'))
        scored.append((_corr(hist, rot_minor), root, 'minor'))
    scored.sort(key=lambda item: (-item[0], item[1], item[2]))
    best, root, scale = scored[0]
    second = scored[1][0]
    margin = max(0.0, best - second)
    # Absolute fit says "this profile explains the notes"; the margin says
    # "no other profile explains them nearly as well". Both matter.
    fit = max(0.0, min(1.0, best))
    lead = min(1.0, margin / _CONFIDENCE_MARGIN)
    confidence = round(min(1.0, _CONFIDENCE_FIT_WEIGHT * fit
                           + (1 - _CONFIDENCE_FIT_WEIGHT) * lead), 3)
    alternatives = []
    seen = {root}
    for score, alt_root, alt_scale in scored[1:]:
        if alt_root in seen:
            continue
        seen.add(alt_root)
        alternatives.append({'root': int(alt_root),
                             'root_name': pc_name(alt_root),
                             'scale': alt_scale,
                             'score': round(float(score), 4)})
        if len(alternatives) == 3:
            break
    return {'ok': True, 'root': int(root), 'root_name': pc_name(root),
            'scale': scale, 'score': round(float(best), 4),
            'confidence': confidence, 'alternatives': alternatives,
            'detail': f'{pc_name(root)} {scale}（相关 {best:.3f}，领先 {margin:.3f}）'}


# ────────────────────────── chords ──────────────────────────
def chord_pitches(root, quality='maj', octave=4) -> list[int]:
    """Absolute pitches for a chord.

    root may be:
      * a note name ('C', 'F#')
      * a pitch class 0..11 (placed in `octave`, C4 = 60)
      * an absolute MIDI pitch >= 12 (used as is)
    """
    q = CHORD_ALIASES.get(str(quality), str(quality))
    if q not in CHORDS:
        raise ValueError(f'unknown chord quality: {quality!r}')
    oct_base = 12 * (int(octave) + 1)
    if isinstance(root, (int, float)):
        r = int(root)
        base = r if r >= 12 else oct_base + r
    else:
        text = str(root).strip()
        if text.lstrip('-').isdigit():
            r = int(text)
            base = r if r >= 12 else oct_base + r
        else:
            base = oct_base + parse_note(text)
    pitches = [base + step for step in CHORDS[q]]
    # A high root used to clamp every overflow to 127, collapsing the chord
    # into duplicate notes. Move the whole chord down an octave instead.
    while max(pitches) > 127 and min(pitches) - 12 >= 0:
        pitches = [p - 12 for p in pitches]
    if min(pitches) < 0 or max(pitches) > 127:
        raise ValueError(f'chord {root!r} {quality!r} does not fit the MIDI range')
    return pitches


def parse_chord(spec: str) -> tuple[int, str]:
    """'C maj7' / 'Am7' / 'F#:dim' -> (root_pc, quality)."""
    s = str(spec).strip().replace(':', ' ').replace('/', ' ')
    if not s:
        raise ValueError('empty chord spec')
    # Accept both "C maj7" and "Cmaj7": root is a letter plus optional accidental.
    head = s.split()[0]
    root_txt = head[:2] if len(head) > 1 and head[1] in '#b' else head[:1]
    rest = (head[len(root_txt):] + ' ' + ' '.join(s.split()[1:])).strip()
    quality = CHORD_ALIASES.get(rest, rest if rest else 'maj')
    return parse_note(root_txt), quality


def chord_from_spec(spec: str, octave: int = 4) -> dict:
    pc, quality = parse_chord(spec)
    if quality not in CHORDS:
        raise ValueError(f'unknown chord quality in {spec!r}')
    pitches = chord_pitches(pc, quality, octave)
    return {'root': pc, 'root_name': pc_name(pc), 'quality': quality,
            'label': pc_name(pc) + ('' if quality == 'maj' else quality),
            'pitches': pitches, 'names': [note_name(p) for p in pitches]}


_ROMAN = ['I', 'II', 'III', 'IV', 'V', 'VI', 'VII']


def diatonic_chords(root, scale='major') -> list[dict]:
    """The seven triads of a scale, with roman numerals and quality."""
    steps = _scale_def(scale)
    r = parse_note(root)
    if len(steps) != 7:
        raise ValueError('diatonic_chords needs a seven-note scale')
    out = []
    for i in range(7):
        triad = sorted({(r + steps[(i + k) % 7] + 12 * ((i + k) // 7)) % 12
                        for k in (0, 2, 4)})
        root_pc = (r + steps[i]) % 12
        intervals = sorted((p - root_pc) % 12 for p in triad)
        if intervals == [0, 3, 7]:
            quality, roman = 'min', _ROMAN[i].lower()
        elif intervals == [0, 4, 7]:
            quality, roman = 'maj', _ROMAN[i]
        elif intervals == [0, 3, 6]:
            quality, roman = 'dim', _ROMAN[i].lower() + '°'
        elif intervals == [0, 4, 8]:
            quality, roman = 'aug', _ROMAN[i] + '+'
        else:
            quality, roman = 'maj', _ROMAN[i]
        out.append({'degree': i + 1, 'roman': roman, 'root': root_pc,
                    'root_name': pc_name(root_pc), 'quality': quality,
                    'pitches': chord_pitches(root_pc, quality, 4)})
    return out


# ────────────────────────── harmonic analysis ──────────────────────────
_DEFAULT_TPB = 480
_BEATS_PER_BAR = 4

_MAJOR_QUALITIES = {'maj', 'maj7', 'maj9', 'dom7', 'dom9', 'six', 'add9',
                    '5', 'sus2', 'sus4'}
_MINOR_QUALITIES = {'min', 'min7', 'min9', 'min6'}
_DIM_QUALITIES = {'dim', 'dim7', 'm7b5'}
_TRIAD_QUALITIES = {'maj', 'min', 'dim', 'aug', 'sus2', 'sus4', '5'}
_SEVENTH_QUALITIES = {'maj7', 'min7', 'dom7', 'm7b5', 'dim7', 'mmaj7'}


def _numeral(degree: int, quality: str) -> str:
    n = _ROMAN[degree - 1]
    if quality in _MINOR_QUALITIES:
        return n.lower()
    if quality in _DIM_QUALITIES:
        return n.lower() + ('ø' if quality == 'm7b5' else '°')
    if quality == 'aug':
        return n + '+'
    return n


def _figure(quality: str, inversion: int) -> str:
    """Figured-bass suffix for an inversion ('' / 6 / 64 / 7 / 65 / 43 / 42)."""
    if quality == '5':
        return ''
    if quality in ('six', 'min6'):
        return {0: '6', 1: '65', 2: '43'}.get(inversion, '')
    if quality in _TRIAD_QUALITIES:
        return {1: '6', 2: '64'}.get(inversion, '')
    if quality in _SEVENTH_QUALITIES:
        return {0: '7', 1: '65', 2: '43', 3: '42'}.get(inversion, '')
    return {1: '65', 2: '43', 3: '42'}.get(inversion, '')


def _triad_quality(degree_idx: int, steps: list[int]) -> str:
    """maj/min/dim/aug of the scale's own triad on a degree (7-note scales)."""
    root = steps[degree_idx]
    third = (steps[(degree_idx + 2) % 7] - root) % 12
    fifth = (steps[(degree_idx + 4) % 7] - root) % 12
    if (third, fifth) == (4, 7):
        return 'maj'
    if (third, fifth) == (3, 7):
        return 'min'
    if (third, fifth) == (3, 6):
        return 'dim'
    if (third, fifth) == (4, 8):
        return 'aug'
    return 'maj'


def _diatonic_triad(degree_idx: int, steps: list[int]) -> str:
    """Roman numeral of the scale's own triad on a degree (7-note scales)."""
    n = _ROMAN[degree_idx]
    quality = _triad_quality(degree_idx, steps)
    if quality == 'min':
        return n.lower()
    if quality == 'dim':
        return n.lower() + '°'
    if quality == 'aug':
        return n + '+'
    return n


# Chord qualities grouped by what they function as in a key.
_QUALITY_FAMILY = {
    'maj': 'maj', 'maj7': 'maj', 'maj9': 'maj', 'six': 'maj', 'add9': 'maj',
    'sus2': 'maj', 'sus4': 'maj', '5': 'maj',
    'min': 'min', 'min7': 'min', 'min9': 'min', 'min6': 'min', 'mmaj7': 'min',
    'dom7': 'dom', 'dom9': 'dom',
    'dim': 'dim', 'dim7': 'dim', 'm7b5': 'dim',
    'aug': 'aug',
}


def _family(quality: str) -> str:
    return _QUALITY_FAMILY.get(quality, quality)


def _roman(root_pc: int, quality: str, inversion: int, key_root, key_scale) -> str:
    steps = _scale_def(key_scale)
    r = parse_note(key_root)
    pcs = [(r + s) % 12 for s in steps]
    seven = len(steps) == 7
    if root_pc in pcs:
        idx = pcs.index(root_pc)
        if seven and quality in ('maj', 'dom7') and idx != 4:
            target_pc = (root_pc - 7) % 12
            # Only a chord that differs from the scale's own triad is secondary:
            # C7 is V7/IV, but Cmaj7 is just I and G in A minor is VII, not V/III.
            if (target_pc in pcs
                    and _family(quality) != _family(_triad_quality(idx, steps))):
                tidx = pcs.index(target_pc)
                return ('V' + _figure(quality, inversion) + '/'
                        + _diatonic_triad(tidx, steps))
        return _numeral(idx + 1, quality) + _figure(quality, inversion)
    degree, alt, _ = _degree_info(root_pc, r, steps)
    if seven and quality in ('maj', 'dom7'):
        target_pc = (root_pc - 7) % 12
        if target_pc in pcs:
            tidx = pcs.index(target_pc)
            return ('V' + _figure(quality, inversion) + '/'
                    + _diatonic_triad(tidx, steps))
    mark = '#' * alt if alt > 0 else 'b' * -alt
    return mark + _numeral(degree, quality) + _figure(quality, inversion)


def _identify_chord(pitches: list[int]) -> dict:
    """Match a pitch set against CHORDS; returns {root, quality, inversion}."""
    pcs = sorted({p % 12 for p in pitches})
    bass = min(pitches)
    candidates = []
    for root in pcs:
        rel = frozenset((pc - root) % 12 for pc in pcs)
        for order, (quality, steps) in enumerate(CHORDS.items()):
            if frozenset(s % 12 for s in steps) == rel:
                candidates.append((root, quality, order))
    if not candidates:
        return {'root': bass % 12, 'quality': 'unknown', 'inversion': 0}
    # Prefer a root-position reading, then the richer chord, then a stable order.
    candidates.sort(key=lambda c: (c[0] != bass % 12, -len(CHORDS[c[1]]),
                                   c[0], c[2]))
    root, quality, _ = candidates[0]
    intervals = sorted({s % 12 for s in CHORDS[quality]})
    rel_bass = (bass - root) % 12
    inversion = intervals.index(rel_bass) if rel_bass in intervals else 0
    return {'root': root, 'quality': quality, 'inversion': inversion}


def _window_ticks(notes, window_ticks) -> int:
    if window_ticks is not None:
        w = int(window_ticks)
        if w <= 0:
            raise ValueError('window_ticks must be positive')
        return w
    for note in notes:
        tpb = note.get('tpb') if isinstance(note, dict) else None
        if tpb:
            return max(1, int(tpb)) * _BEATS_PER_BAR
    return _DEFAULT_TPB * _BEATS_PER_BAR


def _key_pair(key, notes) -> tuple[int, str]:
    if key is None:
        found = detect_key(notes)
        return int(found['root']), found['scale']
    if isinstance(key, dict):
        root = key.get('root', key.get('root_name', 0))
        return parse_note(root), str(key.get('scale') or 'major')
    raise ValueError("key must be a dict like {'root': 0, 'scale': 'major'} or None")


def analyze_chords(notes, key=None, window_ticks=None) -> list[dict]:
    """Slice notes by window and label each slice as a chord with a roman numeral.

    window_ticks defaults to one bar (4 beats): the first note carrying a 'tpb'
    key sets the bar length, otherwise 480 ticks/beat is assumed. key may be a
    detect_key-style dict ({root, root_name, scale}); when omitted detect_key
    runs on the notes. Notes sounding across a window boundary appear in every
    window they touch. Empty input returns [].
    """
    if not notes:
        return []
    notes = list(notes)
    w = _window_ticks(notes, window_ticks)
    key_root, key_scale = _key_pair(key, notes)
    windows: dict[int, list[int]] = {}
    for note in notes:
        pitch = int(note['pitch'])
        start = int(note.get('start_tick') or 0)
        dur = max(1, int(note.get('duration_ticks') or 1))
        for idx in range(start // w, (start + dur - 1) // w + 1):
            windows.setdefault(idx, []).append(pitch)
    out = []
    for idx in sorted(windows):
        pitches = sorted(set(windows[idx]))
        found = _identify_chord(pitches)
        root, quality = found['root'], found['quality']
        inversion = found['inversion']
        if quality == 'unknown':
            roman = '?'
            label = ' '.join(note_name(p) for p in pitches)
        else:
            roman = _roman(root, quality, inversion, key_root, key_scale)
            label = pc_name(root) + ('' if quality == 'maj' else quality)
            if inversion:
                label += '/' + pc_name(pitches[0])
        out.append({'start_tick': idx * w, 'end_tick': (idx + 1) * w,
                    'root': root, 'root_name': pc_name(root),
                    'quality': quality, 'inversion': inversion,
                    'roman': roman, 'label': label, 'pitches': pitches})
    return out


# ────────────────────────── voice leading ──────────────────────────
_CROSSING_PENALTY = 6.0
_EXTRA_VOICE_COST = 12.0


def voice_leading_cost(a, b) -> float:
    """Cost of moving from voicing a to voicing b.

    Voice i of a goes to voice i of b; the cost is the total semitone movement
    plus a fixed penalty for every pair of voices that swaps register. Extra
    voices (length mismatch) cost an octave each.
    """
    av = [int(p) for p in a]
    bv = [int(p) for p in b]
    if not av and not bv:
        return 0.0
    n = min(len(av), len(bv))
    cost = float(sum(abs(av[i] - bv[i]) for i in range(n)))
    cost += abs(len(av) - len(bv)) * _EXTRA_VOICE_COST
    for i in range(n):
        for j in range(i + 1, n):
            if (av[i] - av[j]) * (bv[i] - bv[j]) < 0:
                cost += _CROSSING_PENALTY
    return cost


def _issue(kind: str, index: int, voices: list[int],
           a: list[int], b: list[int]) -> dict:
    return {'type': kind, 'chord': index, 'next_chord': index + 1,
            'voices': list(voices),
            'pitches': [a[voices[0]], a[voices[1]],
                        b[voices[0]], b[voices[1]]]}


def check_parallels(seq) -> list[dict]:
    """Check a chord sequence (list of pitch lists) for voice-leading issues.

    Returns a list of {type, chord, next_chord, voices, pitches} with type one
    of parallel_fifth, parallel_octave, hidden_fifth, hidden_octave,
    voice_crossing, voice_overlap. Hidden fifths/octaves are only reported for
    the outer voices and when the upper voice moves by a leap. Empty input or a
    single chord returns [].
    """
    issues = []
    chords = [[int(p) for p in chord] for chord in seq]
    for index in range(len(chords) - 1):
        a, b = chords[index], chords[index + 1]
        n = min(len(a), len(b))
        for lo in range(n):
            for hi in range(lo + 1, n):
                ia = (a[hi] - a[lo]) % 12
                ib = (b[hi] - b[lo]) % 12
                move_lo = b[lo] - a[lo]
                move_hi = b[hi] - a[hi]
                if not move_lo or not move_hi:
                    continue
                if (move_lo > 0) != (move_hi > 0):
                    continue
                if ia == ib == 7:
                    issues.append(_issue('parallel_fifth', index, [lo, hi], a, b))
                elif ia == ib == 0:
                    issues.append(_issue('parallel_octave', index, [lo, hi], a, b))
                elif lo == 0 and hi == n - 1:
                    if ib == 7 and ia != 7 and abs(move_hi) > 2:
                        issues.append(_issue('hidden_fifth', index, [lo, hi], a, b))
                    elif ib == 0 and ia != 0 and abs(move_hi) > 2:
                        issues.append(_issue('hidden_octave', index, [lo, hi], a, b))
        for i in range(n):
            for j in range(i + 1, n):
                if b[i] > b[j]:
                    issues.append(_issue('voice_crossing', index, [i, j], a, b))
        for i in range(n - 1):
            if b[i] > b[i + 1]:
                continue
            if b[i] > a[i + 1] or b[i + 1] < a[i]:
                issues.append(_issue('voice_overlap', index, [i, i + 1], a, b))
    return issues


# ────────────────────────── dispatch ──────────────────────────
OPS = {
    'snap_to_scale': '把音高吸附到指定调式（root + scale）',
}

_DISPATCH = {
    'snap_to_scale': snap_to_scale,
}


def apply_op(name: str, notes: list[dict], **params) -> list[dict]:
    try:
        func = _DISPATCH[name]
    except KeyError:
        raise ValueError(f'未知的乐理操作：{name}') from None
    return func(notes, **params)
