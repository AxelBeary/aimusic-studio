"""Tests for the browser document builder (midi.build).

Two of these lock regressions that the old version had:
  * only the FIRST time signature was read, so 4/4 -> 3/4 pieces got a wrong grid
  * track metadata (instrument, drum flag, volume/pan) did not exist at all
"""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import midi  # noqa: E402


def _abs_track(events, tpb=480):
    """events: [(tick, msg)] -> MidiTrack with delta times."""
    tr = mido.MidiTrack()
    prev = 0
    for tick, msg in sorted(events, key=lambda e: (e[0], 1 if e[1].type == 'note_on' else 0)):
        tr.append(msg.copy(time=max(0, tick - prev)))
        prev = tick
    return tr


def build(tmp_path, *, sig_change=True):
    mid = mido.MidiFile(ticks_per_beat=480)
    # conductor track
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('track_name', name='conductor', time=0))
    meta.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    meta.append(mido.MetaMessage('marker', text='intro', time=0))
    if sig_change:
        meta.append(mido.MetaMessage('time_signature', numerator=3, denominator=4,
                                     time=1920))
    # strings track
    tr = _abs_track([
        (0, mido.Message('program_change', program=48, channel=0)),
        (0, mido.Message('control_change', control=7, value=90, channel=0)),
        (0, mido.Message('control_change', control=10, value=20, channel=0)),
        (0, mido.Message('note_on', note=60, velocity=80, channel=0)),
        (480, mido.Message('note_off', note=60, velocity=0, channel=0)),
        (480, mido.Message('note_on', note=64, velocity=70, channel=0)),
        (960, mido.Message('note_off', note=64, velocity=0, channel=0)),
        # keep the piece long enough to cross the 3/4 change at tick 1920
        (960, mido.Message('note_on', note=67, velocity=70, channel=0)),
        (3840, mido.Message('note_off', note=67, velocity=0, channel=0)),
    ])
    tr.name = 'Chords'
    mid.tracks.append(tr)
    # drum track (channel 9)
    dr = _abs_track([
        (0, mido.Message('note_on', note=36, velocity=110, channel=9)),
        (240, mido.Message('note_off', note=36, velocity=0, channel=9)),
    ])
    dr.name = 'Kit'
    mid.tracks.append(dr)
    out = tmp_path / 'in.mid'
    mid.save(str(out))
    return out


@pytest.fixture
def doc(tmp_path):
    return midi.build(build(tmp_path))


def test_basic_shape(doc):
    assert doc['tpb'] == 480
    assert doc['duration'] == pytest.approx(4.0, abs=1e-6)
    assert doc['note_count'] == 4
    ids = [n[4] for t in doc['tracks'] for n in t['notes']]
    assert len(ids) == len(set(ids)) == 4


def test_track_metadata(doc):
    by_name = {t['name']: t for t in doc['tracks']}
    chords = by_name['Chords']
    assert chords['program'] == 48
    assert chords['instrument'] == 'String Ensemble 1'
    assert chords['category'] == 'Ensemble'
    assert chords['is_drum'] is False
    assert chords['volume'] == 90 and chords['pan'] == 20
    kit = by_name['Kit']
    assert kit['is_drum'] is True and kit['channel'] == 9
    assert kit['id'] == 't2' and kit['index'] == 2


def test_all_time_signatures_are_reported(doc):
    """P2 regression: the old reader took only the first one."""
    ts = doc['time_signatures']
    assert len(ts) == 2, ts
    assert doc['duration'] >= 4.0
    assert ts[0][1:3] == [4, 4] and ts[1][1:3] == [3, 4]
    assert ts[1][0] == pytest.approx(2.0)


def test_bars_follow_the_signature_change(doc):
    bars = doc['bars']
    assert bars[0][3:5] == [4, 4]
    assert bars[0][2] == pytest.approx(2.0)          # 4/4 at 120bpm = 2s
    # the bar that starts at the change is 3/4 = 1.5s
    three = [b for b in bars if b[1] == pytest.approx(2.0) and b[3] == 3]
    assert three and three[0][2] == pytest.approx(1.5)


def test_tempo_map_and_seconds(doc):
    assert doc['tempo_map'][0][0] == 0
    assert doc['tempo_map'][0][1] == pytest.approx(120.0)
    assert doc['tempos'][0][1] == pytest.approx(120.0)


def test_markers(doc):
    assert doc['markers'] and doc['markers'][0][1] == 'intro'


def test_note_tick_fields_match_seconds(doc):
    """At 120bpm and 480 tpb, one beat is 0.5s — so 480 ticks must be 0.5s."""
    for tr in doc['tracks']:
        for n in tr['notes']:
            assert n[5] >= 0 and n[6] >= 1
            assert n[0] == pytest.approx(n[5] / 960.0, abs=1e-3)
            assert n[1] == pytest.approx(n[6] / 960.0, abs=1e-3)


def test_overlap_is_kept_and_unterminated_warns(tmp_path):
    """Overlapping same-pitch notes are preserved (LIFO), unterminated ones warn.

    Before the single-pairing-rule change the reader truncated the earlier note
    and reported an 'overlapping' warning, so this file parsed to 2 notes out of
    3 note_on events.  Now both overlapping notes survive and only the genuinely
    unterminated one warns.
    """
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.Message('note_on', note=60, velocity=80, time=0))
    tr.append(mido.Message('note_on', note=60, velocity=80, time=120))   # overlap
    tr.append(mido.Message('note_off', note=60, velocity=0, time=120))
    # 64 never gets a note_off
    tr.append(mido.Message('note_on', note=64, velocity=70, time=0))
    out = tmp_path / 'warn.mid'
    mid.save(str(out))
    doc = midi.build(out)
    assert any('unterminated' in w for w in doc['warnings'])
    # nothing is dropped: both overlapping 60s plus the hanging 64
    assert doc['note_count'] == 3
    notes = doc['tracks'][0]['notes']
    assert sorted(n[2] for n in notes) == [60, 60, 64]
    # Absolute ticks here are 0 / 120 / 240 / 240: only ONE note_off exists, so
    # LIFO closes the later onset (120) at 240 and leaves the earlier one (0)
    # to be closed by the end of the track, also at 240.
    sixty = sorted((n[5], n[6]) for n in notes if n[2] == 60)
    assert sixty == [(0, 240), (120, 120)]
    # the hanging 64 has no note_off, so it ends at the track's last tick
    hanging = next(n for n in notes if n[2] == 64)
    assert hanging[5] == 240 and hanging[6] == 0
    # ids are distinct even though two notes share pitch and channel
    assert len({n[4] for n in notes}) == 3


def test_empty_midi_is_safe(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    mid.tracks.append(mido.MidiTrack())
    out = tmp_path / 'empty.mid'
    mid.save(str(out))
    doc = midi.build(out)
    assert doc['note_count'] == 0 and doc['tracks'] == [] and doc['bars'] == []
