"""HTTP API tests — the browser talks to exactly these endpoints.

Runs the real ThreadingHTTPServer on an ephemeral port against a temp library,
so a regression in routing or JSON shape fails here before it reaches the UI.
"""
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import library, server  # noqa: E402
from studio.config import resolve  # noqa: E402


def build_midi(path):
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
        tr.append(mido.Message('note_on', note=pitch, velocity=90, time=start - sum(
            m.time for m in tr)))
        tr.append(mido.Message('note_off', note=pitch, velocity=0, time=240))
    # the deltas above are fiddly; rebuild cleanly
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
        events.append((start, 1, pitch, 90))
        events.append((start + 240, 0, pitch, 0))
    events.sort(key=lambda e: (e[0], e[1]))
    prev = 0
    for tick, on, pitch, vel in events:
        tr.append(mido.Message('note_on' if on else 'note_off', note=pitch,
                               velocity=vel if on else 0, time=tick - prev))
        prev = tick
    mid.save(str(path))
    return path


@pytest.fixture(scope='module')
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp('music')
    build_midi(root / 'song.mid')
    paths = resolve(root)
    pieces = library.discover(paths.root)
    srv = server.serve(paths, pieces, port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    yield f'http://127.0.0.1:{port}', srv
    srv.shutdown()
    srv.server_close()


def get(base_url, path):
    with urllib.request.urlopen(base_url + path, timeout=30) as r:
        return json.loads(r.read().decode())


def post(base_url, path, obj):
    req = urllib.request.Request(base_url + path,
                                 data=json.dumps(obj).encode(),
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def test_health_and_pieces(base):
    url, _ = base
    h = get(url, '/api/health')
    assert h['ok'] and h['pieces'] == 1
    pieces = get(url, '/api/pieces')
    assert pieces[0]['id'] == 'song'


def test_piece_document(base):
    url, _ = base
    doc = get(url, '/api/piece/song')
    assert doc['note_count'] == 3
    assert doc['tracks'][0]['name'] == 'Lead'
    assert doc['tracks'][0]['program'] == 0
    assert doc['rev']


def test_instruments_and_ops(base):
    url, _ = base
    inst = get(url, '/api/instruments')
    assert len(inst['programs']) == 128 and len(inst['drums']) == 47
    ops = {o['name'] for o in get(url, '/api/ops')['ops']}
    assert {'transpose', 'quantize', 'swing', 'snap_to_scale'} <= ops


def test_transform_endpoint(base):
    url, _ = base
    notes = [{'id': '0:1', 'pitch': 60, 'start_tick': 0, 'duration_ticks': 240,
              'velocity': 90, 'track': 0, 'channel': 0}]
    st, res = post(url, '/api/transform', {'op': 'transpose',
                                           'params': {'semitones': 12},
                                           'notes': notes})
    assert st == 200 and res['ok']
    assert res['notes'][0]['pitch'] == 72


def test_patch_writes_new_file_and_registers_it(base):
    url, _ = base
    doc = get(url, '/api/piece/song')
    st, res = post(url, '/api/patch', {
        'piece': 'song',
        'patch': {'adds': [{'track': 0, 'start_tick': 1920,
                            'duration_ticks': 240, 'pitch': 72, 'velocity': 80}]},
        'base': doc['rev'],
    })
    assert st == 200 and res['ok'] and res['added'] == 1
    assert 'edits' in res['path']
    new_doc = get(url, '/api/piece/' + urllib.parse.quote(res['piece_id']))
    assert new_doc['note_count'] == 4
    # source untouched
    assert get(url, '/api/piece/song')['note_count'] == 3


def test_patch_conflict_returns_409(base):
    url, _ = base
    st, res = post(url, '/api/patch', {
        'piece': 'song',
        'patch': {'updates': [{'id': '0:1', 'velocity': 50}]},
        'base': 'stale-rev',
    })
    assert st == 409 and res['error'] == 'conflict'
    assert res['current_rev']


def test_concurrent_saves_keep_distinct_versions(base):
    url, _ = base
    doc = get(url, '/api/piece/song')
    requests = [{
        'piece': 'song', 'base': doc['rev'],
        'patch': {'adds': [{'track': 1, 'start_tick': 1920 + i * 480,
                            'duration_ticks': 240, 'pitch': 72 + i,
                            'velocity': 80}]},
    } for i in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda body: post(url, '/api/patch', body), requests))

    assert [status for status, _ in results] == [200, 200]
    saved = [res for _, res in results]
    assert saved[0]['path'] != saved[1]['path']
    assert all(Path(res['path']).is_file() for res in saved)
    history = get(url, '/api/history?id=song')
    assert {v['piece_id'] for v in history['versions']} >= {
        res['piece_id'] for res in saved}


def test_out_dir_prefix_sibling_is_rejected(base):
    url, _ = base
    root = Path(get(url, '/api/health')['root'])
    sibling = root.with_name(root.name + '-outside')
    st, res = post(url, '/api/patch', {
        'piece': 'song',
        'patch': {'adds': [{'track': 1, 'start_tick': 1920,
                            'duration_ticks': 240, 'pitch': 72, 'velocity': 80}]},
        'base': get(url, '/api/piece/song')['rev'],
        'out': {'dir': str(sibling)},
    })
    assert st == 400 and 'inside the music root' in res['detail']
    assert not sibling.exists()


def test_key_and_chord_endpoints(base):
    url, _ = base
    res = post(url, '/api/key', {'piece': 'song'})[1]
    assert res['ok'] and 'root_name' in res and 'scale' in res
    st, chord = post(url, '/api/chord', {'spec': 'Cmaj7', 'start_tick': 0})
    assert st == 200 and chord['pitches'] == [60, 64, 67, 71]
    assert len(chord['notes']) == 4


def test_bad_chord_is_400(base):
    url, _ = base
    st, res = post(url, '/api/chord', {'spec': 'H#zz'})
    assert st == 400 and res['error'] == 'bad chord'


def test_rev_endpoint(base):
    url, _ = base
    res = get(url, '/api/rev')
    assert 'rev' in res and 'song' in res['files']


def test_upload_registers_import(base, tmp_path):
    url, _ = base
    src = build_midi(tmp_path / 'dropped.mid')
    raw = src.read_bytes()
    req = urllib.request.Request(url + '/api/upload?name=dropped.mid', data=raw,
                                 headers={'Content-Type': 'application/octet-stream'})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.loads(r.read().decode())
    assert res['ok'] and res['bytes'] == len(raw)
    doc = get(url, '/api/piece/' + urllib.parse.quote(res['piece_id']))
    assert doc['note_count'] == 3
