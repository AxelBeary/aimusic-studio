"""Pure note transforms for the studio MIDI workspace.

Notes are plain dicts with the keys 'id', 'pitch', 'start_tick',
'duration_ticks', 'velocity', 'track' and 'channel'.  Every function here is
pure: it returns a new list containing new dicts, never mutates its input, and
performs no I/O.  'mido' is deliberately not imported so the server, CLI and
tests can use these helpers without a MIDI file on disk.
"""
from __future__ import annotations

import math
import random

__all__ = [
    "transpose",
    "move",
    "quantize",
    "quantize_velocity",
    "humanize",
    "scale_velocity",
    "set_velocity",
    "velocity_ramp",
    "set_length",
    "scale_times",
    "reverse",
    "duplicate",
    "clamp_notes",
    "filter_notes",
    "sort_notes",
    "note_stats",
    "apply_op",
    "OPS",
]

PITCH_MIN = 0
PITCH_MAX = 127
VELOCITY_MIN = 1
VELOCITY_MAX = 127


def _clamp(value: int, lo: int, hi: int) -> int:
    """Clamp an integer to the inclusive range [lo, hi]."""
    if value < lo:
        return lo
    if value > hi:
        return hi
    return value


def _round_half_up(value: float) -> int:
    """Round to the nearest integer with halves going up (not banker's rounding)."""
    return int(math.floor(value + 0.5))


def _copy_note(note: dict) -> dict:
    """Return a new, validated note dict; the input dict is never touched."""
    out = dict(note)
    out["id"] = note.get("id")
    out["pitch"] = _clamp(int(note["pitch"]), PITCH_MIN, PITCH_MAX)
    out["start_tick"] = max(0, int(note["start_tick"]))
    out["duration_ticks"] = max(1, int(note["duration_ticks"]))
    out["velocity"] = _clamp(int(note["velocity"]), VELOCITY_MIN, VELOCITY_MAX)
    out["track"] = int(note.get("track", 0))
    out["channel"] = int(note.get("channel", 0))
    return out


def _copy_notes(notes: list[dict]) -> list[dict]:
    """Copy and validate every note."""
    return [_copy_note(note) for note in notes]


def transpose(notes: list[dict], semitones: int) -> list[dict]:
    """Shift every pitch by 'semitones' and clamp the result to 0..127.

    Out-of-range notes are clamped, never dropped.
    """
    if not notes:
        return []
    delta = int(semitones)
    out = []
    for note in notes:
        copied = _copy_note(note)
        copied["pitch"] = _clamp(copied["pitch"] + delta, PITCH_MIN, PITCH_MAX)
        out.append(copied)
    return out


def move(notes: list[dict], tick_delta: int = 0, pitch_delta: int = 0) -> list[dict]:
    """Shift starts by 'tick_delta' and pitches by 'pitch_delta'.

    Starts never fall below 0 and pitches stay inside 0..127.
    """
    if not notes:
        return []
    tick_step = int(tick_delta)
    pitch_step = int(pitch_delta)
    out = []
    for note in notes:
        copied = _copy_note(note)
        copied["start_tick"] = max(0, copied["start_tick"] + tick_step)
        copied["pitch"] = _clamp(copied["pitch"] + pitch_step, PITCH_MIN, PITCH_MAX)
        out.append(copied)
    return out


def quantize(
    notes: list[dict],
    grid_ticks: int,
    strength: float = 1.0,
    *,
    quantize_start: bool = True,
    quantize_duration: bool = True,
) -> list[dict]:
    """Snap starts and durations toward multiples of 'grid_ticks'.

    'strength' is clamped to 0..1: 0 leaves the notes untouched, 1 snaps
    fully, values in between move only that fraction of the distance.  When
    'quantize_duration' is on and 'strength' is positive every duration is at
    least 'grid_ticks' long.
    """
    if not notes:
        return []
    grid = int(grid_ticks)
    if grid <= 0:
        raise ValueError("grid_ticks 必须大于 0")
    amount = max(0.0, min(1.0, float(strength)))
    out = _copy_notes(notes)
    if amount <= 0.0:
        return out
    for note in out:
        if quantize_start:
            target = _round_half_up(note["start_tick"] / grid) * grid
            note["start_tick"] = max(
                0,
                _round_half_up(
                    note["start_tick"] + (target - note["start_tick"]) * amount
                ),
            )
        if quantize_duration:
            target = max(
                grid, _round_half_up(note["duration_ticks"] / grid) * grid
            )
            blended = _round_half_up(
                note["duration_ticks"]
                + (target - note["duration_ticks"]) * amount
            )
            note["duration_ticks"] = max(grid, blended)
    return out


def quantize_velocity(notes: list[dict], step: int = 8) -> list[dict]:
    """Snap every velocity to the nearest multiple of 'step' (clamped 1..127)."""
    if not notes:
        return []
    size = int(step)
    if size <= 0:
        raise ValueError("step 必须大于 0")
    out = _copy_notes(notes)
    for note in out:
        snapped = _round_half_up(note["velocity"] / size) * size
        note["velocity"] = _clamp(snapped, VELOCITY_MIN, VELOCITY_MAX)
    return out


def humanize(
    notes: list[dict],
    timing_ticks: int = 0,
    velocity_range: int = 0,
    seed=None,
) -> list[dict]:
    """Add random timing and velocity offsets, clamped to valid ranges.

    'seed' makes the result reproducible; a private random.Random is used so
    the global random state is never touched.  Both offsets are inclusive.
    """
    if not notes:
        return []
    timing = max(0, int(timing_ticks))
    velocity_span = max(0, int(velocity_range))
    rng = random.Random(seed)
    out = _copy_notes(notes)
    for note in out:
        if timing:
            note["start_tick"] = max(
                0, note["start_tick"] + rng.randint(-timing, timing)
            )
        if velocity_span:
            note["velocity"] = _clamp(
                note["velocity"] + rng.randint(-velocity_span, velocity_span),
                VELOCITY_MIN,
                VELOCITY_MAX,
            )
    return out


def scale_velocity(notes: list[dict], factor: float = 1.0, offset: float = 0) -> list[dict]:
    """Compute round(velocity * factor + offset) and clamp to 1..127."""
    if not notes:
        return []
    scale = float(factor)
    shift = float(offset)
    out = _copy_notes(notes)
    for note in out:
        value = int(round(note["velocity"] * scale + shift))
        note["velocity"] = _clamp(value, VELOCITY_MIN, VELOCITY_MAX)
    return out


def set_velocity(notes: list[dict], value: int) -> list[dict]:
    """Set every velocity to 'value', clamped to 1..127."""
    if not notes:
        return []
    target = _clamp(int(value), VELOCITY_MIN, VELOCITY_MAX)
    out = _copy_notes(notes)
    for note in out:
        note["velocity"] = target
    return out


def velocity_ramp(
    notes: list[dict], start: int = 1, end: int = 127, by: str = "time"
) -> list[dict]:
    """Interpolate velocities from 'start' to 'end'.

    by='time' orders notes by start_tick; by='index' uses list order.  The
    returned list keeps the input order.  A single note receives 'start'.
    """
    if not notes:
        return []
    if by not in ("time", "index"):
        raise ValueError("by 只能是 'time' 或 'index'")
    first = _clamp(int(start), VELOCITY_MIN, VELOCITY_MAX)
    last = _clamp(int(end), VELOCITY_MIN, VELOCITY_MAX)
    order = list(range(len(notes)))
    if by == "time":
        order.sort(key=lambda index: notes[index]["start_tick"])
    total = len(order)
    values = {}
    for rank, index in enumerate(order):
        ratio = 0.0 if total == 1 else rank / (total - 1)
        values[index] = _clamp(
            int(round(first + (last - first) * ratio)), VELOCITY_MIN, VELOCITY_MAX
        )
    out = _copy_notes(notes)
    for index, note in enumerate(out):
        note["velocity"] = values[index]
    return out


def set_length(
    notes: list[dict],
    ticks: int | None = None,
    mode: str = "fixed",
    *,
    min_ticks: int = 1,
) -> list[dict]:
    """Set note durations according to 'mode'.

    'fixed' uses 'ticks' for every note (None keeps its current length);
    'legato' extends each note to the next onset on the same track, the last
    note on a track keeps its length or takes 'ticks' when given; 'staccato'
    halves each duration.  All results are at least 'min_ticks' (and at least
    1).
    """
    if not notes:
        return []
    if mode not in ("fixed", "legato", "staccato"):
        raise ValueError("mode 只能是 'fixed'、'legato' 或 'staccato'")
    floor = max(1, int(min_ticks))
    out = _copy_notes(notes)

    if mode == "fixed":
        if ticks is not None:
            fixed = max(floor, int(ticks))
            for note in out:
                note["duration_ticks"] = fixed
        else:
            for note in out:
                note["duration_ticks"] = max(floor, note["duration_ticks"])
        return out

    if mode == "staccato":
        for note in out:
            note["duration_ticks"] = max(floor, note["duration_ticks"] // 2)
        return out

    groups: dict[int, list[int]] = {}
    for index, note in enumerate(out):
        groups.setdefault(note["track"], []).append(index)
    for indices in groups.values():
        indices.sort(key=lambda index: (out[index]["start_tick"], index))
        for position, index in enumerate(indices):
            note = out[index]
            if position + 1 < len(indices):
                next_start = out[indices[position + 1]]["start_tick"]
                note["duration_ticks"] = max(floor, next_start - note["start_tick"])
            elif ticks is not None:
                note["duration_ticks"] = max(floor, int(ticks))
            else:
                note["duration_ticks"] = max(floor, note["duration_ticks"])
    return out


def scale_times(notes: list[dict], factor: float) -> list[dict]:
    """Multiply start_tick and duration_ticks by 'factor'.

    The result is rounded; starts stay >= 0 and durations stay >= 1.
    """
    if not notes:
        return []
    amount = float(factor)
    out = _copy_notes(notes)
    for note in out:
        note["start_tick"] = max(0, _round_half_up(note["start_tick"] * amount))
        note["duration_ticks"] = max(
            1, _round_half_up(note["duration_ticks"] * amount)
        )
    return out


def reverse(notes: list[dict], *, tracks=None) -> list[dict]:
    """Mirror note times inside the selected group while keeping durations.

    The axis is the group's [min_start, max_end] span.  When 'tracks' is given
    only notes on those tracks move; all other notes are returned unchanged
    (but still as fresh dicts).
    """
    if not notes:
        return []
    out = _copy_notes(notes)
    if tracks is None:
        selected = list(range(len(out)))
    else:
        wanted = {int(track) for track in tracks}
        selected = [index for index, note in enumerate(out) if note["track"] in wanted]
    if not selected:
        return out
    low = min(out[index]["start_tick"] for index in selected)
    high = max(
        out[index]["start_tick"] + out[index]["duration_ticks"] for index in selected
    )
    axis = low + high
    for index in selected:
        note = out[index]
        note["start_tick"] = max(
            0, axis - (note["start_tick"] + note["duration_ticks"])
        )
    return out


def duplicate(
    notes: list[dict], tick_offset: int = 0, pitch_offset: int = 0
) -> list[dict]:
    """Return the originals followed by offset copies.

    Copies get id=None so the caller can assign fresh ids.  Starts and pitches
    of the copies are clamped to valid ranges.
    """
    if not notes:
        return []
    tick_step = int(tick_offset)
    pitch_step = int(pitch_offset)
    out = _copy_notes(notes)
    copies = []
    for note in out:
        copied = dict(note)
        copied["id"] = None
        copied["start_tick"] = max(0, copied["start_tick"] + tick_step)
        copied["pitch"] = _clamp(copied["pitch"] + pitch_step, PITCH_MIN, PITCH_MAX)
        copies.append(copied)
    return out + copies


def clamp_notes(notes: list[dict], lo: int = 0, hi: int = 127) -> list[dict]:
    """Clamp every pitch into the inclusive [lo, hi] range."""
    if not notes:
        return []
    low, high = int(lo), int(hi)
    if low > high:
        low, high = high, low
    low = _clamp(low, PITCH_MIN, PITCH_MAX)
    high = _clamp(high, PITCH_MIN, PITCH_MAX)
    if low > high:
        low, high = high, low
    out = _copy_notes(notes)
    for note in out:
        note["pitch"] = _clamp(note["pitch"], low, high)
    return out


def filter_notes(
    notes: list[dict],
    *,
    tracks=None,
    pitch_lo: int | None = None,
    pitch_hi: int | None = None,
    tick_lo: int | None = None,
    tick_hi: int | None = None,
    vel_lo: int | None = None,
    vel_hi: int | None = None,
) -> list[dict]:
    """Return copies of the notes that satisfy every supplied inclusive bound.

    tick_lo/tick_hi compare against start_tick.  None disables a filter.
    """
    if not notes:
        return []
    wanted = None if tracks is None else {int(track) for track in tracks}
    out = []
    for note in notes:
        if wanted is not None and note["track"] not in wanted:
            continue
        if pitch_lo is not None and note["pitch"] < int(pitch_lo):
            continue
        if pitch_hi is not None and note["pitch"] > int(pitch_hi):
            continue
        if tick_lo is not None and note["start_tick"] < int(tick_lo):
            continue
        if tick_hi is not None and note["start_tick"] > int(tick_hi):
            continue
        if vel_lo is not None and note["velocity"] < int(vel_lo):
            continue
        if vel_hi is not None and note["velocity"] > int(vel_hi):
            continue
        out.append(_copy_note(note))
    return out


def sort_notes(notes: list[dict], key: str = "time") -> list[dict]:
    """Sort by 'time' (start_tick), 'pitch' or 'track'.

    time and pitch are stable; track also orders by start and pitch within a
    track.
    """
    if not notes:
        return []
    if key == "time":
        ordered = sorted(notes, key=lambda note: note["start_tick"])
    elif key == "pitch":
        ordered = sorted(notes, key=lambda note: note["pitch"])
    elif key == "track":
        ordered = sorted(
            notes,
            key=lambda note: (note["track"], note["start_tick"], note["pitch"]),
        )
    else:
        raise ValueError("key 只能是 'time'、'pitch' 或 'track'")
    return _copy_notes(ordered)


def note_stats(notes: list[dict]) -> dict:
    """Return aggregate statistics for a note list.

    Empty input yields zero/None values and an empty by_track map instead of
    raising.
    """
    if not notes:
        return {
            "count": 0,
            "pitch_min": None,
            "pitch_max": None,
            "velocity_avg": None,
            "duration_avg": None,
            "start_min": None,
            "start_max": None,
            "by_track": {},
        }
    count = len(notes)
    by_track: dict[int, int] = {}
    for note in notes:
        track = int(note.get("track", 0))
        by_track[track] = by_track.get(track, 0) + 1
    return {
        "count": count,
        "pitch_min": min(note["pitch"] for note in notes),
        "pitch_max": max(note["pitch"] for note in notes),
        "velocity_avg": sum(note["velocity"] for note in notes) / count,
        "duration_avg": sum(note["duration_ticks"] for note in notes) / count,
        "start_min": min(note["start_tick"] for note in notes),
        "start_max": max(note["start_tick"] for note in notes),
        "by_track": {track: by_track[track] for track in sorted(by_track)},
    }




def swing(notes: list[dict], grid_ticks: int, strength: float = 0.5,
          *, tracks=None) -> list[dict]:
    """Delay the off-beat of every grid pair, creating a swung feel.

    strength=0 keeps straight time, strength=1 gives a triplet feel
    (the off-beat lands two thirds of the way through the pair).
    """
    g = max(1, int(grid_ticks))
    amount = max(0.0, min(1.0, float(strength))) * g / 3.0
    out = []
    for note in notes:
        m = _copy_note(note)
        if tracks is None or m.get("track") in tracks:
            pos = int(m["start_tick"]) % (2 * g)
            if pos == g:
                m["start_tick"] = max(0, int(m["start_tick"]) + int(round(amount)))
        out.append(m)
    return out


def insert_time(notes: list[dict], at_tick: int, length: int) -> list[dict]:
    """Push every note that starts at or after at_tick later by length ticks."""
    at = max(0, int(at_tick))
    length = max(0, int(length))
    out = []
    for note in notes:
        m = _copy_note(note)
        if int(m["start_tick"]) >= at:
            m["start_tick"] = int(m["start_tick"]) + length
        out.append(m)
    return out


def delete_time(notes: list[dict], start_tick: int, end_tick: int) -> list[dict]:
    """Remove a time range: notes inside vanish, later notes slide left.

    Notes straddling either edge are trimmed instead of dropped, so a held
    chord does not disappear when you cut a bar out of the middle.
    """
    start = max(0, int(start_tick))
    end = max(start + 1, int(end_tick))
    span = end - start
    out = []
    for note in notes:
        m = _copy_note(note)
        st, dur = int(m["start_tick"]), max(1, int(m["duration_ticks"]))
        en = st + dur
        if en <= start:
            out.append(m)
        elif st >= end:
            m["start_tick"] = st - span
            out.append(m)
        elif st >= start and en <= end:
            continue                          # fully inside the cut
        elif st < start:
            # the note survives only up to the cut point
            m["duration_ticks"] = max(1, start - st)
            out.append(m)
        else:                                  # starts inside, ends after
            m["start_tick"] = start
            m["duration_ticks"] = max(1, en - end)
            out.append(m)
    return out

OPS: dict[str, str] = {
    "transpose": "整体移调，音高限制在 0..127",
    "move": "整体平移时间与音高，起点不小于 0",
    "quantize": "按网格吸附起点与时长，strength 控制吸附强度",
    "quantize_velocity": "力度吸附到 step 的整数倍（1..127）",
    "humanize": "随机人性化时间与力度偏移，seed 固定可复现",
    "scale_velocity": "力度按系数缩放并加偏移，限制在 1..127",
    "set_velocity": "把所有音符力度设为同一值（1..127）",
    "velocity_ramp": "力度渐变，按时间或列表顺序插值",
    "set_length": "设置音符长度：fixed / legato / staccato",
    "scale_times": "时间缩放，起点与时长同乘系数",
    "reverse": "时间镜像并保持时值，可按 tracks 限定分组",
    "duplicate": "复制音符并偏移，副本 id 置空待分配",
    "clamp_notes": "把音高限制到 [lo, hi] 区间",
    "filter_notes": "按轨道、音高、起点或力度过滤音符",
    "sort_notes": "排序：time / pitch / track",
    "swing": "摇摆：把反拍往后推，strength 0..1",
    "insert_time": "在 at_tick 处插入 length tick 的空白（后面整体右移）",
    "delete_time": "删掉一段 [start_tick, end_tick)，后面的整体左移",
}

_DISPATCH = {
    "transpose": transpose,
    "move": move,
    "quantize": quantize,
    "quantize_velocity": quantize_velocity,
    "humanize": humanize,
    "scale_velocity": scale_velocity,
    "set_velocity": set_velocity,
    "velocity_ramp": velocity_ramp,
    "set_length": set_length,
    "scale_times": scale_times,
    "reverse": reverse,
    "duplicate": duplicate,
    "clamp_notes": clamp_notes,
    "filter_notes": filter_notes,
    "sort_notes": sort_notes,
    "swing": swing,
    "insert_time": insert_time,
    "delete_time": delete_time,
}


def apply_op(name: str, notes: list[dict], **params) -> list[dict]:
    """Dispatch to a transform by name; unknown names raise ValueError."""
    try:
        func = _DISPATCH[name]
    except KeyError:
        raise ValueError(f"未知的音符操作：{name}") from None
    return func(notes, **params)
