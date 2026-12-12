# -*- coding: utf-8 -*-
"""Stable note ids and the single pairing rule (D-025 / DESIGN 20261207).

These tests are self-contained on purpose: they only use tracked code, so the
guarantees stay enforced no matter what else is in flight in the working tree.
"""
import mido

from studio import edit, midi


def _overlap_file(path, channel=3, pitch=60):
    """Two same-pitch onsets before either note_off: the classic ambiguity."""
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.Message('note_on', channel=channel, note=pitch,
                           velocity=80, time=0))
    tr.append(mido.Message('note_on', channel=channel, note=pitch,
                           velocity=70, time=120))
    tr.append(mido.Message('note_off', channel=channel, note=pitch,
                           velocity=0, time=120))
    tr.append(mido.Message('note_off', channel=channel, note=pitch,
                           velocity=0, time=240))
    mid.save(str(path))
    return path


def _notes(path):
    return midi.build(str(path))['tracks'][0]['notes']


def test_overlapping_notes_are_all_kept(tmp_path):
    """A1: nothing is dropped when the same pitch overlaps itself."""
    notes = _notes(_overlap_file(tmp_path / 'ov.mid'))
    assert len(notes) == 2


def test_pairing_is_lifo_and_shared_by_reader_and_writer(tmp_path):
    """A4: the reader and the writer agree, because there is one rule."""
    source = _overlap_file(tmp_path / 'ov.mid')
    doc_notes = _notes(source)
    # Absolute ticks are 0 / 120 / 240 / 480.  LIFO: the later onset (120) is
    # closed by the first note_off (240); the earlier onset (0) is closed by the
    # second note_off (480).
    assert sorted((n[5], n[6]) for n in doc_notes) == [(0, 480), (120, 120)]

    writer = {n['id']: n for t in edit.read_notes(source)['tracks']
              for n in t['notes']}
    assert {n[4] for n in doc_notes} == set(writer), (
        'reader and writer must produce the same ids')
    for n in doc_notes:
        w = writer[n[4]]
        assert (w['start_tick'], w['duration_ticks']) == (n[5], n[6])


def test_overlapping_notes_are_editable(tmp_path):
    """A2: an overlap group is no longer refused."""
    source = _overlap_file(tmp_path / 'ov.mid')
    first, second = _notes(source)
    out = tmp_path / 'out.mid'
    edit.save_patch(source, {'updates': [{'id': first[4], 'velocity': 99}]}, out)
    after = {n[4]: n for n in _notes(out)}
    assert len(after) == 2, 'editing one note must not drop the other'
    assert after[first[4]][3] == 99
    assert after[second[4]][3] == second[3]


def test_id_survives_velocity_and_duration_edits(tmp_path):
    """A5: fields that are not part of identity keep the id."""
    source = _overlap_file(tmp_path / 'ov.mid')
    first = _notes(source)[0]
    out = tmp_path / 'out.mid'
    edit.save_patch(source, {'updates': [{'id': first[4], 'velocity': 55}]}, out)
    after = {n[4]: n for n in _notes(out)}
    assert first[4] in after, 'a velocity edit must not change the id'
    assert after[first[4]][3] == 55

    # duration is a separate edit; the id must survive that too
    out2 = tmp_path / 'out2.mid'
    edit.save_patch(source, {'updates': [{'id': first[4], 'duration_ticks': 960}]}, out2)
    after2 = {n[4]: n for n in _notes(out2)}
    assert first[4] in after2, 'a duration edit must not change the id'
    assert after2[first[4]][6] == 960


def test_moving_or_repitching_gives_a_new_id(tmp_path):
    """A6: the note at the old position no longer exists, so identity moves."""
    source = _overlap_file(tmp_path / 'ov.mid')
    first = _notes(source)[0]
    out = tmp_path / 'out.mid'
    edit.save_patch(source, {'updates': [{'id': first[4], 'pitch': 72}]}, out)
    ids = {n[4] for n in _notes(out)}
    assert first[4] not in ids
    assert len(ids) == 2


def test_zero_length_note_is_kept(tmp_path):
    """A3: a zero-length note is legal and survives a round trip."""
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.Message('note_on', channel=0, note=64, velocity=90, time=0))
    tr.append(mido.Message('note_off', channel=0, note=64, velocity=0, time=0))
    source = tmp_path / 'z.mid'
    mid.save(str(source))
    notes = _notes(source)
    assert len(notes) == 1
    assert notes[0][6] == 0, 'duration in ticks must stay exactly 0'
    # the displayed duration has a floor so the note is still visible
    assert notes[0][1] > 0


def test_identical_notes_get_distinct_ids(tmp_path):
    """Two notes with the same (track, start, pitch, channel) stay distinct."""
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    for _ in range(2):
        tr.append(mido.Message('note_on', channel=1, note=67, velocity=80, time=0))
    tr.append(mido.Message('note_off', channel=1, note=67, velocity=0, time=240))
    tr.append(mido.Message('note_off', channel=1, note=67, velocity=0, time=0))
    source = tmp_path / 'dup.mid'
    mid.save(str(source))
    ids = [n[4] for n in _notes(source)]
    assert len(ids) == 2 and len(set(ids)) == 2
    # occurrence is what separates them
    assert sorted(i.rsplit(':', 1)[-1] for i in ids) == ['0', '1']


def test_ids_are_reproducible_across_parses(tmp_path):
    """Re-reading the same bytes must yield the same ids (no UUID-style drift)."""
    source = _overlap_file(tmp_path / 'ov.mid')
    first_pass = [n[4] for n in _notes(source)]
    second_pass = [n[4] for n in _notes(source)]
    assert first_pass == second_pass


def test_unknown_id_is_still_rejected(tmp_path):
    """Guard: removing the overlap refusal must not remove id validation."""
    source = _overlap_file(tmp_path / 'ov.mid')
    try:
        edit.save_patch(source, {'updates': [{'id': '0:999:60:3:0', 'velocity': 1}]},
                        tmp_path / 'out.mid')
    except ValueError as exc:
        assert 'not in this MIDI' in str(exc)
    else:
        raise AssertionError('an unknown id must be refused')
    assert not (tmp_path / 'out.mid').exists()
