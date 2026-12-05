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
    'detect_key', 'snap_to_scale', 'chord_pitches', 'parse_chord',
    'diatonic_chords', 'apply_op', 'OPS',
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
    """'C' -> 0, 'F#' -> 6, 'Bb' -> 10. Also accepts a plain 0-11 int."""
    s = str(name).strip()
    try:
        return int(s) % 12
    except ValueError:
        pass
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


def _nearest_scale_pitch(pitch: int, pcs: set[int]) -> int:
    for delta in range(0, 13):
        for cand in (pitch + delta, pitch - delta):
            if 0 <= cand <= 127 and cand % 12 in pcs:
                return cand
    return pitch


def snap_to_scale(notes, root, scale='major', *, lo=0, hi=127) -> list[dict]:
    """Move every note to the nearest pitch of the scale (ties go up)."""
    pcs = set(scale_pitch_classes(root, scale))
    out = []
    for n in notes:
        m = dict(n)
        m['pitch'] = max(lo, min(hi, _nearest_scale_pitch(int(m['pitch']), pcs)))
        out.append(m)
    return out


# ────────────────────────── key detection ──────────────────────────
def _corr(a, b) -> float:
    n = len(a)
    ma, mb = sum(a) / n, sum(b) / n
    num = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    da = math.sqrt(sum((x - ma) ** 2 for x in a))
    db = math.sqrt(sum((x - mb) ** 2 for x in b))
    return num / (da * db) if da and db else 0.0


def detect_key(notes, *, duration_ticks=None) -> dict:
    """Best major/minor key for a note list (duration-weighted pitch-class histogram).

    Returns {ok, root, root_name, scale, score, confidence, profile}. This is a
    heuristic (Krumhansl-Schmuckler), good enough to preselect a UI key.
    """
    if not notes:
        return {'ok': False, 'detail': 'no notes', 'root': 0, 'root_name': 'C',
                'scale': 'major', 'score': 0.0, 'confidence': 0.0}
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
    scored.sort(reverse=True)
    best, root, scale = scored[0]
    second = scored[1][0]
    # confidence: how far ahead the winner is, squashed to 0..1
    margin = max(0.0, best - second)
    confidence = round(min(1.0, margin / 0.18), 3)
    return {'ok': True, 'root': int(root), 'root_name': pc_name(root),
            'scale': scale, 'score': round(float(best), 4),
            'confidence': confidence,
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
    return [max(0, min(127, base + step)) for step in CHORDS[q]]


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
    if len(steps) < 7:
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
