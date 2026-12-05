# -*- coding: utf-8 -*-
"""Tests for studio.align.

All audio is synthesized with the standard library -- no external assets and
no third-party audio stack. Run only this file:

    cd src/studio && python -m pytest tests/test_align.py -q
"""
import math
import struct
import sys
import wave
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import align  # noqa: E402

SR = 44100
TPB = 480
TEMPO = 500000            # 120 bpm -> 960 ticks per second


# --------------------------------------------------------------------------
# builders
# --------------------------------------------------------------------------
def _save_events(path, events, tpb=TPB):
    """Write absolute-tick events; mido needs delta times."""
    events = sorted(events, key=lambda item: item[0])
    mid = mido.MidiFile(ticks_per_beat=tpb)
    track = mido.MidiTrack()
    mid.tracks.append(track)
    previous = 0
    for tick, message in events:
        track.append(message.copy(time=tick - previous))
        previous = tick
    mid.save(str(path))


def _midi_at_seconds(path, seconds, tpb=TPB, tempo=TEMPO):
    """One short note per onset time (seconds) at a fixed tempo."""
    ticks_per_second = tpb * 1_000_000 / tempo
    events = [(0, mido.MetaMessage('set_tempo', tempo=tempo))]
    for when in seconds:
        tick = int(round(when * ticks_per_second))
        events.append((tick, mido.Message('note_on', note=60, velocity=90)))
        events.append((tick + 60, mido.Message('note_off', note=60, velocity=0)))
    tail = int(round(max(seconds) * ticks_per_second)) + 480
    events.append((tail, mido.MetaMessage('end_of_track')))
    _save_events(path, events, tpb=tpb)


def _write_pulses(path, duration, pulses, sr=SR, pulse_sec=0.03):
    """16-bit mono WAV: silence plus one short decaying 880 Hz burst per pulse."""
    total = int(round(duration * sr))
    buffer = bytearray(total * 2)

    def put(index, value):
        if 0 <= index < total:
            struct.pack_into('<h', buffer, index * 2, value)

    for start_sec in pulses:
        start = int(round(start_sec * sr))
        length = int(round(pulse_sec * sr))
        for i in range(length):
            envelope = math.exp(-i / (0.008 * sr))
            sample = 0.6 * envelope * math.sin(2 * math.pi * 880 * i / sr)
            put(start + i, int(round(sample * 32767)))

    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sr)
        handle.writeframes(bytes(buffer))


def _shifted_paths(tmp_path, midi_onsets_sec, lag, audio_duration):
    """A MIDI at the given onsets plus a WAV whose pulses sit at onset + lag."""
    midi = tmp_path / 'piece.mid'
    wav = tmp_path / 'piece.wav'
    _midi_at_seconds(midi, midi_onsets_sec)
    pulses = [when + lag for when in midi_onsets_sec]
    _write_pulses(wav, audio_duration, pulses)
    return midi, wav


# --------------------------------------------------------------------------
# 1) known lag
# --------------------------------------------------------------------------
def test_estimate_offset_recovers_known_lag(tmp_path):
    # MIDI onsets at 0..4 s; audio pulses deliberately 0.35 s later, and the
    # render is 1.5 s longer than the MIDI (the real-world reverb tail shape).
    midi, wav = _shifted_paths(tmp_path, [0, 1, 2, 3, 4], 0.35, 6.5)
    result = align.estimate_offset(midi, wav)

    assert set(result) >= {'ok', 'offset', 'confidence', 'method', 'detail',
                           'audio_duration', 'midi_duration'}
    assert result['ok'] is True, result['detail']
    assert abs(result['offset'] - 0.35) <= 0.06, result
    assert 0.0 <= result['confidence'] <= 1.0
    # Onsets exactly 1 s apart are a periodic train: several lags correlate
    # equally well, so the confidence is deliberately low here. The irregular
    # case below is the one that must score high.
    assert result['offset'] == pytest.approx(0.35, abs=0.06)
    assert 'xcorr' in result['method']
    assert result['audio_duration'] == pytest.approx(6.5, abs=0.01)
    assert result['midi_duration'] == pytest.approx(4.5, abs=0.01)


def test_confidence_is_high_for_irregular_onsets(tmp_path):
    # Real music is not on a metronomic grid: the peak must then stand out.
    onsets = [0.0, 0.37, 1.21, 1.95, 2.70, 3.61, 4.33]
    midi, wav = _shifted_paths(tmp_path, onsets, 0.35, 6.5)
    result = align.estimate_offset(midi, wav)
    assert result['ok'] is True, result['detail']
    assert abs(result['offset'] - 0.35) <= 0.06, result
    assert result['confidence'] > 0.4, result


def test_negative_lag_means_audio_starts_earlier(tmp_path):
    # Onsets 1..5 s, audio pulses 0.4 s earlier -> negative offset.
    midi, wav = _shifted_paths(tmp_path, [1, 2, 3, 4, 5], -0.4, 6.0)
    result = align.estimate_offset(midi, wav)
    assert result['ok'] is True, result['detail']
    assert abs(result['offset'] - (-0.4)) <= 0.06, result


def test_offset_survives_leading_silence(tmp_path):
    # 1.5 s of silence in front of the audio must not move the estimate.
    midi, wav = _shifted_paths(tmp_path, [1.5, 2.5, 3.5, 4.5, 5.5], 0.35, 8.0)
    result = align.estimate_offset(midi, wav, max_lag=3.0)
    assert result['ok'] is True, result['detail']
    assert abs(result['offset'] - 0.35) <= 0.06, result


# --------------------------------------------------------------------------
# 2) silence
# --------------------------------------------------------------------------
def test_silent_audio_is_rejected(tmp_path):
    midi, wav = _shifted_paths(tmp_path, [0, 1, 2, 3, 4], 0.0, 6.5)
    _write_pulses(wav, 6.5, [])          # rebuild as pure zeros
    result = align.estimate_offset(midi, wav)
    assert result['ok'] is False
    assert result['offset'] == 0.0
    assert result['confidence'] == 0.0
    assert result['method'] == 'none'
    assert '静音' in result['detail']


# --------------------------------------------------------------------------
# 3) broken / missing files (documented: ok=False, never raise)
# --------------------------------------------------------------------------
def test_broken_inputs_report_not_ok_instead_of_raising(tmp_path):
    good_midi, good_wav = _shifted_paths(tmp_path, [0, 1, 2, 3, 4], 0.35, 6.5)

    empty_wav = tmp_path / 'empty.wav'
    empty_wav.write_bytes(b'')
    garbage_wav = tmp_path / 'garbage.wav'
    garbage_wav.write_bytes(b'RIFFxxxx')
    empty_midi = tmp_path / 'empty.mid'
    empty_midi.write_bytes(b'')
    garbage_midi = tmp_path / 'garbage.mid'
    garbage_midi.write_bytes(b'not a midi file')

    for bad_audio in (empty_wav, garbage_wav, tmp_path / 'missing.wav'):
        result = align.estimate_offset(good_midi, bad_audio)
        assert result['ok'] is False
        assert isinstance(result['detail'], str) and result['detail']

    for bad_midi in (empty_midi, garbage_midi, tmp_path / 'missing.mid'):
        result = align.estimate_offset(bad_midi, good_wav)
        assert result['ok'] is False
        assert isinstance(result['detail'], str) and result['detail']

    # Low-level contract, asserted as documented in align.py:
    with pytest.raises(FileNotFoundError):
        align.midi_onsets(tmp_path / 'missing.mid')
    with pytest.raises(ValueError):
        align.midi_onsets(empty_midi)
    with pytest.raises(ValueError):
        align.midi_onsets(garbage_midi)
    with pytest.raises(FileNotFoundError):
        align.audio_mono(tmp_path / 'missing.wav')
    with pytest.raises(ValueError):
        align.audio_mono(garbage_wav)
    assert align.audio_mono(tmp_path / 'song.mp3') is None


# --------------------------------------------------------------------------
# 4) tempo map
# --------------------------------------------------------------------------
def test_midi_onsets_respects_two_tempos(tmp_path):
    midi = tmp_path / 'two_tempos.mid'
    events = [
        (0, mido.MetaMessage('set_tempo', tempo=500000)),   # 120 bpm
        (960, mido.MetaMessage('set_tempo', tempo=250000)),  # 240 bpm at beat 2
    ]
    for tick in (0, 480, 960, 1440, 1920):
        events.append((tick, mido.Message('note_on', note=60, velocity=100)))
        events.append((tick + 60, mido.Message('note_off', note=60, velocity=0)))
    events.append((2400, mido.MetaMessage('end_of_track')))
    _save_events(midi, events)

    onsets, duration = align.midi_onsets(midi)
    expected = [0.0, 0.5, 1.0, 1.25, 1.5]
    assert len(onsets) == len(expected)
    for got, want in zip(onsets, expected):
        assert abs(got - want) <= 1e-6, (onsets, expected)
    assert abs(duration - 1.75) <= 1e-6, duration


# --------------------------------------------------------------------------
# 5) offsets file
# --------------------------------------------------------------------------
def test_save_load_offsets_round_trip(tmp_path):
    mapping = {'theme-v3': -0.3, 'score-57': 2.6, '中文曲目': 0.125}
    written = align.save_offsets(tmp_path, mapping)
    assert written == mapping
    assert align.load_offsets(tmp_path) == mapping

    raw = (tmp_path / 'offsets.json').read_bytes()
    assert not raw.startswith(b'\xef\xbb\xbf')      # no BOM
    assert b'\r\n' not in raw                        # LF only
    assert raw.endswith(b'\n')
    assert '中文曲目' in raw.decode('utf-8')

    # A corrupt or surprising file must never raise.
    target = tmp_path / 'offsets.json'
    for broken in ('{not json', '[1, 2, 3]', '{"a": "loud"}', 'null', ''):
        target.write_text(broken, encoding='utf-8')
        assert align.load_offsets(tmp_path) == {}
    assert align.load_offsets(tmp_path / 'nowhere') == {}


# --------------------------------------------------------------------------
# 6) MIDI without notes
# --------------------------------------------------------------------------
def test_midi_without_notes_is_not_ok(tmp_path):
    midi = tmp_path / 'empty_notes.mid'
    _save_events(midi, [(0, mido.MetaMessage('set_tempo', tempo=500000)),
                        (960, mido.MetaMessage('end_of_track'))])
    onsets, duration = align.midi_onsets(midi)
    assert onsets == []
    assert abs(duration - 1.0) <= 1e-6

    wav = tmp_path / 'pulses.wav'
    _write_pulses(wav, 6.5, [0.35 + k for k in range(5)])
    result = align.estimate_offset(midi, wav)
    assert result['ok'] is False
    assert 'note_on' in result['detail']
    assert result['midi_duration'] == pytest.approx(1.0, abs=1e-6)
    assert result['audio_duration'] == pytest.approx(6.5, abs=0.01)


# --------------------------------------------------------------------------
# optional fallback + decoding details
# --------------------------------------------------------------------------
def test_pure_python_fallback_degrades_visibly(tmp_path, monkeypatch):
    midi, wav = _shifted_paths(tmp_path, [0, 1, 2, 3, 4], 0.35, 6.5)
    monkeypatch.setattr(align, '_np', None)
    assert align.available()['numpy'] is False

    samples, sr = align.audio_mono(wav)
    assert isinstance(samples, list)
    assert sr == pytest.approx(SR)

    result = align.estimate_offset(midi, wav)
    assert result['ok'] is True, result['detail']
    assert abs(result['offset'] - 0.35) <= 0.08, result
    assert 'no-numpy' in result['method']
    assert '0.050' in result['method']


def test_audio_mono_downmixes_and_scales(tmp_path):
    stereo = tmp_path / 'stereo.wav'
    with wave.open(str(stereo), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b''.join(struct.pack('<hh', 16384, 8192)
                                    for _ in range(100)))
    samples, rate = align.audio_mono(stereo)
    assert rate == pytest.approx(8000.0)
    assert len(samples) == 100
    assert float(samples[0]) == pytest.approx(0.375, abs=1e-4)   # (0.5+0.25)/2

    mono24 = tmp_path / 'mono24.wav'
    payload = b''.join(struct.pack('<i', value)[:3]
                       for value in (0x400000, -0x400000))
    with wave.open(str(mono24), 'wb') as handle:
        handle.setnchannels(1)
        handle.setsampwidth(3)
        handle.setframerate(8000)
        handle.writeframes(payload)
    samples24, _ = align.audio_mono(mono24)
    assert len(samples24) == 2
    assert float(samples24[0]) == pytest.approx(0.5, abs=1e-6)
    assert float(samples24[1]) == pytest.approx(-0.5, abs=1e-6)


def test_onset_envelope_shape_and_normalisation():
    sr = 1000
    samples = [0.0] * 1000 + [0.5 * math.sin(2 * math.pi * 50 * i / sr)
                              for i in range(1000)]
    env = align.onset_envelope(samples, sr, hop=0.01)
    assert len(env) == 200               # 2000 samples, 10 samples per frame
    assert max(env) == pytest.approx(1.0, abs=1e-9)
    assert all(value >= 0.0 for value in env)


def test_available_reports_capabilities():
    info = align.available()
    assert isinstance(info['numpy'], bool)
    assert info['audio'] == 'wave'
