"""Regression tests for the edit path.

The important one is test_only_named_notes_move — the first implementation
edited MIDI delta-times and shifted 87 notes while asked to move 3.
"""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.edit import read_notes, save_edited  # noqa: E402


def build_midi(path, notes, tpb=480):
    """notes: [(pitch, start_tick, dur, velocity)] on one track."""
    mid = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    events = []
    for pitch, start, dur, vel in notes:
        events.append((start, 1, pitch, vel))
        events.append((start + dur, 0, pitch, 0))
    events.sort(key=lambda e: (e[0], e[1]))
    prev = 0
    for tick, on, pitch, vel in events:
        delta = tick - prev
        prev = tick
        if on:
            tr.append(mido.Message('note_on', note=pitch, velocity=vel, time=delta))
        else:
            tr.append(mido.Message('note_off', note=pitch, velocity=0, time=delta))
    mid.save(str(path))
    return path


@pytest.fixture
def sample(tmp_path):
    notes = [(60, 0, 480, 80), (64, 480, 480, 70), (67, 960, 480, 60),
             (72, 1440, 960, 90), (55, 2400, 480, 50)]
    return build_midi(tmp_path / 'in.mid', notes)


def test_read_notes_ids_are_unique(sample):
    doc = read_notes(sample)
    ids = [n['id'] for t in doc['tracks'] for n in t['notes']]
    assert len(ids) == len(set(ids)) == 5


def test_only_named_notes_move(sample, tmp_path):
    """Moving 1 note must not shift the others. This is the delta-time bug."""
    doc = read_notes(sample)
    notes = [n for t in doc['tracks'] for n in t['notes']]
    target = notes[0]
    out = tmp_path / 'out.mid'
    save_edited(sample, [{'id': target['id'], 'start_tick': 240}], out)

    after = read_notes(out)
    after_notes = [n for t in after['tracks'] for n in t['notes']]
    starts = sorted(n['start_tick'] for n in after_notes)
    assert starts == [240, 480, 960, 1440, 2400], starts


def test_velocity_and_pitch_change(sample, tmp_path):
    doc = read_notes(sample)
    n = [x for t in doc['tracks'] for x in t['notes']][0]
    out = tmp_path / 'out.mid'
    save_edited(sample, [{'id': n['id'], 'pitch': 62, 'velocity': 111}], out)
    after = [x for t in read_notes(out)['tracks'] for x in t['notes']]
    hit = [x for x in after if x['start_tick'] == n['start_tick']
           and x['velocity'] == 111]
    assert hit and hit[0]['pitch'] == 62


def test_note_count_is_preserved(sample, tmp_path):
    doc = read_notes(sample)
    n = [x for t in doc['tracks'] for x in t['notes']][0]
    out = tmp_path / 'out.mid'
    save_edited(sample, [{'id': n['id'], 'duration_ticks': 120}], out)
    after = [x for t in read_notes(out)['tracks'] for x in t['notes']]
    assert len(after) == 5


def test_unknown_id_refuses_to_save(sample, tmp_path):
    """A partial save would silently lose edits, so it must raise instead."""
    out = tmp_path / 'out.mid'
    with pytest.raises(ValueError):
        save_edited(sample, [{'id': '99:99', 'pitch': 60}], out)
    assert not out.exists()


def test_source_is_untouched(sample, tmp_path):
    before = sample.read_bytes()
    doc = read_notes(sample)
    n = [x for t in doc['tracks'] for x in t['notes']][0]
    save_edited(sample, [{'id': n['id'], 'pitch': 99}], tmp_path / 'o.mid')
    assert sample.read_bytes() == before
