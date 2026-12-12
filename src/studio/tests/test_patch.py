"""Tests for the all-or-nothing patch writer (add / delete / update / tracks).

The two properties that matter:
  * the source file is never touched;
  * a patch either fully applies or writes nothing.
"""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.edit import read_notes, save_edited, save_patch  # noqa: E402


def build_midi(path, notes, *, tpb=480, name='Lead', program=None):
    mid = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    if name:
        tr.append(mido.MetaMessage('track_name', name=name, time=0))
    if program is not None:
        tr.append(mido.Message('program_change', program=program, time=0))
    events = []
    for pitch, start, dur, vel in notes:
        events.append((start, 1, pitch, vel))
        events.append((start + dur, 0, pitch, 0))
    events.sort(key=lambda e: (e[0], e[1]))
    prev = 0
    for tick, on, pitch, vel in events:
        tr.append(mido.Message('note_on' if on else 'note_off', note=pitch,
                               velocity=(vel if on else 0), time=tick - prev))
        prev = tick
    mid.save(str(path))
    return path


@pytest.fixture
def sample(tmp_path):
    return build_midi(tmp_path / 'in.mid',
                      [(60, 0, 480, 80), (64, 480, 480, 70), (67, 960, 480, 60)])


def notes_of(path):
    return [n for t in read_notes(path)['tracks'] for n in t['notes']]


def test_add_note_is_written(sample, tmp_path):
    out = tmp_path / 'o.mid'
    res = save_patch(sample, {'adds': [{'track': 0, 'start_tick': 1920,
                                        'duration_ticks': 240, 'pitch': 72,
                                        'velocity': 100}]}, out)
    assert res['added'] == 1 and out.exists()
    after = notes_of(out)
    assert len(after) == 4
    new = [n for n in after if n['pitch'] == 72]
    assert new and new[0]['start_tick'] == 1920 and new[0]['duration_ticks'] == 240
    assert new[0]['velocity'] == 100


def test_delete_note(sample, tmp_path):
    ids = [n['id'] for n in notes_of(sample)]
    out = tmp_path / 'o.mid'
    save_patch(sample, {'deletes': [ids[1]]}, out)
    after = notes_of(out)
    assert len(after) == 2
    assert 64 not in [n['pitch'] for n in after]


def test_update_pitch_and_velocity(sample, tmp_path):
    n = notes_of(sample)[0]
    out = tmp_path / 'o.mid'
    save_patch(sample, {'updates': [{'id': n['id'], 'pitch': 62, 'velocity': 111}]}, out)
    after = notes_of(out)
    hit = [x for x in after if x['start_tick'] == 0][0]
    assert hit['pitch'] == 62 and hit['velocity'] == 111


def test_mixed_patch_keeps_note_count_consistent(sample, tmp_path):
    ids = [n['id'] for n in notes_of(sample)]
    out = tmp_path / 'o.mid'
    save_patch(sample, {
        'updates': [{'id': ids[0], 'start_tick': 120}],
        'deletes': [ids[1]],
        'adds': [{'track': 0, 'start_tick': 1920, 'duration_ticks': 240,
                  'pitch': 72, 'velocity': 100}],
    }, out)
    after = notes_of(out)
    assert len(after) == 3
    assert sorted(n['start_tick'] for n in after) == [120, 960, 1920]


def test_unknown_id_refuses_and_writes_nothing(sample, tmp_path):
    out = tmp_path / 'o.mid'
    with pytest.raises(ValueError):
        save_patch(sample, {'updates': [{'id': '99:99', 'pitch': 60}]}, out)
    assert not out.exists()


def test_unknown_delete_id_refuses(sample, tmp_path):
    out = tmp_path / 'o.mid'
    with pytest.raises(ValueError):
        save_patch(sample, {'deletes': ['0:9999']}, out)
    assert not out.exists()


def test_bad_add_is_rejected_before_writing(sample, tmp_path):
    out = tmp_path / 'o.mid'
    with pytest.raises(ValueError):
        save_patch(sample, {'adds': [{'track': 7, 'start_tick': 0,
                                      'duration_ticks': 10, 'pitch': 60,
                                      'velocity': 100}]}, out)
    assert not out.exists()


def test_source_is_untouched(sample, tmp_path):
    before = sample.read_bytes()
    n = notes_of(sample)[0]
    save_patch(sample, {'updates': [{'id': n['id'], 'pitch': 99}]}, tmp_path / 'o.mid')
    assert sample.read_bytes() == before


def test_track_rename_and_program(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)], name='Lead')
    out = tmp_path / 'o.mid'
    save_patch(src, {'track_edits': [{'index': 0, 'name': 'Strings', 'program': 48}]}, out)
    mid = mido.MidiFile(str(out))
    assert mid.tracks[0].name == 'Strings'
    progs = [m.program for m in mid.tracks[0] if m.type == 'program_change']
    assert progs == [48]


def test_track_volume_and_pan_cc(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    save_patch(src, {'track_edits': [{'index': 0, 'volume': 90, 'pan': 20}]}, out)
    mid = mido.MidiFile(str(out))
    ccs = {(m.control, m.value) for m in mid.tracks[0] if m.type == 'control_change'}
    assert (7, 90) in ccs and (10, 20) in ccs


def test_paste_like_batch_of_new_notes(tmp_path):
    """P0 scenario: paste 5 notes onto an empty-ish track, all must land."""
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    adds = [{'track': 0, 'start_tick': 480 * i, 'duration_ticks': 240,
             'pitch': 60 + i, 'velocity': 90} for i in range(1, 6)]
    out = tmp_path / 'o.mid'
    res = save_patch(src, {'adds': adds}, out)
    assert res['added'] == 5
    after = notes_of(out)
    assert len(after) == 6
    assert sorted(n['pitch'] for n in after) == [60, 61, 62, 63, 64, 65]


def test_save_edited_still_works(sample, tmp_path):
    n = notes_of(sample)[0]
    out = tmp_path / 'o.mid'
    res = save_edited(sample, [{'id': n['id'], 'velocity': 44}], out)
    assert res['applied'] == 1
    hit = [x for x in notes_of(out) if x['start_tick'] == 0][0]
    assert hit['velocity'] == 44


def test_cc_lane_is_replaced(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    res = save_patch(src, {'cc_edits': [{'index': 0, 'controller': 1,
                                         'points': [[0, 10], [480, 100]]}]}, out)
    assert res['cc_tracks'] == 1
    mid = mido.MidiFile(str(out))
    tick, got = 0, []
    for m in mid.tracks[0]:
        tick += m.time
        if m.type == 'control_change' and m.control == 1:
            got.append((tick, m.value))
    assert got == [(0, 10), (480, 100)]


def test_pitch_bend_lane(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    save_patch(src, {'cc_edits': [{'index': 0, 'controller': 'PB',
                                   'points': [[0, 9000]]}]}, out)
    mid = mido.MidiFile(str(out))
    bends = [m.pitch for m in mid.tracks[0] if m.type == 'pitchwheel']
    assert bends == [808]


def test_meta_edits_replace_tempo_and_signature(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    res = save_patch(src, {'meta_edits': {
        'tempo': [{'tick': 0, 'bpm': 90}, {'tick': 960, 'bpm': 60}],
        'time_signatures': [{'tick': 0, 'numerator': 3, 'denominator': 4}],
        'markers': [{'tick': 0, 'text': 'intro'}],
    }}, out)
    assert res['meta_events'] == 4
    doc = read_notes(out)
    assert doc['tpb'] == 480
    mid = mido.MidiFile(str(out))
    tempos = [round(6e7 / m.tempo) for m in mid.tracks[0] if m.type == 'set_tempo']
    assert tempos == [90, 60]
    sigs = [(m.numerator, m.denominator) for m in mid.tracks[0]
            if m.type == 'time_signature']
    assert sigs == [(3, 4)]
    marks = [m.text for m in mid.tracks[0] if m.type == 'marker']
    assert marks == ['intro']


def test_meta_key_signature(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    save_patch(src, {'meta_edits': {'key_signatures': [{'tick': 0, 'fifths': 2}]}}, out)
    mid = mido.MidiFile(str(out))
    keys = [m.key for m in mid.tracks[0] if m.type == 'key_signature']
    assert keys == ['D']



def test_meta_edits_reject_malformed_values(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    bad = [
        {'tempo': [123]},
        {'tempo': [{'tick': 0}]},
        {'tempo': [{'tick': 0, 'bpm': 0}]},
        {'time_signatures': [{'numerator': 3, 'denominator': 0}]},
        {'markers': [None]},
        {'key_signatures': [{'fifths': 9}]},
    ]
    for meta in bad:
        with pytest.raises(ValueError):
            save_patch(src, {'meta_edits': meta}, out)
    assert not out.exists()

def test_cc_edit_out_of_range_track_is_rejected(tmp_path):
    src = build_midi(tmp_path / 'in.mid', [(60, 0, 480, 80)])
    out = tmp_path / 'o.mid'
    with pytest.raises(ValueError):
        save_patch(src, {'cc_edits': [{'index': 9, 'controller': 1, 'points': []}]}, out)
    assert not out.exists()

