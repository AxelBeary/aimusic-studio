# -*- coding: utf-8 -*-
# Zero-length note edits must not silently stretch to one tick (rev-overlap O-5).
import mido

from studio import edit, midi


def _source(path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('z')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=0))
    track.append(mido.Message('note_on', note=64, velocity=80, time=480))
    track.append(mido.Message('note_off', note=64, velocity=0, time=240))
    mid.save(str(path))
    return path


def _notes(path):
    return midi.build(str(path))['tracks'][0]['notes']


def test_velocity_edit_keeps_a_zero_length_note_at_zero(tmp_path):
    source = _source(tmp_path / 'z.mid')
    first = _notes(source)[0]
    assert first[6] == 0
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': first[4], 'velocity': 99}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    assert after[0][6] == 0, 'a velocity edit must not stretch the note'
    assert after[0][3] == 99


def test_moving_a_zero_length_note_normalizes_to_one_tick(tmp_path):
    source = _source(tmp_path / 'z.mid')
    first = _notes(source)[0]
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': first[4], 'start_tick': 120}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    moved = next(n for n in after if n[5] == 120)
    assert moved[6] == 1, 'a moved zero-length note needs a real length'
def test_pitch_edit_keeps_a_zero_length_note_at_zero(tmp_path):
    source = _source(tmp_path / 'z.mid')
    first = _notes(source)[0]
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': first[4], 'pitch': 62}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    changed = next(n for n in after if n[2] == 62)
    assert changed[6] == 0, 're-pitching must not stretch the note'


def test_shrinking_a_note_to_zero_keeps_zero(tmp_path):
    source = _source(tmp_path / 'z.mid')
    second = _notes(source)[1]
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': second[4], 'duration_ticks': 0}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    shrunk = next(n for n in after if n[5] == 480)
    assert shrunk[6] == 0


def test_zero_length_before_a_same_key_note_stays_zero(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('same')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=0))
    track.append(mido.Message('note_on', note=60, velocity=70, time=480))
    track.append(mido.Message('note_off', note=60, velocity=0, time=480))
    source = tmp_path / 'same.mid'
    mid.save(str(source))
    first = _notes(source)[0]
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': first[4], 'pitch': 62}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    changed = next(n for n in after if n[2] == 62)
    assert changed[6] == 0
    assert next(n for n in after if n[2] == 60 and n[5] == 480)[6] == 480
def test_shrinking_first_of_two_same_start_notes_hits_its_twinless_occurrence(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('twin')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_on', note=60, velocity=70, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=240))
    track.append(mido.Message('note_off', note=60, velocity=0, time=240))
    source = tmp_path / 'twin.mid'
    mid.save(str(source))
    before = _notes(source)
    assert sorted(n[6] for n in before) == [240, 480]
    first = next(n for n in before if n[6] == 480)
    raw, _counts, _ids = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': first[4], 'duration_ticks': 0}]})
    out = tmp_path / 'o.mid'
    out.write_bytes(raw)
    after = _notes(out)
    shrunk = next(n for n in after if n[4] == first[4])
    assert shrunk[6] == 0, 'the named occurrence must be the one that shrinks'
    assert shrunk[3] == first[3]
    twin = next(n for n in after if n[4] != first[4])
    assert twin[6] == 240 and twin[3] == 70


