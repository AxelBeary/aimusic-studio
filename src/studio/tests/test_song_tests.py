"""Tests for the declarative song-test DSL (song_tests.py)."""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import metrics, midi, ops, song_tests, theory  # noqa: E402


def make_doc(notes=((60, 0, 480), (64, 960, 480), (67, 1920, 480)),
             track_name='Lead'):
    """Build a midi.py document from (pitch, start_tick, duration) triples."""
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=500000, time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4,
                                 time=0))
    track = mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage('track_name', name=track_name, time=0))
    events = []
    for pitch, start, duration in notes:
        events.append((start, 1, pitch))
        events.append((start + duration, 0, pitch))
    events.sort()
    previous = 0
    for tick, is_on, pitch in events:
        track.append(mido.Message('note_on' if is_on else 'note_off',
                                  note=pitch, velocity=90 if is_on else 0,
                                  time=tick - previous))
        previous = tick
    return midi.document(mid)


def test_parse_line_forms_and_aliases():
    assert song_tests.parse_line('assert in_scale >= 0.9') == {
        'kind': 'metric', 'metric': 'pitch_in_scale_rate',
        'op': '>=', 'expected': 0.9}
    assert song_tests.parse_line('assert scale == 1')['metric'] == \
        'scale_consistency'
    assert song_tests.parse_line('assert no_overlap') == {'kind': 'no_overlap'}
    assert song_tests.parse_line('assert key is C major') == {
        'kind': 'key', 'root': 0, 'mode': 'major'}
    assert song_tests.parse_line('assert key is Am') == {
        'kind': 'key', 'root': 9, 'mode': 'minor'}


def test_parse_line_keeps_sharp_key_names_and_drops_comments():
    spec = song_tests.parse_line('assert key is C# major   # bright')
    assert spec == {'kind': 'key', 'root': 1, 'mode': 'major'}
    assert song_tests._strip_comment('assert key is F# minor') == \
        'assert key is F# minor'


def test_parse_line_rejects_bad_syntax():
    for text in ('', '   ', '# only a comment', 'assert', 'assert notes >',
                 'assert key is C dorian', 'not an assert'):
        with pytest.raises(song_tests.SongTestError):
            song_tests.parse_line(text)


def test_run_reports_line_numbers_and_skips_comments():
    doc = make_doc()
    rows = song_tests.run(doc, '# top\n\nassert notes == 3\nassert bogus >= 1\n')
    assert [row['line'] for row in rows] == [3, 4]
    assert rows[0]['ok'] is True
    assert rows[1]['ok'] is False
    assert 'unknown metric' in rows[1]['detail']


def test_bad_lines_do_not_stop_the_script():
    rows = song_tests.run(make_doc(),
                          'assert notes >\nnot an assert\nassert notes == 3\n')
    assert [row['ok'] for row in rows] == [False, False, True]


def test_rows_have_the_documented_shape():
    rows = song_tests.run(make_doc(), 'assert notes == 3\nassert notes == 9')
    for row in rows:
        assert set(row) == {'line', 'ok', 'detail', 'value'}
        assert isinstance(row['line'], int) and row['line'] >= 1
        assert isinstance(row['ok'], bool)
        assert isinstance(row['detail'], str) and row['detail']
    assert rows[0]['value'] == 3
    assert rows[1]['value'] == 3


def test_every_metric_can_be_asserted():
    doc = make_doc()
    report = metrics.analyze(doc)
    script = '\n'.join(f'assert {name} == {value!r}'
                       for name, value in report.items() if value is not None)
    rows = song_tests.run(doc, script)
    assert len(rows) == sum(value is not None for value in report.values())
    assert all(row['ok'] for row in rows), rows


def test_undefined_metric_is_a_failure_not_a_crash():
    rows = song_tests.run(make_doc(notes=((60, 0, 480),)),
                          'assert groove_consistency >= 0')
    assert rows[0]['ok'] is False
    assert 'undefined' in rows[0]['detail']
    assert rows[0]['value'] is None


def test_every_operator():
    doc = make_doc()
    good = ('assert polyphony >= 1\nassert polyphony <= 1\n'
            'assert polyphony == 1\nassert polyphony != 2\n'
            'assert polyphony > 0.5\nassert polyphony < 2\n')
    assert all(row['ok'] for row in song_tests.run(doc, good))
    assert song_tests.run(doc, 'assert polyphony > 1')[0]['ok'] is False


def test_no_overlap_passes_for_clean_and_chord_documents():
    for notes in (((60, 0, 480), (64, 0, 480), (67, 480, 480)),):
        row = song_tests.run(make_doc(notes), 'assert no_overlap')[0]
        assert row['ok'] is True
        assert row['value'] == 0


def test_no_overlap_flags_same_pitch_overlap():
    doc = {'tpb': 480, 'bars': [[0, 0.0, 2.0, 4, 4, 0, 1920]],
           'tracks': [{'index': 0, 'channel': 0, 'is_drum': False, 'notes': [
               [0.0, 0.5, 60, 90, 'a', 0, 480],
               [0.25, 0.5, 60, 90, 'b', 240, 480],
           ]}]}
    row = song_tests.run(doc, 'assert no_overlap')[0]
    assert row['ok'] is False
    assert row['value'] >= 1
    assert 'overlaps' in row['detail']


def _c_major_doc():
    return make_doc(tuple((pitch, i * 480, 480)
                          for i, pitch in enumerate((60, 62, 64, 65, 67, 69, 71))))


def test_key_assertion_matches_detected_key():
    doc = _c_major_doc()
    detected = theory.detect_key(ops.notes_from_doc(doc))
    assert detected['ok']
    label = f"{detected['root_name']} {detected['scale']}"
    row = song_tests.run(doc, f'assert key is {label}')[0]
    assert row['ok'] is True, row
    assert row['value'] == label


def test_key_assertion_reports_a_mismatch():
    doc = _c_major_doc()
    detected = theory.detect_key(ops.notes_from_doc(doc))
    other = 'minor' if detected['scale'] == 'major' else 'major'
    row = song_tests.run(doc, f'assert key is C {other}')[0]
    assert row['ok'] is False
    assert 'expected' in row['detail']


def test_key_assertion_undefined_without_notes():
    row = song_tests.run(make_doc(notes=()), 'assert key is C major')[0]
    assert row['ok'] is False
    assert 'undefined' in row['detail']


def test_measure_ticks_and_key_options_reach_metrics():
    doc = make_doc()
    report = metrics.analyze(doc, measure_ticks=960, root=0, mode='minor')
    script = f'assert pitch_in_scale_rate == {report["pitch_in_scale_rate"]!r}'
    row = song_tests.run(doc, script, measure_ticks=960, root=0,
                         mode='minor')[0]
    assert row['ok'] is True, row


def test_empty_script_yields_no_rows_but_is_not_a_pass():
    doc = make_doc()
    assert song_tests.run(doc, '') == []
    assert song_tests.run(doc, '# only comments\n\n') == []
    assert song_tests.summarize([])['ok'] is False


def test_summarize_counts():
    assert song_tests.summarize([]) == {
        'total': 0, 'passed': 0, 'failed': 0, 'ok': False}
    rows = song_tests.run(make_doc(),
                          'assert notes == 3\nassert notes > 9')
    assert song_tests.summarize(rows) == {
        'total': 2, 'passed': 1, 'failed': 1, 'ok': False}
    assert song_tests.summarize(song_tests.run(make_doc(), 'assert notes == 3'))[
        'ok'] is True


def test_load_script_reads_utf8(tmp_path):
    path = tmp_path / 'checks.songtest'
    path.write_text('# 检查\nassert notes == 3\n', encoding='utf-8')
    assert 'assert notes == 3' in song_tests.load_script(path)


def test_load_script_rejects_empty(tmp_path):
    path = tmp_path / 'empty.songtest'
    path.write_text(' \n# nothing\n', encoding='utf-8')
    with pytest.raises(song_tests.SongTestError, match='empty'):
        song_tests.load_script(path)


def test_load_script_rejects_oversized(tmp_path):
    path = tmp_path / 'big.songtest'
    path.write_text('#' * (song_tests.MAX_SCRIPT_BYTES + 1), encoding='utf-8')
    with pytest.raises(song_tests.SongTestError, match='too large'):
        song_tests.load_script(path)


def test_load_script_rejects_non_utf8_and_missing(tmp_path):
    path = tmp_path / 'bad.songtest'
    path.write_bytes(b'\xff\xfeassert notes >= 1\n')
    with pytest.raises(song_tests.SongTestError, match='UTF-8'):
        song_tests.load_script(path)
    with pytest.raises(song_tests.SongTestError, match='cannot read'):
        song_tests.load_script(tmp_path / 'nope.songtest')
