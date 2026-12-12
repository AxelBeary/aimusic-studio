"""Tests for the CLI/MCP engine (the non-HTTP writing path)."""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import (  # noqa: E402
    __version__,  # noqa: E402
    engine,
    mcp_server,
)
from studio.config import resolve  # noqa: E402


def build(path):
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage('track_name', name='Lead', time=0))
    tr.append(mido.Message('program_change', program=0, channel=0, time=0))
    for pitch, start in ((60, 0), (64, 480), (67, 960)):
        tr.append(mido.Message('note_on', note=pitch, velocity=90,
                               time=start - (0 if pitch == 60 else 0)))
    # rebuild with clean deltas (the loop above is only a placeholder)
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    tr = mido.MidiTrack()
    mid.tracks.append(tr)
    tr.append(mido.MetaMessage('track_name', name='Lead', time=0))
    tr.append(mido.Message('program_change', program=0, channel=0, time=0))
    events = []
    for pitch, start in ((60, 0), (64, 480), (67, 960)):
        events.append((start, 1, pitch))
        events.append((start + 240, 0, pitch))
    events.sort()
    prev = 0
    for tick, on, pitch in events:
        tr.append(mido.Message('note_on' if on else 'note_off', note=pitch,
                               velocity=90 if on else 0, time=tick - prev))
        prev = tick
    mid.save(str(path))
    return path


def test_mcp_server_advertises_package_version():
    assert mcp_server.SERVER["version"] == __version__


def test_mcp_exposes_reviewable_co_writing_tools():
    result = mcp_server.handle({"method": "tools/list", "id": 1})
    tools = {tool["name"]: tool for tool in result["result"]["tools"]}
    assert {"propose_patch", "proposal_status"} <= tools.keys()
    assert "accept" in tools["proposal_status"]["description"]


@pytest.fixture
def eng(tmp_path):
    build(tmp_path / 'song.mid')
    return engine.Engine(resolve(tmp_path))


def test_mcp_room_piece_reads_current_server_catalog():
    class FakeClient:
        def __init__(self):
            self.calls = []

        def get(self, path):
            self.calls.append(path)
            if path == '/api/piece/external-song':
                return {'id': 'external-song', 'title': 'External song'}
            if path == '/api/piece/album%2Fsong':
                raise AssertionError('direct IDs should not need fallback')
            if path == '/api/piece/Imported%20Tune':
                import urllib.error
                raise urllib.error.HTTPError(path, 404, 'missing', {}, None)
            if path == '/api/piece/_full':
                import urllib.error
                raise urllib.error.HTTPError(path, 404, 'missing', {}, None)
            if path == '/api/pieces':
                return [
                    {'id': 'opened/Imported%20Tune', 'title': 'Imported Tune', 'stem': 'Imported Tune'},
                    {'id': 'build/demo', 'title': 'demo', 'stem': '_full'},
                ]
            if path == '/api/piece/opened%2FImported%2520Tune':
                return {'id': 'opened/Imported%20Tune', 'title': 'Imported Tune'}
            if path == '/api/piece/build%2Fdemo':
                return {'id': 'build/demo', 'title': 'demo', 'stem': '_full'}
            raise AssertionError(path)

    client = FakeClient()
    direct = mcp_server._room_piece(client, 'external-song')
    assert direct['id'] == 'external-song'
    imported = mcp_server._room_piece(client, 'Imported Tune')
    assert imported['title'] == 'Imported Tune'
    full = mcp_server._room_piece(client, '_full')
    assert full['stem'] == '_full'


def test_mcp_read_notes_returns_strong_revision(eng, monkeypatch):
    from studio import room

    piece = eng.find('song')
    doc = eng.doc(piece)
    doc.update({'id': piece.id, 'title': piece.title, 'has_audio': False,
                'proposal_rev': 'sha256-current'})

    class FakeClient:
        def get(self, path):
            assert path == '/api/piece/song'
            return doc

    monkeypatch.setattr(mcp_server, 'engine', lambda: eng)
    monkeypatch.setattr(room, 'ensure_server', lambda paths: (FakeClient(), False))
    result = mcp_server.call('read_notes', {'piece': 'song'})
    payload = __import__('json').loads(result['content'][0]['text'])
    assert payload['piece'] == 'song'
    assert payload['base'] == 'sha256-current'
    assert payload['count'] == 3


def test_find_and_summary(eng):
    piece = eng.find('song')
    s = eng.summary(piece)
    assert s['note_count'] == 3
    assert s['tracks'][0]['name'] == 'Lead'


def test_transform_writes_new_file_and_keeps_source(eng, tmp_path):
    before = (tmp_path / 'song.mid').read_bytes()
    res = eng.transform('song', 'transpose', {'semitones': 12},
                        {'tracks': [1]})
    assert res['ok'] and res['updated'] == 3
    assert (tmp_path / 'song.mid').read_bytes() == before
    out = eng.doc(res['path'])
    assert sorted(n[2] for t in out['tracks'] for n in t['notes']) == [72, 76, 79]


def test_engine_reopens_saved_version_ids(eng):
    res = eng.transform('song', 'transpose', {'semitones': 1}, {'tracks': [1]})
    piece_id = 'edits/' + Path(res['path']).stem
    piece = eng.find(piece_id)
    assert piece.id == piece_id
    assert eng.summary(piece)['note_count'] == 3
    from studio import project
    project.record_save(eng.paths.data, 'song', str(eng.paths.root / 'song.mid'),
                        piece_id, {'updated': 3})
    assert eng.history(piece_id)['source'] == 'song'


def test_transform_rejects_empty_selection(eng):
    with pytest.raises(ValueError):
        eng.transform('song', 'transpose', {'semitones': 1}, {'tracks': [0]})


def test_set_cc_writes_lane(eng):
    res = eng.set_cc('song', 1, 1, [[0, 0], [480, 64]])
    assert res['cc_tracks'] == 1
    mid = mido.MidiFile(res['path'])
    ccs = [m.value for m in mid.tracks[1]
           if m.type == 'control_change' and m.control == 1]
    assert ccs == [0, 64]


def test_edit_meta_replaces_tempo_and_markers(eng):
    res = eng.edit_meta('song', {'tempo': [{'tick': 0, 'bpm': 90}],
                                 'markers': [{'tick': 0, 'text': 'intro'}]})
    assert res['meta_events'] == 2
    mid = mido.MidiFile(res['path'])
    tempos = [round(6e7 / m.tempo) for m in mid.tracks[0] if m.type == 'set_tempo']
    assert tempos == [90]
    marks = [m.text for m in mid.tracks[0] if m.type == 'marker']
    assert marks == ['intro']


def test_edit_meta_requires_something(eng):
    with pytest.raises(ValueError):
        eng.edit_meta('song', {})


def test_history_links_saved_versions(eng):
    from studio import project
    eng.transform('song', 'transpose', {'semitones': 2}, {'tracks': [1]})
    project.record_save(eng.paths.data, 'song', str(eng.paths.root / 'song.mid'),
                        'edits/x', {'updated': 3})
    hist = eng.history('song')
    assert hist['source'] == 'song'
    assert hist['versions'][-1]['piece_id'] == 'edits/x'


def test_stems_without_synth_reports_cleanly(eng):
    res = eng.stems('song')
    assert res['ok'] is False
    assert 'FluidSynth' in res['detail'] or 'SoundFont' in res['detail']


def test_offset_records_time_after_successful_estimate(eng, monkeypatch):
    """Regression: the success path called time.time() without importing time.

    Before the fix this raised NameError the first time a fresh estimate
    succeeded; the cached path returned before that line, which is why the
    suite never caught it.
    """
    from studio import align

    piece = eng.find('song')
    piece.audio = piece.midi.with_suffix('.wav')   # pretend audio is paired
    piece.audio.write_bytes(b'')                  # content is never read

    monkeypatch.setattr(align, 'estimate_offset',
                        lambda midi, audio: {'ok': True, 'offset': 0.25,
                                             'confidence': 0.9,
                                             'method': 'test'})
    saved = {}
    monkeypatch.setattr(align, 'save_offsets',
                        lambda data, value: saved.update(value))

    res = eng.offset(piece, force=True)

    assert res['ok'] is True
    assert res['offset'] == 0.25
    assert res['cached'] is False
    assert saved['song']['at'] > 0              # the line that used to crash
    assert saved['song']['piece'] == 'song'
