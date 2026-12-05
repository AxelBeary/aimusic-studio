"""Tests for the music-theory layer (scales, keys, chords)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import theory  # noqa: E402


def n(pitch, start=0, dur=480, vel=90, nid=None):
    return {'id': nid or f'0:{pitch}', 'pitch': pitch, 'start_tick': start,
            'duration_ticks': dur, 'velocity': vel, 'track': 0, 'channel': 0}


def test_note_names_and_parsing():
    assert theory.parse_note('C') == 0
    assert theory.parse_note('F#') == 6
    assert theory.parse_note('Bb') == 10
    assert theory.parse_note('Cb') == 11
    assert theory.parse_note(7) == 7
    assert theory.note_name(60) == 'C4'
    assert theory.note_name(69) == 'A4'
    with pytest.raises(ValueError):
        theory.parse_note('H')


def test_scale_pitch_classes():
    assert theory.scale_pitch_classes('C', 'major') == [0, 2, 4, 5, 7, 9, 11]
    assert theory.scale_pitch_classes('A', 'minor') == [0, 2, 4, 5, 7, 9, 11]
    assert theory.scale_pitch_classes('C', 'pentatonic_major') == [0, 2, 4, 7, 9]
    assert len(theory.scale_pitch_classes('C', 'chromatic')) == 12
    with pytest.raises(ValueError):
        theory.scale_pitch_classes('C', 'nope')


def test_scale_pitches_range():
    pitches = theory.scale_pitches('C', 'major', 60, 72)
    assert pitches[:3] == [60, 62, 64]
    assert all(p % 12 in {0, 2, 4, 5, 7, 9, 11} for p in pitches)


def test_snap_to_scale_moves_to_nearest():
    # C# (61) is equidistant between C(60) and D(62) -> ties go up
    out = theory.snap_to_scale([n(61), n(66), n(60)], 'C', 'major')
    # 61 -> 62 (D), 66 -> 67 (G, tie resolved upward), 60 already in scale
    assert [x['pitch'] for x in out] == [62, 67, 60]
    assert len(out) == 3
    # already in scale -> untouched
    assert [x['pitch'] for x in theory.snap_to_scale(
        [n(64), n(67)], 'C', 'major')] == [64, 67]
    # input not mutated
    src = [n(61)]
    theory.snap_to_scale(src, 'C', 'major')
    assert src[0]['pitch'] == 61
    assert theory.snap_to_scale([], 'C', 'major') == []


def test_chord_pitches_and_specs():
    assert theory.chord_pitches(60, 'maj') == [60, 64, 67]
    assert theory.chord_pitches(60, 'maj7') == [60, 64, 67, 71]
    assert theory.chord_pitches(57, 'min7') == [57, 60, 64, 67]
    spec = theory.chord_from_spec('Cmaj7', octave=4)
    assert spec['pitches'] == [60, 64, 67, 71]
    assert spec['label'] == 'Cmaj7'
    spec2 = theory.chord_from_spec('Am7')
    assert spec2['root'] == 9 and spec2['quality'] == 'min7'
    assert theory.parse_chord('F#:dim') == (6, 'dim')
    with pytest.raises(ValueError):
        theory.chord_pitches(60, 'weird')


def test_diatonic_chords_c_major():
    chords = theory.diatonic_chords('C', 'major')
    assert [c['roman'] for c in chords] == ['I', 'ii', 'iii', 'IV', 'V', 'vi', 'vii°']
    assert chords[0]['pitches'] == [60, 64, 67]      # C
    assert chords[1]['pitches'] == [62, 65, 69]      # Dm
    assert chords[4]['pitches'] == [67, 71, 74]      # G
    assert chords[6]['quality'] == 'dim'


def test_detect_key_major_and_minor():
    major_scale = [60, 62, 64, 65, 67, 69, 71, 72]
    res = theory.detect_key([n(p) for p in major_scale])
    assert res['root_name'] == 'C' and res['scale'] == 'major'

    minor_scale = [57, 59, 60, 62, 64, 65, 67, 69]   # A natural minor
    res2 = theory.detect_key([n(p, start=i * 480) for i, p in enumerate(minor_scale)])
    assert res2['root_name'] == 'A' and res2['scale'] == 'minor'


def test_detect_key_empty():
    res = theory.detect_key([])
    assert res['ok'] is False and res['root'] == 0
