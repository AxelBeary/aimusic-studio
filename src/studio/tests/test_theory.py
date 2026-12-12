"""Tests for the music-theory layer (scales, keys, chords)."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import theory  # noqa: E402


def n(pitch, start=0, dur=480, vel=90, nid=None, tpb=None):
    note = {'id': nid or f'0:{pitch}', 'pitch': pitch, 'start_tick': start,
            'duration_ticks': dur, 'velocity': vel, 'track': 0, 'channel': 0}
    if tpb is not None:
        note['tpb'] = tpb
    return note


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


# ────────────────────────── detect_key alternatives ──────────────────────────
def test_detect_key_alternatives_and_confidence():
    res = theory.detect_key([n(p) for p in [60, 62, 64, 65, 67, 69, 71, 72]])
    assert res['root_name'] == 'C' and res['scale'] == 'major'
    assert 0.0 <= res['confidence'] <= 1.0
    assert res['confidence'] > 0.5
    alts = res['alternatives']
    assert 2 <= len(alts) <= 3
    for alt in alts:
        assert set(alt) == {'root', 'root_name', 'scale', 'score'}
        assert alt['root_name'] != 'C'
    # distinct roots, best first
    assert len({a['root_name'] for a in alts}) == len(alts)
    scores = [a['score'] for a in alts]
    assert scores == sorted(scores, reverse=True)


def test_detect_key_confidence_is_low_for_ambiguous_input():
    chromatic = theory.detect_key([n(p) for p in range(60, 72)])
    clear = theory.detect_key([n(p) for p in [60, 62, 64, 65, 67, 69, 71, 72]])
    assert chromatic['confidence'] == 0.0
    assert clear['confidence'] > chromatic['confidence']


def test_detect_key_minimal_note_dicts():
    res = theory.detect_key([{'pitch': 60}, {'pitch': 64}])
    assert res['ok'] is True
    assert res['alternatives']


# ────────────────────────── scale_degree ──────────────────────────
def test_scale_degree_in_key():
    assert theory.scale_degree(64, 'C') == {
        'degree': 3, 'alteration': 0, 'label': '3', 'in_key': True}
    assert theory.scale_degree(60, 'A', 'minor') == {
        'degree': 3, 'alteration': 0, 'label': '3', 'in_key': True}


def test_scale_degree_chromatic_spellings():
    assert theory.scale_degree(63, 'C')['label'] == 'b3'
    assert theory.scale_degree(66, 'C')['label'] == '#4'
    assert theory.scale_degree(61, 'C')['label'] == 'b2'
    out = theory.scale_degree(68, 'C')
    assert out == {'degree': 6, 'alteration': -1, 'label': 'b6', 'in_key': False}


def test_scale_degree_out_of_range_and_strings():
    # 200 % 12 == 8 -> b6 in C major; no crash on out-of-range MIDI
    assert theory.scale_degree(200, 'C') == theory.scale_degree(8, 'C')
    assert theory.scale_degree(-1, 'C')['degree'] == 7
    assert theory.scale_degree('F#', 'C')['label'] == '#4'
    with pytest.raises(ValueError):
        theory.scale_degree(60, 'C', 'nope')


def test_scale_degree_pentatonic():
    assert theory.scale_degree(62, 'C', 'pentatonic_major') == {
        'degree': 2, 'alteration': 0, 'label': '2', 'in_key': True}
    # F# is not in C pentatonic: nearest are F (degree 4) and G (degree 5)
    assert theory.scale_degree(66, 'C', 'pentatonic_major')['in_key'] is False


# ────────────────────────── analyze_chords ──────────────────────────
KEY_C = {'root': 0, 'scale': 'major'}


def test_analyze_chords_basic():
    out = theory.analyze_chords([n(60), n(64), n(67)], key=KEY_C)
    assert len(out) == 1
    chord = out[0]
    assert chord['start_tick'] == 0 and chord['end_tick'] == 1920
    assert chord['root'] == 0 and chord['root_name'] == 'C'
    assert chord['quality'] == 'maj' and chord['inversion'] == 0
    assert chord['roman'] == 'I' and chord['label'] == 'C'
    assert chord['pitches'] == [60, 64, 67]


def test_analyze_chords_inversions():
    first = theory.analyze_chords([n(64), n(67), n(72)], key=KEY_C)[0]
    assert first['inversion'] == 1
    assert first['roman'] == 'I6' and first['label'] == 'C/E'
    # G7 in first inversion (B in the bass) -> V65
    v65 = theory.analyze_chords([n(59), n(62), n(65), n(67)], key=KEY_C)[0]
    assert v65['root_name'] == 'G' and v65['quality'] == 'dom7'
    assert v65['inversion'] == 1 and v65['roman'] == 'V65'


def test_analyze_chords_secondary_dominant():
    out = theory.analyze_chords([n(62), n(66), n(69)], key=KEY_C)[0]
    assert out['roman'] == 'V/V'
    assert theory.analyze_chords([n(60), n(64), n(67), n(70)], key=KEY_C)[0]['roman'] == 'V7/IV'


def test_analyze_chords_unknown_and_single_note():
    unknown = theory.analyze_chords([n(60), n(61), n(64)], key=KEY_C)[0]
    assert unknown['quality'] == 'unknown' and unknown['roman'] == '?'
    assert unknown['root_name'] == 'C'
    single = theory.analyze_chords([n(60)], key=KEY_C)[0]
    assert single['quality'] == 'unknown' and single['pitches'] == [60]


def test_analyze_chords_empty_and_out_of_range():
    assert theory.analyze_chords([]) == []
    # 200 is out of MIDI range but its pitch class (G#) still fits a C augmented chord
    out = theory.analyze_chords([n(60), n(64), n(200)], key=KEY_C)[0]
    assert out['quality'] == 'aug' and out['roman'] == 'I+'
    assert out['pitches'] == [60, 64, 200]


def test_analyze_chords_windows():
    two_bars = [n(60, 0, tpb=480), n(64, 0, tpb=480), n(67, 0, tpb=480),
                n(65, 1920, tpb=480), n(69, 1920, tpb=480), n(72, 1920, tpb=480)]
    out = theory.analyze_chords(two_bars, key=KEY_C)
    assert [(c['start_tick'], c['end_tick']) for c in out] == [(0, 1920), (1920, 3840)]
    assert [c['roman'] for c in out] == ['I', 'IV']
    # explicit window overrides the tpb-derived bar
    small = theory.analyze_chords(two_bars, key=KEY_C, window_ticks=480)
    assert [c['roman'] for c in small] == ['I', 'IV']


def test_analyze_chords_note_spanning_windows():
    notes = [n(60, 0, dur=3000), n(64, 0), n(67, 0)]
    out = theory.analyze_chords(notes, key=KEY_C)
    assert [c['roman'] for c in out] == ['I', '?']
    assert out[1]['pitches'] == [60]


def test_analyze_chords_key_omitted_uses_detect_key():
    prog = []
    for bar, chord in enumerate([[60, 64, 67], [65, 69, 72], [67, 71, 74], [60, 64, 67]]):
        prog += [n(p, bar * 1920, tpb=480) for p in chord]
    out = theory.analyze_chords(prog)
    assert [c['roman'] for c in out] == ['I', 'IV', 'V', 'I']
    assert theory.analyze_chords(prog, key={'root_name': 'C', 'scale': 'major'})[0]['roman'] == 'I'


def test_analyze_chords_rejects_bad_window():
    with pytest.raises(ValueError):
        theory.analyze_chords([n(60)], window_ticks=0)


# ────────────────────────── voice leading ──────────────────────────
def test_voice_leading_cost_movement():
    assert theory.voice_leading_cost([60, 64, 67], [62, 65, 69]) == 5.0
    assert theory.voice_leading_cost([60], [62]) == 2.0


def test_voice_leading_cost_crossing_penalty():
    # 60->65 (+5) and 64->62 (-2) swap register: 7 movement + 6 penalty
    assert theory.voice_leading_cost([60, 64], [65, 62]) == 13.0


def test_voice_leading_cost_empty_and_length_mismatch():
    assert theory.voice_leading_cost([], []) == 0.0
    assert theory.voice_leading_cost([], [60, 64]) == 24.0
    assert theory.voice_leading_cost([60], [60, 64, 67]) == 24.0


def test_voice_leading_cost_out_of_range():
    assert theory.voice_leading_cost([-1], [0]) == 1.0
    assert theory.voice_leading_cost([200], [201]) == 1.0


# ────────────────────────── parallels ──────────────────────────
def test_check_parallels_fifth_and_octave():
    fifth = theory.check_parallels([[60, 67], [62, 69]])
    assert fifth == [{'type': 'parallel_fifth', 'chord': 0, 'next_chord': 1,
                      'voices': [0, 1], 'pitches': [60, 67, 62, 69]}]
    octave = theory.check_parallels([[60, 72], [62, 74]])
    assert [i['type'] for i in octave] == ['parallel_octave']


def test_check_parallels_hidden_fifth():
    issues = theory.check_parallels([[60, 64], [62, 69]])
    assert [i['type'] for i in issues] == ['hidden_fifth']
    assert issues[0]['pitches'] == [60, 64, 62, 69]


def test_check_parallels_crossing_and_overlap():
    crossing = theory.check_parallels([[60, 64], [65, 62]])
    assert [i['type'] for i in crossing] == ['voice_crossing']
    overlap = theory.check_parallels([[60, 72], [73, 74]])
    assert [i['type'] for i in overlap] == ['voice_overlap']


def test_check_parallels_clean_and_empty():
    assert theory.check_parallels([[60, 64, 67], [59, 62, 67]]) == []
    assert theory.check_parallels([]) == []
    assert theory.check_parallels([[60, 64, 67]]) == []


def test_check_parallels_out_of_range():
    issues = theory.check_parallels([[200, 207], [202, 209]])
    assert [i['type'] for i in issues] == ['parallel_fifth']
    assert issues[0]['pitches'] == [200, 207, 202, 209]


def test_chord_pitches_high_root_keeps_distinct_pitches():
    pitches = theory.chord_pitches('B', 'maj9', 8)
    assert len(pitches) == len(set(pitches))
    assert all(0 <= p <= 127 for p in pitches)


def test_parse_note_rejects_out_of_range_integer():
    with pytest.raises(ValueError):
        theory.parse_note(15)


def test_snap_to_scale_stays_inside_bounds_and_scale():
    notes = [{'pitch': 61, 'id': 'x'}, {'pitch': 66, 'id': 'y'}]
    out = theory.snap_to_scale(notes, 'C', 'major', lo=60, hi=61)
    scale = set(theory.scale_pitch_classes('C', 'major'))
    assert all(60 <= n['pitch'] <= 61 and n['pitch'] % 12 in scale for n in out)
    with pytest.raises(ValueError):
        theory.snap_to_scale(notes, 'C', 'major', lo=70, hi=60)


def test_diatonic_chords_rejects_non_seven_note_scale():
    with pytest.raises(ValueError):
        theory.diatonic_chords('C', 'chromatic')
