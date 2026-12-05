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


def test_same_tick_program_change_precedes_added_note(sample, tmp_path):
    from studio.edit import save_patch
    source = tmp_path / 'program.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    mid.add_track('Silent')
    mid.save(source)
    out = tmp_path / 'program-edited.mid'
    save_patch(source, {
        'adds': [{'track': 0, 'start_tick': 0, 'duration_ticks': 120,
                  'pitch': 60, 'velocity': 90}],
        'track_edits': [{'index': 0, 'program': 40}],
    }, out)
    events = list(mido.MidiFile(out).tracks[0])
    program_index = next(i for i, e in enumerate(events) if e.type == 'program_change')
    note_index = next(i for i, e in enumerate(events)
                      if e.type == 'note_on' and e.velocity > 0)
    assert program_index < note_index


def test_new_program_respects_bank_select_order(tmp_path):
    from studio.edit import save_patch
    source = tmp_path / 'bank.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mid.add_track('Banked')
    tr.extend([
        mido.Message('control_change', channel=0, control=0, value=1, time=0),
        mido.Message('control_change', channel=0, control=32, value=2, time=0),
    ])
    mid.save(source)
    out = tmp_path / 'bank-edited.mid'
    save_patch(source, {
        'adds': [{'track': 0, 'start_tick': 0, 'duration_ticks': 120,
                  'pitch': 60, 'velocity': 90}],
        'track_edits': [{'index': 0, 'program': 40}],
    }, out)
    events = list(mido.MidiFile(out).tracks[0])
    types = [e.type for e in events]
    assert types.index('control_change') < types.index('program_change') < types.index('note_on')


def test_zero_length_source_note_order_survives_edit(tmp_path):
    from studio.edit import save_patch
    source = tmp_path / 'zero.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mid.add_track('Zero')
    tr.extend([
        mido.Message('note_on', note=60, velocity=80, time=0),
        mido.Message('note_off', note=60, velocity=0, time=0),
        mido.Message('note_on', note=64, velocity=80, time=120),
        mido.Message('note_off', note=64, velocity=0, time=120),
    ])
    mid.save(source)
    doc = read_notes(source)
    target = next(n for t in doc['tracks'] for n in t['notes'] if n['pitch'] == 64)
    out = tmp_path / 'zero-edited.mid'
    save_patch(source, {'updates': [{'id': target['id'], 'velocity': 100}]}, out)
    messages = [m for m in mido.MidiFile(out).tracks[0] if m.type in ('note_on', 'note_off')]
    assert [(m.type, m.note) for m in messages[:2]] == [('note_on', 60), ('note_off', 60)]
    after = [n for t in read_notes(out)['tracks'] for n in t['notes']]
    assert len(after) == 2
    zero = next(n for n in after if n['pitch'] == 60)
    edited = next(n for n in after if n['pitch'] == 64)
    assert zero['duration_ticks'] == 0
    assert edited['duration_ticks'] == 120 and edited['velocity'] == 100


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


def test_moving_note_extends_track_past_old_end_of_track(tmp_path):
    from studio.edit import save_patch

    source = build_midi(tmp_path / 'short.mid', [(60, 0, 100, 80)])
    first = read_notes(source)['tracks'][0]['notes'][0]
    target = tmp_path / 'extended.mid'
    save_patch(source, {'updates': [{'id': first['id'], 'start_tick': 500}]}, target)
    result = mido.MidiFile(target)
    tick = 0
    for msg in result.tracks[0]:
        tick += msg.time
    assert result.tracks[0][-1].type == 'end_of_track'
    assert tick >= 600
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['start_tick'], n['duration_ticks']) for n in notes] == [(500, 100)]


def test_moving_note_boundary_with_redundant_note_off(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'redundant-boundary.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Boundary')
    track.extend([
        mido.Message('note_on', note=60, velocity=80, time=0),
        mido.Message('note_off', note=60, velocity=0, time=100),
        mido.Message('note_on', note=60, velocity=72, time=50),
        mido.Message('note_off', note=60, velocity=0, time=100),
        mido.Message('note_off', note=60, velocity=0, time=0),
    ])
    mid.save(source)
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'start_tick': 250}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'redundant-boundary-edited.mid'
    save_patch(source, patch, target)
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['start_tick'], n['duration_ticks'], n['velocity']) for n in notes] == [
        (150, 100, 72), (250, 100, 80)]


@pytest.mark.parametrize('update_order', [('C4', 'E4'), ('E4', 'C4')])
def test_batch_pitch_only_updates_reject_order_independent_collision(tmp_path, update_order):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'batch-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Batch retune')
    track.extend([
        mido.Message('note_on', channel=0, note=64, velocity=75, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=64, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    notes = {n['pitch']: n for n in read_notes(source)['tracks'][0]['notes']}
    by_name = {'C4': notes[60], 'E4': notes[64]}
    patch = {'updates': [{'id': by_name[name]['id'], 'pitch': 62}
                         for name in update_order]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / f'batch-{"-".join(update_order)}.mid')


@pytest.mark.parametrize('update_order', [('C4', 'D4'), ('D4', 'C4')])
def test_batch_pitch_collision_includes_updated_duration(tmp_path, update_order):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'batch-duration-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Batch duration retune')
    track.extend([
        mido.Message('note_on', channel=0, note=62, velocity=75, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=60),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=60),
    ])
    mid.save(source)
    notes = {n['pitch']: n for n in read_notes(source)['tracks'][0]['notes']}
    by_name = {'C4': notes[60], 'D4': notes[62]}
    updates = {
        'C4': {'id': by_name['C4']['id'], 'pitch': 62},
        'D4': {'id': by_name['D4']['id'], 'duration_ticks': 120},
    }
    patch = {'updates': [updates[name] for name in update_order]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / f'duration-{"-".join(update_order)}.mid')


def test_pitch_retune_ignores_event_deleted_in_same_patch(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'delete-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Delete retune')
    track.extend([
        mido.Message('note_on', channel=0, note=62, velocity=70, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    notes = {n['pitch']: n for n in read_notes(source)['tracks'][0]['notes']}
    patch = {'deletes': [notes[62]['id']],
             'updates': [{'id': notes[60]['id'], 'pitch': 62}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'delete-retune-edited.mid'
    save_patch(source, patch, target)
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['pitch'], n['start_tick'], n['duration_ticks']) for n in notes] == [
        (62, 120, 120)]


def test_pitch_change_rejects_same_tick_new_note_add(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'add-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Add retune')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}],
             'adds': [{'track': 0, 'channel': 0, 'pitch': 62,
                       'start_tick': 0, 'duration_ticks': 120, 'velocity': 70}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'add-retune-edited.mid')


def test_pitch_collision_projection_applies_track_channel_to_explicit_add(tmp_path):
    from studio.edit import save_patch

    source = tmp_path / 'explicit-add-channel-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Explicit add channel')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}],
             'adds': [{'track': 0, 'channel': 1, 'pitch': 62,
                       'start_tick': 0, 'duration_ticks': 120, 'velocity': 70}],
             'track_edits': [{'index': 0, 'channel': 0}]}
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'explicit-add-channel-retune.mid')


def test_pitch_collision_projection_uses_default_add_channel_after_deletes(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'deleted-default-channel-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Deleted default channel')
    track.extend([
        mido.Message('note_on', channel=1, note=65, velocity=70, time=0),
        mido.Message('note_off', channel=1, note=65, velocity=0, time=10),
        mido.Message('note_on', channel=1, note=67, velocity=70, time=0),
        mido.Message('note_off', channel=1, note=67, velocity=0, time=10),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=100),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    notes = read_notes(source)['tracks'][0]['notes']
    c4 = next(n for n in notes if n['pitch'] == 60)
    deleted = [n['id'] for n in notes if n['pitch'] in (65, 67)]
    patch = {'deletes': deleted,
             'updates': [{'id': c4['id'], 'pitch': 62}],
             'adds': [{'track': 0, 'pitch': 62, 'start_tick': 0,
                       'duration_ticks': 120, 'velocity': 70}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'deleted-default-channel-retune.mid')


def test_adds_project_default_channel_in_sequence_for_collision_check(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'sequential-default-channel.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Sequential default channel')
    track.extend([
        mido.Message('note_on', channel=0, note=67, velocity=70, time=0),
        mido.Message('note_off', channel=0, note=67, velocity=0, time=60),
        mido.Message('note_on', channel=1, note=60, velocity=80, time=60),
        mido.Message('control_change', channel=1, control=64, value=127, time=0),
        mido.Message('note_off', channel=1, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = next(n for n in read_notes(source)['tracks'][0]['notes'] if n['pitch'] == 60)
    patch = {
        'updates': [{'id': c4['id'], 'pitch': 62}],
        'adds': [
            {'track': 0, 'channel': 1, 'pitch': 65, 'start_tick': 0,
             'duration_ticks': 60, 'velocity': 70},
            {'track': 0, 'pitch': 62, 'start_tick': 0,
             'duration_ticks': 120, 'velocity': 70},
        ],
    }
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'sequential-default-channel-edited.mid')


def test_pitch_change_rejects_collision_created_by_track_channel_edit(tmp_path):
    from studio.edit import save_patch

    source = tmp_path / 'channel-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Channel retune')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('note_off', channel=1, note=62, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}],
             'track_edits': [{'index': 0, 'channel': 0}]}
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'channel-retune-edited.mid')


def test_pitch_change_rejects_collision_at_moved_note_end_boundary(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'end-retune.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('End retune')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=0),
        mido.Message('note_on', channel=0, note=62, velocity=70, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = next(n for n in read_notes(source)['tracks'][0]['notes'] if n['pitch'] == 60)
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'end-retune-edited.mid')


def test_pitch_only_edit_rejects_moves_conflicting_same_tick_off_before_on(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'retune-off.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Retune')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'pitch': 62}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'retune-off-edited.mid')


def test_pitch_only_edit_rejects_keeps_existing_target_note_end_after_sustain(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'retune-active-target.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Retune')
    track.extend([
        mido.Message('note_on', channel=0, note=62, velocity=70, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('control_change', channel=0, control=64, value=127, time=0),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = next(n for n in read_notes(source)['tracks'][0]['notes'] if n['pitch'] == 60)
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'retune-active-target-edited.mid')


def test_pitch_only_edit_rejects_preserves_same_tick_zero_pair_before_retuned_note(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'retune-zero-pair.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Retune')
    track.extend([
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('note_on', channel=0, note=62, velocity=30, time=0),
        mido.Message('note_off', channel=0, note=62, velocity=0, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    c4 = next(n for n in read_notes(source)['tracks'][0]['notes'] if n['pitch'] == 60)
    patch = {'updates': [{'id': c4['id'], 'pitch': 62}]}
    with pytest.raises(ValueError, match='same-tick events'):
        stage(source.read_bytes(), patch)
    with pytest.raises(ValueError, match='same-tick events'):
        save_patch(source, patch, tmp_path / 'retune-zero-pair-edited.mid')


def test_pitch_only_edit_preserves_same_tick_program_change_order(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'program-order.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Program')
    track.extend([
        mido.Message('program_change', channel=0, program=1, time=0),
        mido.Message('note_on', channel=0, note=60, velocity=80, time=120),
        mido.Message('program_change', channel=0, program=73, time=0),
        mido.Message('note_off', channel=0, note=60, velocity=0, time=120),
    ])
    mid.save(source)
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'pitch': 62}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'program-order-edited.mid'
    save_patch(source, patch, target)
    result = mido.MidiFile(target)
    tick, at_start = 0, []
    for msg in result.tracks[0]:
        tick += msg.time
        if tick == 120:
            at_start.append((msg.type, getattr(msg, 'note', None),
                             getattr(msg, 'program', None)))
    assert at_start[:2] == [('note_on', 62, None), ('program_change', None, 73)]


def test_moving_note_keeps_sustain_before_existing_note_off(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'sustain-boundary.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Sustain')
    track.extend([
        mido.Message('note_on', note=60, velocity=80, time=0),
        mido.Message('note_off', note=60, velocity=0, time=100),
        mido.Message('note_on', note=60, velocity=72, time=50),
        mido.Message('control_change', channel=0, control=64, value=127, time=100),
        mido.Message('note_off', note=60, velocity=0, time=0),
    ])
    mid.save(source)
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'start_tick': 250}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'sustain-boundary-edited.mid'
    save_patch(source, patch, target)
    result = mido.MidiFile(target)
    events, tick = [], 0
    for msg in result.tracks[0]:
        tick += msg.time
        if tick == 250:
            events.append(msg.type if msg.type != 'control_change' else
                          f'cc{msg.control}={msg.value}')
    assert events[:3] == ['cc64=127', 'note_off', 'note_on']
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['start_tick'], n['duration_ticks'], n['velocity']) for n in notes] == [
        (150, 100, 72), (250, 100, 80)]


def test_moving_note_keeps_zero_length_pair_at_target_tick(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = tmp_path / 'zero-boundary.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Boundary')
    track.extend([
        mido.Message('note_on', note=60, velocity=80, time=0),
        mido.Message('note_off', note=60, velocity=0, time=100),
        mido.Message('note_on', note=60, velocity=72, time=50),
        mido.Message('note_off', note=60, velocity=0, time=100),
        mido.Message('note_on', note=60, velocity=30, time=0),
        mido.Message('note_off', note=60, velocity=0, time=0),
    ])
    mid.save(source)
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'start_tick': 250}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'zero-boundary-edited.mid'
    save_patch(source, patch, target)
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['start_tick'], n['duration_ticks'], n['velocity']) for n in notes] == [
        (150, 100, 72), (250, 0, 30), (250, 100, 80)]


def test_moving_note_to_same_pitch_end_boundary(tmp_path):
    from studio.collaboration import stage
    from studio.edit import save_patch

    source = build_midi(tmp_path / 'boundary.mid', [(60, 0, 100, 80), (60, 150, 100, 72)])
    first = read_notes(source)['tracks'][0]['notes'][0]
    patch = {'updates': [{'id': first['id'], 'start_tick': 250}]}
    stage(source.read_bytes(), patch)
    target = tmp_path / 'boundary-edited.mid'
    save_patch(source, patch, target)
    notes = read_notes(target)['tracks'][0]['notes']
    assert [(n['start_tick'], n['duration_ticks'], n['velocity']) for n in notes] == [
        (150, 100, 72), (250, 100, 80)]
