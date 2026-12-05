"""Tests for the rhythm ops added on top of the transform layer."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio.transform import (delete_time, insert_time,  # noqa: E402
                              swing)


def n(pitch, start, dur=120, vel=90, tr=0, nid='x'):
    return {'id': nid, 'pitch': pitch, 'start_tick': start,
            'duration_ticks': dur, 'velocity': vel, 'track': tr, 'channel': 0}


def test_swing_delays_offbeat_only():
    notes = [n(60, 0), n(62, 120), n(64, 240), n(65, 360)]
    out = swing(notes, 120, strength=1.0)
    starts = [x['start_tick'] for x in out]
    assert starts[0] == 0 and starts[2] == 240        # on-beats untouched
    assert starts[1] == 120 + 40 and starts[3] == 360 + 40   # +1/3 grid
    assert [x['pitch'] for x in out] == [60, 62, 64, 65]


def test_swing_zero_is_a_noop():
    notes = [n(60, 0), n(62, 120)]
    assert [x['start_tick'] for x in swing(notes, 120, 0.0)] == [0, 120]


def test_insert_time_shifts_only_later_notes():
    notes = [n(60, 0), n(62, 240), n(64, 480)]
    out = insert_time(notes, at_tick=240, length=96)
    assert [x['start_tick'] for x in out] == [0, 336, 576]


def test_delete_time_removes_inside_and_pulls_left():
    notes = [n(60, 0), n(62, 240), n(64, 480), n(65, 720)]
    out = delete_time(notes, 240, 480)
    # 240 was inside the cut -> gone; 480 lands exactly on the end -> slides to 240
    assert [x['pitch'] for x in out] == [60, 64, 65]
    assert [x['start_tick'] for x in out] == [0, 240, 480]


def test_delete_time_trims_straddling_notes():
    # a note from 120 to 600 straddles [240, 480): keep the head, trim the tail
    notes = [n(60, 120, dur=480)]
    out = delete_time(notes, 240, 480)
    assert len(out) == 1
    assert out[0]['start_tick'] == 120 and out[0]['duration_ticks'] == 120
    # a note that starts inside and ends after slides to the cut point
    notes2 = [n(62, 300, dur=300)]           # 300..600, cut 240..480
    out2 = delete_time(notes2, 240, 480)
    assert out2[0]['start_tick'] == 240 and out2[0]['duration_ticks'] == 120


def test_delete_time_never_produces_zero_length():
    notes = [n(60, 239, dur=2)]
    out = delete_time(notes, 240, 480)
    assert all(x['duration_ticks'] >= 1 for x in out)
