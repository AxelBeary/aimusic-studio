"""Tests for the pure-Python music metrics (ported from muspy, MIT)."""
import math
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import metrics, midi  # noqa: E402


def note(pitch, start=0, dur=480, track=0, vel=90):
    return {'id': f'{track}:{start}:{pitch}', 'pitch': pitch, 'start_tick': start,
            'duration_ticks': dur, 'velocity': vel, 'track': track, 'channel': 0}


def test_pitch_metrics():
    notes = [note(60), note(64), note(67), note(60)]
    assert metrics.n_pitches_used(notes) == 3
    assert metrics.n_pitch_classes_used(notes) == 3
    assert metrics.pitch_range(notes) == 7
    assert metrics.pitch_range([]) == 0


def test_scale_metrics():
    c_major = [note(p) for p in (60, 62, 64, 65, 67, 69, 71)]
    assert metrics.pitch_in_scale_rate(c_major, 0, 'major') == 1.0
    assert metrics.scale_consistency(c_major) == 1.0
    assert math.isnan(metrics.pitch_in_scale_rate([], 0, 'major'))
    with pytest.raises(ValueError):
        metrics.pitch_in_scale_rate(c_major, 0, 'dorian')


def test_entropy():
    assert metrics.pitch_entropy([note(60)]) == 0.0
    uniform = [note(pc) for pc in range(12)]
    assert metrics.pitch_class_entropy(uniform) == pytest.approx(math.log2(12))


def test_polyphony_and_rate():
    two = [note(60, 0, 480), note(64, 0, 480)]
    assert metrics.polyphony(two) == 2.0
    three = two + [note(67, 0, 480)]
    assert metrics.polyphony_rate(three) == 1.0
    assert metrics.polyphony_rate(two) == 0.0        # threshold is strictly > 2
    assert math.isnan(metrics.polyphony([]))


def test_empty_rates():
    notes = [note(60, 0, 480), note(64, 1920, 480)]
    assert metrics.empty_beat_rate(notes, 480) == pytest.approx(1 / 3)
    assert metrics.empty_measure_rate(notes, 960) == pytest.approx(1 / 3)
    assert math.isnan(metrics.empty_beat_rate([], 480))


def test_groove_consistency():
    bar = [240 * i for i in range(4)]
    steady = [note(36, t, 120, track=1) for t in bar + [960 + t for t in bar]]
    assert metrics.groove_consistency(steady, 960) == 1.0
    shifted = steady[:-1] + [note(36, 1680 + 120, 120, track=1)]
    assert metrics.groove_consistency(shifted, 960) < 1.0
    assert math.isnan(metrics.groove_consistency([note(36)], 960))


def _doc():
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    melody = mido.MidiTrack()
    mid.tracks.append(melody)
    melody.append(mido.MetaMessage('track_name', name='Lead', time=0))
    for pitch in (60, 64):
        melody.append(mido.Message('note_on', note=pitch, velocity=90, time=0))
        melody.append(mido.Message('note_off', note=pitch, velocity=0, time=480))
    drums = mido.MidiTrack()
    mid.tracks.append(drums)
    drums.append(mido.MetaMessage('track_name', name='Kit', time=0))
    drums.append(mido.Message('program_change', program=0, channel=9, time=0))
    drums.append(mido.Message('note_on', note=36, velocity=100, channel=9, time=0))
    drums.append(mido.Message('note_off', note=36, velocity=0, channel=9, time=120))
    return midi.document(mid)


def test_analyze_document_is_json_safe_and_ignores_drums():
    res = metrics.analyze(_doc())
    assert res['notes'] == 2
    assert res['n_pitches_used'] == 2          # drum pitch 36 excluded
    assert res['pitch_range'] == 4
    for value in res.values():
        assert not (isinstance(value, float) and math.isnan(value))
