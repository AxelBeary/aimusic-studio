"""HTTP API tests — the browser talks to exactly these endpoints.

Lock/cache contract: a cached settings value must never outlive a concurrent
save (TOCTOU, rev-studio-ui R1); the stale-settings cases below pin that.
Caveat recorded by the reviewer: the wait below is a 0.5s bound, so on a very
slow box the old implementation could still pass — treat a red as real, a
green as "not disproven".
Review trail: docs/governance/reviews/STUDIO-RESIDUALS__rev-studio__复核报告-r2.md

Runs the real ThreadingHTTPServer on an ephemeral port against a temp library,
so a regression in routing or JSON shape fails here before it reaches the UI.
"""
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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


def test_patch_returns_the_note_id_mapping(base):
    url, _ = base
    doc = get(url, '/api/piece/song')
    old_id = [n[4] for t in doc['tracks'] for n in t['notes']][0]
    st, res = post(url, '/api/patch', {
        'piece': 'song',
        'patch': {'updates': [{'id': old_id, 'pitch': 61}]},
        'base': doc['rev'],
    })
    assert st == 200 and res['ok']
    assert set(res) >= {'id_map', 'added_ids', 'deleted_ids'}
    assert res['id_map'][old_id] != old_id
    assert res['added_ids'] == [] and res['deleted_ids'] == []
    new_doc = get(url, '/api/piece/' + urllib.parse.quote(res['piece_id']))
    new_ids = [n[4] for t in new_doc['tracks'] for n in t['notes']]
    assert res['id_map'][old_id] in new_ids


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






def test_import_audio_and_sample_info(base):
    import io
    import wave
    url, srv = base
    root = srv.app.paths.root
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b'\x00\x00' * 80)
    raw = buf.getvalue()

    def send(name, body):
        req = urllib.request.Request(url + '/api/import-sample?name=' + name,
                                     data=body,
                                     headers={'Content-Type': 'application/octet-stream'})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    status, body = send('kick.wav', raw)
    assert status == 200 and body['source'] == 'samples/kick.wav'
    assert (root / 'samples' / 'kick.wav').read_bytes() == raw
    status, body = send('kick.wav', raw)
    assert status == 200 and body['source'] == 'samples/kick-1.wav'
    assert send('notes.txt', b'x')[0] == 400
    info = get(url, '/api/sample-info?source=samples/kick.wav')
    assert info['ok'] is True
    assert info['duration_sec'] == 0.01 and info['sample_rate'] == 8000
    try:
        get(url, '/api/sample-info?source=samples/nope.wav')
        raise AssertionError('missing sample should be 404')
    except urllib.error.HTTPError as e:
        assert e.code == 404
    status, body = send('empty.wav', b'')
    assert status == 400 and body['error'] == 'empty file'
    assert not (root / 'samples' / 'empty.wav').exists()

def test_track_sample_binding_list_stream_and_remove(base):
    url, srv = base
    root = srv.app.paths.root
    (root / 'samples').mkdir(exist_ok=True)
    sample = root / 'samples' / 'kick.wav'
    sample.write_bytes(b'RIFF-track-sample')
    assert 'samples/kick.wav' in get(url, '/api/samples')['files']
    payload = {'piece': 'song', 'track': 1, 'source': 'samples/kick.wav',
               'root_pitch': 60, 'gain': 0.5, 'loop': False}
    status, body = post(url, '/api/track-samples', payload)
    assert status == 200 and body['binding']['root_pitch'] == 60
    assert 'track=1' in body['binding']['url']
    listed = get(url, '/api/track-samples?piece=song')['bindings']
    assert listed['1']['source'] == 'samples/kick.wav'
    doc = get(url, '/api/piece/song')
    assert doc['track_samples']['1']['gain'] == 0.5
    with urllib.request.urlopen(url + body['binding']['url'], timeout=30) as r:
        assert r.read() == b'RIFF-track-sample'
    status, body = post(url, '/api/track-samples',
                        {'piece': 'song', 'track': 1, 'remove': True})
    assert status == 200 and body['removed'] is True
    status, body = post(url, '/api/track-samples',
                        {'piece': 'song', 'track': 1, 'remove': True})
    assert body['removed'] is False
    assert post(url, '/api/track-samples',
                {'piece': 'song', 'track': 99, 'source': 'samples/kick.wav'})[0] == 400
    assert post(url, '/api/track-samples', payload)[0] == 200
    assert post(url, '/api/track-samples',
                {'piece': 'song', 'track': '1', 'remove': True})[0] == 400
    assert '1' in get(url, '/api/track-samples?piece=song')['bindings']
    assert post(url, '/api/track-samples',
                {'piece': 'song', 'track': 1, 'source': 'samples/kick.txt'})[0] == 400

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


def test_save_settings_refreshes_sibling_edits_of_the_same_source(tmp_path, monkeypatch):
    """settings 按源文件存：同源的多份另存必须一起刷新（rev-studio-ui 残留 A）。"""
    from studio import project

    app = server.App(resolve(str(tmp_path / "lib")), [])
    app.cache["edits/x"] = {"id": "edits/x", "settings": {"filterProgram": "Old"}}
    app.cache["edits/y"] = {"id": "edits/y", "settings": {"filterProgram": "Old"}}
    monkeypatch.setattr(project, "source_of", lambda data, pid: "alpha")
    monkeypatch.setattr(
        project, "save_settings", lambda data, root, s: {"settings": dict(s)})
    app.save_settings("edits/x", {"filterProgram": "Piano"})
    assert app.cache["edits/x"]["settings"]["filterProgram"] == "Piano"
    assert app.cache["edits/y"]["settings"]["filterProgram"] == "Piano", (
        "同源的另一份另存缓存没刷新：会读到旧设置")


def test_load_does_not_cache_stale_settings_when_save_races(tmp_path, monkeypatch):
    """load() 读完 history 后若保存落地，旧 settings 不得覆盖刚刷新的缓存（TOCTOU）。"""
    from studio import project

    root = tmp_path / "lib"
    root.mkdir(parents=True, exist_ok=True)
    build_midi(root / "song.mid")
    paths = resolve(root)
    app = server.App(paths, library.discover(paths.root))
    original = project.history
    read = threading.Event()
    release = threading.Event()

    def gated_history(data_dir, piece_id, *args, **kwargs):
        doc = original(data_dir, piece_id, *args, **kwargs)
        if threading.current_thread().name == "load-race":
            read.set()                    # 已经读到（旧）settings
            assert release.wait(5), "load() 线程没有被放行"
        return doc                        # 再把这份旧值交给 load() 去写缓存

    monkeypatch.setattr(project, "history", gated_history)
    failures = []

    def run_load():
        try:
            app.load("song")
        except BaseException as exc:  # pragma: no cover - 由断言报告
            failures.append(exc)

    loader = threading.Thread(target=run_load, name="load-race")
    loader.start()
    assert read.wait(5), "load() 没有读到 history"

    save_done = threading.Event()

    def run_save():
        app.save_settings("song", {"filterProgram": "Piano"})
        save_done.set()

    saver = threading.Thread(target=run_save, name="save-race")
    saver.start()
    # 旧实现：save_settings 不上锁，0.5s 内完成并把缓存刷成 Piano；
    # 新实现：两者共用一把锁，saver 必须等 load() 放行后才动。
    save_done.wait(0.5)
    release.set()
    loader.join(5)
    saver.join(5)

    assert not failures, failures
    assert not loader.is_alive() and not saver.is_alive(), "读写线程没有退出"
    assert app.cache["song"]["settings"] == {"filterProgram": "Piano"}, (
        "load() 把保存前的旧 settings 写回缓存：TOCTOU 未修好")
