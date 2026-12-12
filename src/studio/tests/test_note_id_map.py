# -*- coding: utf-8 -*-
# Old id -> new id mapping returned by prepare_patch (CONTRACT 20261207 §4).
# Self-contained: only tracked code + synthetic MIDI.
import mido

from studio import edit, midi


def _write(path, messages):
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    for msg in messages:
        tr.append(msg)
    mid.save(str(path))
    return path


def _ids(path):
    return [n[4] for t in midi.build(str(path))['tracks'] for n in t['notes']]


def _one_note(path):
    return _write(path, [
        mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
    ])


def _two_notes(path):
    return _write(path, [
        mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
        mido.Message('note_on', channel=0, note=64, velocity=70, time=0),
        mido.Message('note_off', channel=0, note=64, velocity=0, time=240),
    ])


def test_velocity_edit_keeps_the_same_id(tmp_path):
    source = _one_note(tmp_path / 'a.mid')
    old = _ids(source)[0]
    _raw, _counts, changes = edit.prepare_patch(
        source.read_bytes(), {'updates': [{'id': old, 'velocity': 99}]})
    assert changes['id_map'] == {old: old}
    assert changes['added_ids'] == []
    assert changes['deleted_ids'] == []


def test_move_and_repitch_map_old_to_new(tmp_path):
    source = _one_note(tmp_path / 'a.mid')
    old = _ids(source)[0]
    raw, _counts, changes = edit.prepare_patch(
        source.read_bytes(),
        {'updates': [{'id': old, 'start_tick': 480, 'pitch': 72}]})
    out = tmp_path / 'b.mid'
    out.write_bytes(raw)
    new_ids = _ids(out)
    assert old not in new_ids
    assert changes['id_map'][old] in new_ids
    assert changes['id_map'][old] != old


def test_delete_and_add_are_reported(tmp_path):
    source = _two_notes(tmp_path / 'a.mid')
    notes = _ids(source)
    raw, _counts, changes = edit.prepare_patch(source.read_bytes(), {
        'deletes': [notes[0]],
        'adds': [{'track': 0, 'start_tick': 960, 'duration_ticks': 240,
                  'pitch': 67, 'velocity': 90}],
    })
    out = tmp_path / 'b.mid'
    out.write_bytes(raw)
    new_ids = _ids(out)
    assert changes['deleted_ids'] == [notes[0]]
    assert notes[0] not in new_ids
    assert len(changes['added_ids']) == 1
    assert changes['added_ids'][0] in new_ids
    assert notes[1] in changes['id_map']


def test_occurrence_shift_after_deleting_a_twin_is_mapped(tmp_path):
    source = _write(tmp_path / 'a.mid', [
        mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=70, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
    ])
    notes = _ids(source)
    twin_zero = next(n for n in notes if n.endswith(':0'))
    survivor = next(n for n in notes if n.endswith(':1'))
    raw, _counts, changes = edit.prepare_patch(source.read_bytes(),
                                               {'deletes': [twin_zero]})
    out = tmp_path / 'b.mid'
    out.write_bytes(raw)
    new_ids = _ids(out)
    assert new_ids == [twin_zero]
    assert changes['id_map'][survivor] == twin_zero
    assert changes['id_map'][survivor] != survivor
    assert changes['deleted_ids'] == [twin_zero]


def test_channel_edit_maps_every_note(tmp_path):
    source = _two_notes(tmp_path / 'a.mid')
    old = _ids(source)
    raw, counts, changes = edit.prepare_patch(
        source.read_bytes(), {'track_edits': [{'index': 0, 'channel': 2}]})
    out = tmp_path / 'b.mid'
    out.write_bytes(raw)
    new_ids = _ids(out)
    assert counts['track_edits'] == 1
    assert sorted(changes['id_map']) == sorted(old)
    assert set(changes['id_map'].values()) == set(new_ids)
    assert all(':2:' in nid for nid in new_ids)


def test_mapping_covers_every_note_exactly_once(tmp_path):
    source = _write(tmp_path / 'a.mid', [
        mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=240),
        mido.Message('note_on', channel=0, note=64, velocity=70, time=0),
        mido.Message('note_off', channel=0, note=64, velocity=0, time=240),
        mido.Message('note_on', channel=0, note=67, velocity=60, time=0),
        mido.Message('note_off', channel=0, note=67, velocity=0, time=240),
    ])
    old = _ids(source)
    raw, _counts, changes = edit.prepare_patch(source.read_bytes(), {
        'updates': [{'id': old[0], 'velocity': 100}],
        'deletes': [old[1]],
        'adds': [{'track': 0, 'start_tick': 960, 'duration_ticks': 240,
                  'pitch': 69, 'velocity': 90}],
    })
    out = tmp_path / 'b.mid'
    out.write_bytes(raw)
    new_ids = _ids(out)
    assert set(changes['id_map']) | set(changes['deleted_ids']) == set(old)
    assert set(changes['id_map'].values()) | set(changes['added_ids']) == set(new_ids)
    assert not (set(changes['added_ids']) & set(changes['id_map'].values()))
    assert len(new_ids) == 3


def test_save_patch_exposes_the_same_mapping(tmp_path):
    source = _one_note(tmp_path / 'a.mid')
    old = _ids(source)[0]
    out = tmp_path / 'out.mid'
    res = edit.save_patch(source, {'updates': [{'id': old, 'pitch': 72}]}, out)
    assert res['id_map'] == {old: _ids(out)[0]}
    assert res['added_ids'] == []
    assert res['deleted_ids'] == []
