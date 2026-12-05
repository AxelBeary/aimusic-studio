"""Tests for the pure note transforms in studio.transform.

Every transform must return new lists and dicts, never mutate its input, and
keep pitch/start/duration/velocity inside their documented ranges.  Empty
input is always safe.
"""
import sys
from copy import deepcopy
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from studio.transform import (  # noqa: E402
    OPS,
    apply_op,
    clamp_notes,
    duplicate,
    filter_notes,
    humanize,
    move,
    note_stats,
    quantize,
    quantize_velocity,
    reverse,
    scale_times,
    scale_velocity,
    set_length,
    set_velocity,
    sort_notes,
    transpose,
    velocity_ramp,
)


def mk(
    note_id="x",
    pitch=60,
    start=0,
    duration=100,
    velocity=80,
    track=0,
    channel=0,
):
    return {
        "id": note_id,
        "pitch": pitch,
        "start_tick": start,
        "duration_ticks": duration,
        "velocity": velocity,
        "track": track,
        "channel": channel,
    }


def sample():
    return [
        mk("a", 60, 0, 100, 80, 0, 0),
        mk("b", 64, 120, 60, 64, 0, 0),
        mk("c", 67, 250, 130, 96, 1, 1),
        mk("d", 72, 500, 200, 40, 1, 1),
    ]


CALLS = [
    ("transpose", {"semitones": 7}),
    ("move", {"tick_delta": 33, "pitch_delta": -4}),
    ("quantize", {"grid_ticks": 120, "strength": 0.5}),
    ("quantize_velocity", {"step": 8}),
    ("humanize", {"timing_ticks": 20, "velocity_range": 5, "seed": 1}),
    ("scale_velocity", {"factor": 0.8, "offset": 3}),
    ("set_velocity", {"value": 100}),
    ("velocity_ramp", {"start": 20, "end": 100}),
    ("set_length", {"ticks": 240, "mode": "fixed"}),
    ("scale_times", {"factor": 1.5}),
    ("reverse", {}),
    ("duplicate", {"tick_offset": 50, "pitch_offset": 2}),
    ("clamp_notes", {"lo": 58, "hi": 70}),
    ("filter_notes", {"tracks": [0]}),
    ("sort_notes", {"key": "pitch"}),
    ("swing", {"grid_ticks": 120, "strength": 0.6}),
    ("insert_time", {"at_tick": 240, "length": 96}),
    ("delete_time", {"start_tick": 120, "end_tick": 360}),
]


def assert_bounds(out):
    for note in out:
        assert 0 <= note["pitch"] <= 127, note
        assert note["start_tick"] >= 0, note
        assert note["duration_ticks"] >= 1, note
        assert 1 <= note["velocity"] <= 127, note


def test_empty_inputs_return_empty():
    calls = [
        lambda: transpose([], 12),
        lambda: move([]),
        lambda: quantize([], 0),
        lambda: quantize_velocity([], 8),
        lambda: humanize([], 10, 10, seed=1),
        lambda: scale_velocity([], 0.5, 10),
        lambda: set_velocity([], 100),
        lambda: velocity_ramp([]),
        lambda: set_length([], mode="bogus"),
        lambda: scale_times([], 2),
        lambda: reverse([]),
        lambda: duplicate([]),
        lambda: clamp_notes([]),
        lambda: filter_notes([]),
        lambda: sort_notes([]),
        lambda: apply_op("transpose", [], semitones=0),
    ]
    for call in calls:
        assert call() == []


def test_note_stats_empty():
    stats = note_stats([])
    assert stats == {
        "count": 0,
        "pitch_min": None,
        "pitch_max": None,
        "velocity_avg": None,
        "duration_avg": None,
        "start_min": None,
        "start_max": None,
        "by_track": {},
    }


def test_all_transforms_leave_input_untouched():
    for name, params in CALLS:
        notes = sample()
        before = deepcopy(notes)
        out = apply_op(name, notes, **params)
        assert notes == before, name
        assert out is not notes, name
        for output in out:
            for original in notes:
                assert output is not original, name
    notes = sample()
    before = deepcopy(notes)
    note_stats(notes)
    assert notes == before


def test_transpose_clamps_instead_of_dropping():
    notes = [mk("hi", 120), mk("mid", 60), mk("lo", 0)]
    out = transpose(notes, 12)
    assert len(out) == 3
    assert [note["pitch"] for note in out] == [127, 72, 12]
    down = transpose(notes, -12)
    assert [note["pitch"] for note in down] == [108, 48, 0]


def test_move_clamps_start_and_pitch():
    notes = [mk("hi", 120, 100), mk("lo", 5, 10)]
    out = move(notes, tick_delta=-500, pitch_delta=20)
    assert [note["start_tick"] for note in out] == [0, 0]
    assert [note["pitch"] for note in out] == [127, 25]


def test_quantize_full_strength():
    notes = [
        mk("a", start=130, duration=130),
        mk("b", start=250, duration=50),
        mk("c", start=0, duration=250),
    ]
    out = quantize(notes, 120, strength=1.0)
    assert [note["start_tick"] for note in out] == [120, 240, 0]
    assert [note["duration_ticks"] for note in out] == [120, 120, 240]
    assert all(note["duration_ticks"] >= 120 for note in out)


def test_quantize_strength_and_flags():
    notes = [mk("a", start=130, duration=130)]
    untouched = quantize(notes, 120, strength=0)
    assert untouched[0]["start_tick"] == 130
    assert untouched[0]["duration_ticks"] == 130

    half = quantize(notes, 120, strength=0.5)
    assert half[0]["start_tick"] == 125
    assert half[0]["duration_ticks"] == 125

    start_only = quantize(notes, 120, strength=1.0, quantize_start=False)
    assert start_only[0]["start_tick"] == 130
    assert start_only[0]["duration_ticks"] == 120

    duration_only = quantize(notes, 120, strength=1.0, quantize_duration=False)
    assert duration_only[0]["start_tick"] == 120
    assert duration_only[0]["duration_ticks"] == 130


def test_quantize_velocity():
    notes = [mk(velocity=value) for value in (1, 13, 20, 127, 64)]
    out = quantize_velocity(notes, step=8)
    assert [note["velocity"] for note in out] == [1, 16, 24, 127, 64]
    same = quantize_velocity(notes, step=1)
    assert [note["velocity"] for note in same] == [1, 13, 20, 127, 64]


def test_humanize_is_reproducible():
    first = humanize(sample(), timing_ticks=50, velocity_range=10, seed=42)
    second = humanize(sample(), timing_ticks=50, velocity_range=10, seed=42)
    other = humanize(sample(), timing_ticks=50, velocity_range=10, seed=7)
    assert first == second
    assert first != other


def test_humanize_clamps_to_ranges():
    notes = [mk(start=0, velocity=1), mk(start=10, velocity=127)]
    out = humanize(notes, timing_ticks=1000, velocity_range=1000, seed=3)
    assert_bounds(out)


def test_scale_velocity():
    notes = [mk(velocity=value) for value in (1, 100, 64)]
    half = scale_velocity(notes, factor=0.5)
    assert [note["velocity"] for note in half] == [1, 50, 32]
    loud = scale_velocity(notes, factor=2.0, offset=10)
    assert [note["velocity"] for note in loud] == [12, 127, 127]
    silent = scale_velocity(notes, factor=0.0)
    assert [note["velocity"] for note in silent] == [1, 1, 1]


def test_set_velocity_clamps():
    out = set_velocity(sample(), 200)
    assert all(note["velocity"] == 127 for note in out)
    low = set_velocity(sample(), 0)
    assert all(note["velocity"] == 1 for note in low)
    mid = set_velocity(sample(), 64)
    assert all(note["velocity"] == 64 for note in mid)


def test_velocity_ramp_by_time_and_index():
    notes = [mk("c", start=300), mk("a", start=0), mk("b", start=100)]
    by_time = velocity_ramp(notes, start=10, end=110, by="time")
    assert [note["velocity"] for note in by_time] == [110, 10, 60]
    by_index = velocity_ramp(notes, start=10, end=110, by="index")
    assert [note["velocity"] for note in by_index] == [10, 60, 110]


def test_velocity_ramp_single_note_uses_start():
    out = velocity_ramp([mk()], start=33, end=100)
    assert out[0]["velocity"] == 33


def test_set_length_fixed():
    out = set_length(sample(), ticks=240)
    assert all(note["duration_ticks"] == 240 for note in out)
    kept = set_length(sample(), ticks=None)
    assert [note["duration_ticks"] for note in kept] == [100, 60, 130, 200]


def test_set_length_legato_per_track():
    notes = [
        mk("a", start=0, duration=100, track=0),
        mk("b", start=200, duration=50, track=0),
        mk("c", start=500, duration=100, track=0),
        mk("d", start=50, duration=300, track=1),
    ]
    out = set_length(notes, mode="legato")
    assert [note["duration_ticks"] for note in out] == [200, 300, 100, 300]
    with_ticks = set_length(notes, ticks=400, mode="legato")
    assert [note["duration_ticks"] for note in with_ticks] == [200, 300, 400, 400]


def test_set_length_staccato_and_min_ticks():
    notes = [mk(duration=100), mk(duration=60), mk(duration=130), mk(duration=3)]
    out = set_length(notes, mode="staccato", min_ticks=40)
    assert [note["duration_ticks"] for note in out] == [50, 40, 65, 40]
    with pytest.raises(ValueError):
        set_length(notes, mode="bogus")


def test_scale_times():
    notes = [mk(start=100, duration=50), mk(start=200, duration=1)]
    doubled = scale_times(notes, 2.0)
    assert [note["start_tick"] for note in doubled] == [200, 400]
    assert [note["duration_ticks"] for note in doubled] == [100, 2]
    halved = scale_times(notes, 0.5)
    assert [note["start_tick"] for note in halved] == [50, 100]
    assert [note["duration_ticks"] for note in halved] == [25, 1]


def test_reverse_mirrors_whole_group():
    notes = [mk("a", start=0), mk("b", start=200), mk("c", start=500)]
    out = reverse(notes)
    assert [note["start_tick"] for note in out] == [500, 300, 0]
    assert [note["duration_ticks"] for note in out] == [100, 100, 100]


def test_reverse_tracks_subset():
    notes = [
        mk("x", start=0, track=0),
        mk("y", start=200, track=0),
        mk("p", start=50, track=1),
        mk("q", start=300, track=1),
    ]
    out = reverse(notes, tracks=[1])
    assert [note["start_tick"] for note in out] == [0, 200, 300, 50]
    unchanged = reverse(notes, tracks=[])
    assert [note["start_tick"] for note in unchanged] == [0, 200, 50, 300]


def test_duplicate_offsets_and_clears_copy_id():
    notes = [mk("a", pitch=120, start=0), mk("b", pitch=60, start=100)]
    out = duplicate(notes, tick_offset=50, pitch_offset=20)
    assert len(out) == 4
    assert [note["id"] for note in out] == ["a", "b", None, None]
    assert [note["start_tick"] for note in out] == [0, 100, 50, 150]
    assert [note["pitch"] for note in out] == [120, 60, 127, 80]
    assert [note["duration_ticks"] for note in out] == [100, 100, 100, 100]


def test_clamp_notes():
    notes = [mk(pitch=value) for value in (0, 60, 100, 127)]
    out = clamp_notes(notes, lo=50, hi=80)
    assert [note["pitch"] for note in out] == [50, 60, 80, 80]
    swapped = clamp_notes(notes, lo=100, hi=90)
    assert [note["pitch"] for note in swapped] == [90, 90, 100, 100]


def test_filter_notes_combined_and_inclusive():
    notes = [
        mk("a", pitch=60, start=0, velocity=80, track=0),
        mk("b", pitch=64, start=100, velocity=60, track=1),
        mk("c", pitch=72, start=200, velocity=90, track=1),
        mk("d", pitch=64, start=150, velocity=50, track=1),
    ]
    assert [n["id"] for n in filter_notes(notes, tracks=[1])] == ["b", "c", "d"]
    assert [n["id"] for n in filter_notes(notes, pitch_lo=64, pitch_hi=70)] == [
        "b",
        "d",
    ]
    assert [n["id"] for n in filter_notes(notes, tick_lo=100, tick_hi=150)] == [
        "b",
        "d",
    ]
    assert [n["id"] for n in filter_notes(notes, vel_lo=60, vel_hi=90)] == [
        "a",
        "b",
        "c",
    ]
    combined = filter_notes(
        notes, tracks=[1], pitch_lo=64, pitch_hi=64, vel_lo=55, vel_hi=65
    )
    assert [n["id"] for n in combined] == ["b"]
    assert filter_notes(notes, tracks=[9]) == []
    everything = filter_notes(notes)
    assert len(everything) == 4
    assert everything[0] is not notes[0]


def test_sort_notes_by_time_pitch_track():
    notes = [
        mk("b", pitch=60, start=200, track=1),
        mk("a", pitch=72, start=0, track=1),
        mk("c", pitch=60, start=100, track=0),
        mk("d", pitch=50, start=0, track=0),
    ]
    assert [n["id"] for n in sort_notes(notes, key="time")] == ["a", "d", "c", "b"]
    assert [n["id"] for n in sort_notes(notes, key="pitch")] == ["d", "b", "c", "a"]
    assert [n["id"] for n in sort_notes(notes, key="track")] == ["d", "c", "a", "b"]
    with pytest.raises(ValueError):
        sort_notes(notes, key="bogus")


def test_note_stats():
    stats = note_stats(sample())
    assert stats["count"] == 4
    assert stats["pitch_min"] == 60
    assert stats["pitch_max"] == 72
    assert stats["velocity_avg"] == 70.0
    assert stats["duration_avg"] == 122.5
    assert stats["start_min"] == 0
    assert stats["start_max"] == 500
    assert stats["by_track"] == {0: 2, 1: 2}


def test_apply_op_and_ops_menu():
    notes = sample()
    assert apply_op("transpose", notes, semitones=2) == transpose(notes, 2)
    assert apply_op("move", notes, tick_delta=10) == move(notes, tick_delta=10)
    assert apply_op("quantize", notes, grid_ticks=120) == quantize(notes, 120)
    assert apply_op("set_length", notes, ticks=60, mode="fixed") == set_length(
        notes, ticks=60, mode="fixed"
    )
    expected = {name for name, _params in CALLS}
    assert set(OPS) == expected
    assert all(isinstance(text, str) and text and "\n" not in text for text in OPS.values())
    assert "移调" in OPS["transpose"]
    with pytest.raises(ValueError):
        apply_op("not_a_real_op", notes)


def test_all_ops_keep_output_bounds():
    edge = [
        mk("e1", pitch=0, start=0, duration=1, velocity=1, track=0),
        mk("e2", pitch=127, start=10, duration=1, velocity=127, track=1),
    ]
    for name, params in CALLS:
        out = apply_op(name, edge, **params)
        assert out, name
        assert_bounds(out)
