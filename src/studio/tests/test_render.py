"""Tests for the audio side: track mixing and WAV summing (no FluidSynth)."""
import sys
import wave
from array import array
from pathlib import Path

import mido

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.render import apply_mix, mix_wavs, render  # noqa: E402


def build(tmp_path, tracks):
    mid = mido.MidiFile(ticks_per_beat=480)
    for name, program, notes in tracks:
        tr = mido.MidiTrack()
        mid.tracks.append(tr)
        tr.append(mido.MetaMessage('track_name', name=name, time=0))
        tr.append(mido.Message('program_change', program=program, channel=0, time=0))
        events = []
        for pitch, start in notes:
            events.append((start, 1, pitch))
            events.append((start + 240, 0, pitch))
        events.sort()
        prev = 0
        for tick, on, pitch in events:
            tr.append(mido.Message('note_on' if on else 'note_off', note=pitch,
                                   velocity=90 if on else 0, time=tick - prev))
            prev = tick
    out = tmp_path / 'in.mid'
    mid.save(str(out))
    return out


def test_apply_mix_writes_volume_and_pan(tmp_path):
    src = build(tmp_path, [('a', 0, [(60, 0)]), ('b', 0, [(64, 0)])])
    dst = tmp_path / 'mix.mid'
    ok, msg = apply_mix(src, dst, gains={0: (90, 20), 1: (40, 100)})
    assert ok, msg
    mid = mido.MidiFile(str(dst))
    ccs = {(m.channel, m.control, m.value) for m in mid.tracks[0]
           if m.type == 'control_change'}
    assert (0, 7, 90) in ccs and (0, 10, 20) in ccs
    ccs1 = {(m.control, m.value) for m in mid.tracks[1] if m.type == 'control_change'}
    assert (7, 40) in ccs1 and (10, 100) in ccs1


def test_apply_mix_empties_muted_track(tmp_path):
    src = build(tmp_path, [('a', 0, [(60, 0)]), ('b', 0, [(64, 0)])])
    dst = tmp_path / 'mix.mid'
    ok, _ = apply_mix(src, dst, mute=[1])
    assert ok
    mid = mido.MidiFile(str(dst))
    assert not [m for m in mid.tracks[1] if m.type == 'note_on']
    assert mid.tracks[1].name == 'b'          # meta kept


def _wav(path, samples, channels=1, sr=8000):
    with wave.open(str(path), 'wb') as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(array('h', samples).tobytes())
    return path


def test_mix_wavs_sums_and_clips(tmp_path):
    a = _wav(tmp_path / 'a.wav', [100, 200, 300, -32000])
    b = _wav(tmp_path / 'b.wav', [50, 100, 32767, -32768])
    out = tmp_path / 'mix.wav'
    ok, msg = mix_wavs([a, b], out)
    assert ok, msg
    with wave.open(str(out), 'rb') as r:
        got = array('h')
        got.frombytes(r.readframes(r.getnframes()))
    # 300+32767 and -32000-32768 both clip to the int16 bounds
    assert list(got) == [150, 300, 32767, -32768]


def test_mix_wavs_pads_shorter_stem(tmp_path):
    a = _wav(tmp_path / 'a.wav', [10, 10, 10, 10])
    b = _wav(tmp_path / 'b.wav', [1, 1])
    out = tmp_path / 'mix.wav'
    assert mix_wavs([a, b], out)[0]
    with wave.open(str(out), 'rb') as r:
        got = array('h')
        got.frombytes(r.readframes(r.getnframes()))
    assert list(got) == [11, 11, 10, 10]


def test_mix_wavs_format_mismatch_is_reported(tmp_path):
    a = _wav(tmp_path / 'a.wav', [1, 2], sr=8000)
    b = _wav(tmp_path / 'b.wav', [1, 2], sr=44100)
    ok, msg = mix_wavs([a, b], tmp_path / 'mix.wav')
    assert not ok and 'mismatch' in msg


def test_render_passes_argv_without_shell(tmp_path, monkeypatch):
    midi = tmp_path / 'a.mid'
    midi.write_bytes(b'MThd')
    sf = tmp_path / 'a.sf2'
    sf.write_bytes(b'x')
    fs = tmp_path / 'fluidsynth'
    fs.write_bytes(b'x')
    out = tmp_path / 'out.wav'
    captured = {}

    class Proc:
        returncode = 0
        stderr = ''
        stdout = ''

    def fake_run(cmd, **kw):
        captured['cmd'] = cmd
        captured['kw'] = kw
        out.write_bytes(b'RIFF')
        return Proc()

    monkeypatch.setattr('studio.render.subprocess.run', fake_run)
    ok, _dt, _msg = render(midi, out, sf, fs)
    assert ok is True
    assert isinstance(captured['cmd'], list)
    assert captured['cmd'][0] == str(fs)
    assert captured['kw'].get('shell') is False

