"""Staff-notation layout: MIDI notes -> what a score renderer needs.

This is a *layout* module, not a renderer: it answers "which line/space does this
pitch sit on, which clef, which measure, how many divisions long" so the browser
can draw a staff without carrying music-notation knowledge.

No I/O, no mido. Pitches are MIDI numbers; C4 = 60.
"""
from __future__ import annotations

__all__ = ['spell', 'staff_step', 'ledger_lines', 'choose_clef', 'layout',
           'LETTERS', 'CLEF_BOTTOM', 'STAFF_LINES']

LETTERS = ['C', 'D', 'E', 'F', 'G', 'A', 'B']

# Diatonic index of each letter: C=0, D=1, E=2, F=3, G=4, A=5, B=6.
_LETTER_STEP = {'C': 0, 'D': 1, 'E': 2, 'F': 3, 'G': 4, 'A': 5, 'B': 6}

# Bottom line of each clef, as (letter, octave).
CLEF_BOTTOM = {'treble': ('E', 4), 'bass': ('G', 2), 'alto': ('F', 3)}
STAFF_LINES = 5

_SHARP = {0: ('C', 0), 1: ('C', 1), 2: ('D', 0), 3: ('D', 1), 4: ('E', 0),
          5: ('F', 0), 6: ('F', 1), 7: ('G', 0), 8: ('G', 1), 9: ('A', 0),
          10: ('A', 1), 11: ('B', 0)}
_FLAT = {1: ('D', -1), 3: ('E', -1), 6: ('G', -1), 8: ('A', -1),
         10: ('B', -1), 11: ('C', -1)}


def _diatonic(pitch: int) -> tuple[int, str, int, int]:
    """(diatonic_index, letter, octave, accidental) using sharps."""
    p = max(0, min(127, int(pitch)))
    pc = p % 12
    octave = p // 12 - 1
    letter, accidental = _SHARP[pc]
    return octave * 7 + _LETTER_STEP[letter], letter, octave, accidental


_LETTER_PC = {'C': 0, 'D': 2, 'E': 4, 'F': 5, 'G': 7, 'A': 9, 'B': 11}


def spell(pitch: int, prefer: str = 'sharp') -> dict:
    """Name one MIDI pitch the way a score would write it.

    prefer:
      * 'sharp' (default) -- black keys as C#/D#/F#/G#/A#
      * 'flat' -- black keys as Db/Eb/Gb/Ab/Bb; naturals stay natural (B stays B)
      * a letter 'C'..'B' -- force that letter, adding one accidental when needed
        (C4 spelled with B is B#3, one diatonic step lower)
    """
    p = max(0, min(127, int(pitch)))
    pc = p % 12
    octave = p // 12 - 1
    if prefer in ('sharp', 'flat'):
        letter, accidental = _SHARP[pc]
        if prefer == 'flat' and pc in (1, 3, 6, 8, 10):
            letter, accidental = _FLAT[pc]
    elif prefer in _LETTER_PC:
        letter = prefer
        diff = pc - _LETTER_PC[letter]
        if diff > 6:
            diff -= 12
        elif diff < -6:
            diff += 12
        accidental = diff
        octave = (p - _LETTER_PC[letter] - accidental) // 12 - 1
    else:
        raise ValueError(f'unknown prefer: {prefer!r} (sharp, flat, or C..B)')
    return {'pitch': p, 'letter': letter, 'octave': octave,
            'accidental': accidental,
            'step': octave * 7 + _LETTER_STEP[letter],
            'name': letter + ('#' * accidental if accidental > 0
                              else 'b' * (-accidental) if accidental < 0 else '')
                    + str(octave)}


def _bottom_index(clef: str) -> int:
    if clef not in CLEF_BOTTOM:
        raise ValueError(f'unknown clef: {clef!r}')
    letter, octave = CLEF_BOTTOM[clef]
    return octave * 7 + _LETTER_STEP[letter]


def staff_step(pitch: int, clef: str) -> int:
    """Position on the staff: bottom line = 0, each line/space = +1.

    So treble E4=0, F4=1, G4=2 … F5=8 (top line); bass G2=0 … A3=8;
    alto F3=0 … E5? (alto top line is G4). Negative values go below the staff.
    """
    return _diatonic(pitch)[0] - _bottom_index(clef)


def ledger_lines(step: int) -> list[int]:
    """Staff positions that need a short ledger line for this step."""
    out = []
    s = int(step)
    if s <= -2:
        k = -2
        while k >= s:
            out.append(k)
            k -= 2
    elif s >= 10:
        k = 10
        while k <= s:
            out.append(k)
            k += 2
    return sorted(out)


def choose_clef(notes) -> str:
    """Treble if the median pitch is >= 60 (middle C), bass below it."""
    pitches = sorted(int(n['pitch']) for n in notes)
    if not pitches:
        return 'treble'
    median = pitches[len(pitches) // 2]
    return 'treble' if median >= 60 else 'bass'


def _measures_from(notes, tpb: int, bars):
    if bars:
        out = []
        for i, b in enumerate(bars):
            if isinstance(b, dict):
                start, end = int(b['start_tick']), int(b['end_tick'])
            else:
                start, end = int(b[0]), int(b[1])
            out.append({'index': i, 'start_tick': start, 'end_tick': end,
                        'beats': round((end - start) / max(1, int(tpb)), 4)})
        return out
    if not notes:
        return []
    last = max(int(n['start_tick']) + int(n.get('duration_ticks') or 1) for n in notes)
    bar = max(1, int(tpb) * 4)
    count = max(1, (last + bar - 1) // bar)
    return [{'index': i, 'start_tick': i * bar, 'end_tick': (i + 1) * bar,
             'beats': bar / max(1, int(tpb))} for i in range(count)]


def layout(notes, tpb: int, *, clef: str = 'auto', bars=None,
           divisions: int = 4) -> dict:
    """Turn notes into staff entries grouped by measure.

    divisions is how many units make one quarter note (4 -> 16th = 1 unit).
    Notes outside the supplied bars are ignored; notes are not mutated.
    """
    tpb = max(1, int(tpb))
    divisions = max(1, int(divisions))
    notes = list(notes or [])
    use_clef = choose_clef(notes) if clef in (None, 'auto') else clef
    measures = _measures_from(notes, tpb, bars)
    if not measures:
        return {'clef': use_clef, 'notes': [], 'measures': [], 'beams': []}

    def measure_of(tick: int):
        for m in measures:
            if m['start_tick'] <= tick < m['end_tick']:
                return m
        return None

    out = []
    for n in notes:
        start = int(n['start_tick'])
        m = measure_of(start)
        if not m:
            continue
        beats = (start - m['start_tick']) / tpb
        dur_beats = max(1.0 / divisions, int(n.get('duration_ticks') or 1) / tpb)
        pitch = max(0, min(127, int(n['pitch'])))
        sp = staff_step(pitch, use_clef)
        info = spell(pitch, 'sharp')
        out.append({
            'pitch': pitch,
            'step': sp,
            'accidental': info['accidental'],
            'name': info['name'],
            'measure': m['index'],
            'start_div': int(round(beats * divisions)),
            'dur_div': max(1, int(round(dur_beats * divisions))),
            'x_beats': round(beats, 4),
            'dur_beats': round(dur_beats, 4),
            'beat': round(beats, 4),
            'stem': 'up' if sp < 4 else 'down',
            'voice': 0,
        })

    out.sort(key=lambda e: (e['measure'], e['start_div'], e['pitch']))
    beams = []
    for m in measures:
        short = [e for e in out if e['measure'] == m['index']
                 and e['dur_div'] < divisions]
        short.sort(key=lambda e: (e['x_beats'], e['step']))
        runs, cur = [], []
        for e in short:
            if cur and e['x_beats'] - cur[-1]['x_beats'] > cur[-1]['dur_beats'] + 1e-6:
                runs.append(cur)
                cur = []
            cur.append(e)
        if cur:
            runs.append(cur)
        for run in runs:
            if len(run) < 2:
                continue
            far = max(run, key=lambda e: abs(e['step'] - 4))
            beams.append({'measure': m['index'], 'beat': run[0]['x_beats'],
                          'beats': [e['x_beats'] for e in run],
                          'dir': 'up' if far['step'] < 4 else 'down'})
    return {'clef': use_clef, 'notes': out, 'measures': measures, 'beams': beams}
