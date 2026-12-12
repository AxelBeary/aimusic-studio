# -*- coding: utf-8 -*-
# HTTP-level sample binding tests (server + sidecar + file streaming).
import json
import threading
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import mido
import pytest

from studio import library, server
from studio.config import DATA_DIR_NAME, Paths


@pytest.fixture
def studio(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Lead')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=240))
    mid.save(tmp_path / 'song.mid')
    (tmp_path / 'samples').mkdir()
    (tmp_path / 'samples' / 'kick.wav').write_bytes(b'RIFF-fake-wav')
    (tmp_path / 'samples' / 'note.txt').write_text('nope', encoding='utf-8')
    paths = Paths(tmp_path, tmp_path / DATA_DIR_NAME, None, None)
    with server.serve(paths, library.discover(paths.root), port=0) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{httpd.server_port}'
        finally:
            httpd.shutdown()
            thread.join(timeout=5)


def _conn(origin, method, path, payload=None):
    addr = urlsplit(origin)
    conn = HTTPConnection(addr.hostname, addr.port, timeout=10)
    try:
        body = None if payload is None else json.dumps(payload)
        conn.request(method, path, body=body,
                     headers={'Content-Type': 'application/json'} if body else {})
        response = conn.getresponse()
        data = response.read()
        if response.headers.get_content_type() == 'application/json':
            return response.status, json.loads(data)
        return response.status, data
    finally:
        conn.close()


def _note_id(origin):
    status, doc = _conn(origin, 'GET', '/api/piece/song')
    assert status == 200, doc
    return doc, next(n[4] for t in doc['tracks'] for n in t['notes'])


def test_bind_sample_exposes_url_and_streams_bytes(studio):
    doc, note_id = _note_id(studio)
    status, result = _conn(studio, 'POST', '/api/sample-bindings', {
        'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav',
        'gain': 0.5, 'pitch_shift_semitones': 12, 'loop': False})
    assert status == 200 and result['ok'] is True, result
    binding = result['binding']
    assert binding['pitch_shift_semitones'] == 12 and binding['gain'] == 0.5
    status, listed = _conn(studio, 'GET', '/api/sample-bindings?' + urlencode({'piece': 'song'}))
    assert status == 200 and note_id in listed['bindings']
    status, piece = _conn(studio, 'GET', '/api/piece/song')
    assert piece['sample_bindings'][note_id]['url'] == binding['url']
    status, raw = _conn(studio, 'GET', binding['url'])
    assert status == 200 and raw == b'RIFF-fake-wav'


def test_binding_rejects_escape_extension_and_unknown_note(studio):
    doc, note_id = _note_id(studio)
    cases = [
        {'piece': 'song', 'note_id': note_id, 'source': '../secret.wav'},
        {'piece': 'song', 'note_id': note_id, 'source': 'samples/note.txt'},
        {'piece': 'song', 'note_id': '0:999:99:0:0', 'source': 'samples/kick.wav'},
        {'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav', 'gain': 5},
    ]
    for body in cases:
        status, result = _conn(studio, 'POST', '/api/sample-bindings', body)
        assert status == 400, (body, result)
    status, listed = _conn(studio, 'GET', '/api/sample-bindings?piece=song')
    assert listed['bindings'] == {}



def test_loop_and_remove_require_real_booleans(studio):
    doc, note_id = _note_id(studio)
    status, _ = _conn(studio, 'POST', '/api/sample-bindings', {
        'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav',
        'loop': 'false'})
    assert status == 400
    _conn(studio, 'POST', '/api/sample-bindings', {
        'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav'})
    status, _ = _conn(studio, 'POST', '/api/sample-bindings',
                      {'piece': 'song', 'note_id': note_id, 'remove': 'false'})
    assert status == 400
    status, listed = _conn(studio, 'GET', '/api/sample-bindings?piece=song')
    assert note_id in listed['bindings'], 'a non-boolean remove must not delete'


def test_removing_an_unbound_note_writes_no_sidecar(studio):
    _doc, note_id = _note_id(studio)
    status, result = _conn(studio, 'POST', '/api/sample-bindings',
                           {'piece': 'song', 'note_id': note_id, 'remove': True})
    assert status == 200 and result['removed'] is False, result
    root = Path(_conn(studio, 'GET', '/api/health')[1]['root'])
    assert not list((root / DATA_DIR_NAME / 'projects').glob('*.json'))


def test_missing_sample_file_returns_404(studio):
    doc, note_id = _note_id(studio)
    status, result = _conn(studio, 'POST', '/api/sample-bindings', {
        'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav'})
    assert status == 200
    root = Path(_conn(studio, 'GET', '/api/health')[1]['root'])
    (root / 'samples' / 'kick.wav').unlink()
    status, _raw = _conn(studio, 'GET', result['binding']['url'])
    assert status == 404




def test_list_sources_only_audio_under_root(tmp_path):
    from studio import samples
    (tmp_path / 'samples').mkdir()
    (tmp_path / 'samples' / 'kick.wav').write_bytes(b'RIFF')
    (tmp_path / 'samples' / 'pad.ogg').write_bytes(b'OggS')
    (tmp_path / 'samples' / 'notes.txt').write_text('x')
    (tmp_path / 'samples' / 'sub').mkdir()
    (tmp_path / 'samples' / 'sub' / 'snare.mp3').write_bytes(b'ID3')
    files = samples.list_sources(tmp_path)
    assert files == ['samples/kick.wav', 'samples/pad.ogg', 'samples/sub/snare.mp3']

def test_remove_binding_removes_url(studio):
    doc, note_id = _note_id(studio)
    _conn(studio, 'POST', '/api/sample-bindings', {
        'piece': 'song', 'note_id': note_id, 'source': 'samples/kick.wav'})
    status, result = _conn(studio, 'POST', '/api/sample-bindings',
                           {'piece': 'song', 'note_id': note_id, 'remove': True})
    assert status == 200 and result['ok'] is True
    status, listed = _conn(studio, 'GET', '/api/sample-bindings?piece=song')
    assert listed['bindings'] == {}
    status, _raw = _conn(studio, 'GET', '/api/sample?' + urlencode({
        'piece': 'song', 'note': note_id}))
    assert status == 404
