"""Offline A/B fixtures. No subprocess, synthesizer or playback device needed."""
import io
import struct
import wave

import mido
import pytest

from studio import review_audio
from studio.review_audio import render_pair, suggest_start


def _midi(*events, tempo_track=()):
    mid = mido.MidiFile(ticks_per_beat=100)
    if tempo_track:
        mid.tracks.append(mido.MidiTrack(tempo_track))
    mid.tracks.append(mido.MidiTrack(events))
    buf = io.BytesIO()
    mid.save(file=buf)
    return buf.getvalue()


def _cc(value, time=0):
    return mido.Message('control_change', channel=2, control=64, value=value, time=time)


def test_late_cc_uses_real_time_and_ignores_marker_and_repacked_start():
    # 4 beats at 120 bpm, then 8 at 60 bpm. The pedal changes at second 10.
    tempo = [mido.MetaMessage('set_tempo', tempo=1000000, time=400)]
    note = mido.Message('note_on', note=60, channel=2)
    marker = mido.MetaMessage('marker', text='intro', time=300)
    a = _midi(_cc(127), note, _cc(0, 1200), tempo_track=tempo)
    b = _midi(note, _cc(127), marker, _cc(60, 900), tempo_track=tempo)
    assert suggest_start(a, b) == pytest.approx(9)
    assert suggest_start(a, a) == 0
    assert suggest_start(a, _midi(note, _cc(127), marker, _cc(0, 900), tempo_track=tempo)) == 0


@pytest.mark.parametrize('event', [
    mido.Message('program_change', program=42),
    mido.Message('pitchwheel', pitch=100),
    mido.Message('note_on', note=65),
    mido.Message('note_off', note=65),
    mido.MetaMessage('set_tempo', tempo=800000),
])
def test_suggest_first_add_remove_or_move(event):
    empty = _midi()
    early = _midi(event.copy(time=1000))
    late = _midi(event.copy(time=1600))
    assert suggest_start(empty, early) == 4
    assert suggest_start(early, empty) == 4
    assert suggest_start(late, early) == suggest_start(early, late) == 4
    assert suggest_start(empty, _midi(event.copy(time=50))) == 0


def _write_wave(path, samples):
    with wave.open(str(path), 'wb') as out:
        out.setnchannels(2)
        out.setsampwidth(2)
        out.setframerate(8)
        out.writeframes(b''.join(struct.pack('<hh', n, -n) for n in samples))


def _frames(wav):
    with wave.open(io.BytesIO(wav), 'rb') as src:
        assert src.getparams()[:4] == (2, 2, 8, 16)
        return list(struct.iter_unpack('<hh', src.readframes(16)))


def test_renders_original_bytes_then_cuts_both_at_same_frame(monkeypatch):
    program = mido.Message('program_change', channel=2, program=3)
    before = _midi(program, _cc(127), _cc(0, 200))
    after = _midi(program, _cc(127), _cc(0, 600))
    paths = []

    def fake(midi, wav, soundfont, fluidsynth, *, timeout):
        assert not paths or not paths[-1].exists()
        assert midi.read_bytes() == (after if paths else before)
        assert (soundfont, fluidsynth) == ('bank', 'synth')
        assert 0 < timeout <= 60
        paths.append(midi.parent)
        _write_wave(wav, range(14) if len(paths) == 1 else range(100, 140))
        return True, 0, 'ok'

    monkeypatch.setattr(review_audio.render, 'render', fake)
    a, b = render_pair(before, after, 'synth', 'bank', start=1.25, seconds=2)
    assert _frames(a) == [(n, -n) for n in range(10, 14)] + [(0, 0)] * 12
    assert _frames(b) == [(n, -n) for n in range(110, 126)]
    assert len(paths) == 2 and all(not p.exists() for p in paths)


def test_one_side_entirely_silent_and_both_out_of_range(monkeypatch):
    short = _midi(_cc(0, 200))
    long = _midi(_cc(0, 600))

    def fake(midi, wav, *args, **kwargs):
        _write_wave(wav, range(8 if midi.read_bytes() == short else 24))
        return True, 0, 'ok'

    monkeypatch.setattr(review_audio.render, 'render', fake)
    a, b = render_pair(short, long, 'fs', 'bank', start=1, seconds=2)
    assert _frames(a) == [(0, 0)] * 16
    assert _frames(b) == [(n, -n) for n in range(8, 24)]
    with pytest.raises(ValueError, match='past both'):
        render_pair(short, long, 'fs', 'bank', start=3, seconds=2)


@pytest.mark.parametrize(('start', 'seconds'), [
    (-1, 2), (float('nan'), 2), (float('inf'), 2), (False, 2), ('0', 2),
    (0, 1.99), (0, 31), (0, None), (0, float('nan')),
])
def test_invalid_range_never_renders(monkeypatch, start, seconds):
    monkeypatch.setattr(review_audio.render, 'render', pytest.fail)
    with pytest.raises(ValueError):
        render_pair(_midi(), _midi(), 'fs', 'bank', start=start, seconds=seconds)


def test_rejects_bad_and_overlong_second_side_before_render(monkeypatch):
    monkeypatch.setattr(review_audio.render, 'render', pytest.fail)
    for bad in (b'bad', _midi(_cc(1, 120200)), b'x' * (review_audio.MAX_MIDI_BYTES + 1)):
        with pytest.raises(ValueError):
            render_pair(_midi(), bad, 'fs', 'bank', start=0, seconds=2)
    with pytest.raises(ValueError):
        suggest_start(_midi(), b'bad')


@pytest.mark.parametrize('failure', ['render', 'corrupt', 'oversize', 'truncated'])
def test_second_render_failure_discards_both_directories(monkeypatch, failure):
    paths = []

    def fake(midi, wav, *args, **kwargs):
        paths.append(midi.parent)
        _write_wave(wav, range(16))
        if len(paths) == 2:
            if failure == 'render':
                return False, 0, 'simulated failure'
            if failure == 'oversize':
                monkeypatch.setattr(review_audio, '_MAX_WAV_BYTES', 64)
            elif failure == 'corrupt':
                wav.write_bytes(b'bad')
            else:
                wav.write_bytes(wav.read_bytes()[:-4])
        return True, 0, 'ok'

    monkeypatch.setattr(review_audio.render, 'render', fake)
    with pytest.raises(RuntimeError):
        render_pair(_midi(), _midi(), 'fs', 'bank', start=0, seconds=2)
    assert len(paths) == 2 and all(not p.exists() for p in paths)
