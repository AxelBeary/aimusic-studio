"""Regression tests for two small bugs found while reading the save paths.

1. `engine.offset()` wrote `time.time()` into the offsets cache on the success
   path, but `engine.py` never imported `time`: any uncached, successful
   alignment ended in `NameError` (CLI and MCP `offset` both).
2. `edit.py` passed `_dominant_channel(...)` as the *default* argument of
   `dict.get('channel', ...)`. Python evaluates that default eagerly, so every
   add scanned the whole track even when the caller had supplied `channel`
   (10k adds on a 25k-event track: ~70 s, two scans per add).
"""
import sys
import types
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import align, edit, engine  # noqa: E402
from studio.config import resolve  # noqa: E402


def build_midi(path):
    """Three notes on one channel-0 track, 480 tpb."""
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    prev = 0
    for pitch, start, dur in ((60, 0, 240), (64, 480, 240), (67, 960, 240)):
        tr.append(mido.Message('note_on', note=pitch, velocity=90,
                               time=start - prev))
        tr.append(mido.Message('note_off', note=pitch, velocity=0, time=dur))
        prev = start + dur
    mid.save(str(path))
    return path


def test_offset_uncached_success_writes_timestamp(tmp_path, monkeypatch):
    build_midi(tmp_path / 'song.mid')
    paths = resolve(tmp_path).ensure()
    eng = engine.Engine(paths)
    piece = types.SimpleNamespace(id='song', midi=tmp_path / 'song.mid',
                                  audio=tmp_path / 'song.wav')
    monkeypatch.setattr(align, 'estimate_offset',
                        lambda midi_path, audio_path: {
                            'ok': True, 'offset': 0.05, 'confidence': 0.9,
                            'method': 'test'})

    result = eng.offset(piece, force=True)

    assert result == {'ok': True, 'offset': 0.05, 'confidence': 0.9,
                      'method': 'test', 'cached': False}
    saved = align.load_offsets(paths.data)['song']
    assert saved['offset'] == 0.05
    assert isinstance(saved['at'], float) and saved['at'] > 0


def test_explicit_channel_adds_do_not_scan_the_track(tmp_path, monkeypatch):
    source = build_midi(tmp_path / 'in.mid')
    calls = []
    real = edit._dominant_channel

    def counting(flat):
        calls.append(flat)
        return real(flat)

    monkeypatch.setattr(edit, '_dominant_channel', counting)

    adds = [{'track': 0, 'channel': 3, 'start_tick': 480 * i,
             'duration_ticks': 120, 'pitch': 48 + (i % 12), 'velocity': 80}
            for i in range(10)]
    out = tmp_path / 'out.mid'
    edit.save_patch(source, {'adds': adds}, out)

    assert calls == []  # every add had an explicit channel: no scan at all
    assert [n['channel'] for n in edit.read_notes(out)['tracks'][0]['notes']
            if n['start_tick'] >= 480 * 9] == [3]

    # The implicit default still works: one add without `channel` picks the
    # track's dominant channel (0 here) and does scan.
    calls.clear()
    out2 = tmp_path / 'out2.mid'
    res = edit.save_patch(source, {'adds': [
        {'track': 0, 'start_tick': 2000, 'duration_ticks': 120,
         'pitch': 72, 'velocity': 80}]}, out2)
    assert res['added'] == 1
    assert calls, 'implicit-channel add must still resolve a default channel'
    added = [n for n in edit.read_notes(out2)['tracks'][0]['notes']
             if n['start_tick'] == 2000]
    assert [n['channel'] for n in added] == [0]
