"""Tests for the shared operation layer (filters, diffs, dispatch)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import ops  # noqa: E402


def doc():
    return {
        'tpb': 480,
        'tracks': [
            {'id': 't0', 'index': 0, 'name': 'Strings', 'channel': 0, 'program': 48,
             'category': 'Strings', 'is_drum': False,
             'notes': [[0.0, 0.5, 60, 80, '0:1', 0, 480],
                       [1.0, 0.5, 64, 70, '0:3', 480, 480]]},
            {'id': 't1', 'index': 1, 'name': 'Kit', 'channel': 9, 'program': 0,
             'category': 'Piano', 'is_drum': True,
             'notes': [[0.5, 0.1, 38, 120, '1:1', 240, 60]]},
        ],
        'note_count': 3,
    }


def test_notes_from_doc_flattens_absolute_ticks():
    notes = ops.notes_from_doc(doc())
    assert len(notes) == 3
    assert notes[0]['start_tick'] == 0 and notes[0]['track'] == 0
    assert notes[2]['track'] == 1 and notes[2]['velocity'] == 120
    assert all(set(n) == set(ops.NOTE_KEYS) for n in notes)


def test_select_by_category():
    got = ops.select(doc(), categories=['Strings'])
    assert [n['id'] for n in got] == ['0:1', '0:3']


def test_select_by_track_and_pitch():
    got = ops.select(doc(), tracks=[1])
    assert len(got) == 1 and got[0]['id'] == '1:1'
    got = ops.select(doc(), pitch_lo=62)
    assert {n['id'] for n in got} == {'0:3'}


def test_select_by_drum_flag():
    assert [n['id'] for n in ops.select(doc(), is_drum=True)] == ['1:1']
    assert len(ops.select(doc(), is_drum=False)) == 2


def test_select_by_program_and_velocity():
    assert len(ops.select(doc(), programs=[48])) == 2
    assert [n['id'] for n in ops.select(doc(), vel_lo=100)] == ['1:1']


def test_diff_updates_adds_deletes():
    before = ops.notes_from_doc(doc())
    after = [dict(n) for n in before]
    after[0]['velocity'] = 100                     # update
    del after[1]                                   # delete
    after.append({'id': None, 'pitch': 72, 'start_tick': 960,
                  'duration_ticks': 240, 'velocity': 90, 'track': 0, 'channel': 0})
    patch = ops.diff(before, after)
    assert patch['updates'] == [{'id': '0:1', 'velocity': 100}]
    assert patch['deletes'] == ['0:3']
    assert len(patch['adds']) == 1 and patch['adds'][0]['pitch'] == 72


def test_diff_no_change_is_empty():
    before = ops.notes_from_doc(doc())
    patch = ops.diff(before, [dict(n) for n in before])
    assert patch == {'updates': [], 'adds': [], 'deletes': []}


def test_apply_dispatches_and_rejects_unknown():
    notes = ops.notes_from_doc(doc())
    up = ops.apply(notes, 'transpose', semitones=12)
    assert [n['pitch'] for n in up] == [72, 76, 50]
    try:
        ops.apply(notes, 'nope')
    except ValueError:
        pass
    else:
        raise AssertionError('unknown op must raise')


def test_op_menu_merges_transform_and_theory():
    from studio import theory, transform
    names = {row['name'] for row in ops.op_menu()}
    assert names == set(transform.OPS) | set(theory.OPS)
    assert 'snap_to_scale' in names
