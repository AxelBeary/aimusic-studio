"""Exercise Studio's co-writing contract over real loopback HTTP."""

import json
import os
import threading
from contextlib import contextmanager
from http.client import HTTPConnection
from urllib.parse import quote, urlencode, urlsplit

import mido
import pytest

from studio import library, midi, server
from studio.config import DATA_DIR_NAME, Paths


@pytest.fixture
def music(tmp_path):
    midi = mido.MidiFile(ticks_per_beat=480)
    track = midi.add_track('Piano')
    track.append(mido.MetaMessage('set_tempo', tempo=500000))
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, time=240))
    track.append(mido.Message('note_on', note=64, velocity=90, time=240))
    track.append(mido.Message('note_off', note=64, time=240))
    midi.save(tmp_path / 'song.mid')
    return Paths(tmp_path, tmp_path / DATA_DIR_NAME, None, None)


@contextmanager
def running_studio(paths):
    with server.serve(paths, library.discover(paths.root), port=0) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{httpd.server_port}'
        finally:
            httpd.shutdown()
            thread.join(timeout=5)


@pytest.fixture
def origin(music):
    with running_studio(music) as url:
        yield url


def request(origin, path, payload=None, *, headers=None):
    addr = urlsplit(origin)
    conn = HTTPConnection(addr.hostname, addr.port, timeout=10)
    try:
        if payload is None:
            conn.request('GET', path)
        else:
            conn.request('POST', path, body=json.dumps(payload),
                         headers={'Content-Type': 'application/json', **(headers or {})})
        response = conn.getresponse()
        body = response.read()
        if response.headers.get_content_type() == 'application/json':
            return response.status, json.loads(body)
        assert response.status >= 400, (response.status, body)
        return response.status, body
    finally:
        conn.close()


def get(origin, path):
    status, body = request(origin, path)
    assert status == 200, body
    return body


def proposal_body(origin):
    doc = get(origin, '/api/piece/song')
    first, second = doc['tracks'][0]['notes']
    assert doc['rev'] and doc['proposal_rev'] and doc['note_count'] == 2
    return {
        'piece': 'song',
        'base': doc['proposal_rev'],
        'rev': doc['rev'],
        'summary': 'Change the opening pitch and replace the second note',
        'patch': {
            'updates': [{'id': first[4], 'pitch': 62, 'velocity': 88}],
            'deletes': [second[4]],
            'adds': [{'track': 0, 'start_tick': 960, 'duration_ticks': 240,
                      'pitch': 67, 'velocity': 100}],
        },
    }


def propose(origin, payload):
    status, body = request(origin, '/api/proposals', payload)
    assert status == 201 and body['ok'] is True, body
    proposal = body['proposal']
    assert proposal['id'] and proposal['status'] == 'pending'
    assert proposal['piece'] == payload['piece']
    return proposal


def proposal_detail(origin, proposal_id):
    body = get(origin, '/api/proposals?' + urlencode({'id': proposal_id}))
    assert body['ok'] is True
    return body['proposal']


def decide(origin, proposal_id, decision, *, headers=None):
    return request(origin, '/api/proposals/decision',
                   {'id': proposal_id, 'decision': decision},
                   headers={'Origin': origin, **(headers or {})})


def files_under(root):
    return {path.relative_to(root): path.read_bytes()
            for path in root.rglob('*') if path.is_file()}


def client_error(result, statuses):
    status, body = result
    assert status in statuses, (status, body)
    if isinstance(body, dict):
        assert body.get('ok') is not True


def test_proposal_preview_and_rejection_write_no_files(origin, music):
    payload = proposal_body(origin)
    history = get(origin, '/api/history?id=song')
    baseline = files_under(music.root)
    assert len([path for path in baseline if path.suffix == '.mid']) == 1
    queue = get(origin, '/api/proposals')
    assert queue['ok'] is True and queue['proposals'] == []

    proposal = propose(origin, payload)
    proposal_id = proposal['id']
    assert sorted(proposal['preview']['before']) == [
        [0.0, 0.25, 60, 80], [0.5, 0.25, 64, 90],
    ]
    assert sorted(proposal['preview']['after']) == [
        [0.0, 0.25, 62, 88], [1.0, 0.25, 67, 100],
    ]
    queue = get(origin, '/api/proposals')
    assert queue['ok'] is True
    assert [(p['id'], p['status']) for p in queue['proposals']] == [(proposal_id, 'pending')]
    detail = proposal_detail(origin, proposal_id)
    assert detail['id'] == proposal_id and detail['status'] == 'pending'
    assert detail['preview'] == proposal['preview']
    assert files_under(music.root) == baseline

    for _ in range(2):
        status, body = decide(origin, proposal_id, 'reject')
        assert status == 200 and body['ok'] is True, body
        rejected = body['proposal']
        assert rejected['id'] == proposal_id and rejected['status'] == 'rejected'
        assert files_under(music.root) == baseline
    client_error(decide(origin, proposal_id, 'accept'), {409})
    assert proposal_detail(origin, proposal_id)['status'] == 'rejected'
    assert get(origin, '/api/history?id=song') == history
    assert files_under(music.root) == baseline


def test_accept_saves_one_reopenable_version_and_queue_is_session_local(music):
    source = music.root / 'song.mid'
    source_before = source.read_bytes()
    with running_studio(music) as origin:
        payload = proposal_body(origin)
        baseline = set(music.root.rglob('*.mid'))
        assert baseline == {source}
        assert get(origin, '/api/history?id=song')['versions'] == []
        proposal_id = propose(origin, payload)['id']
        status, body = decide(origin, proposal_id, 'accept')
        assert status == 200 and body['ok'] is True, body
        proposal = body['proposal']
        assert proposal['id'] == proposal_id and proposal['status'] == 'accepted'
        saved_id = proposal['piece_id']
        assert saved_id and saved_id != 'song'
        saved_files = set(music.root.rglob('*.mid'))
        assert baseline < saved_files and len(saved_files - baseline) == 1
        assert source.read_bytes() == source_before

        status, body = decide(origin, proposal_id, 'accept')
        assert status == 200 and body['ok'] is True, body
        assert body['proposal']['status'] == 'accepted'
        assert body['proposal']['piece_id'] == saved_id
        client_error(decide(origin, proposal_id, 'reject'), {409})
        assert set(music.root.rglob('*.mid')) == saved_files
        assert source.read_bytes() == source_before
        assert get(origin, '/api/rev')['files']['song'] == payload['rev']
        assert proposal_detail(origin, proposal_id)['status'] == 'accepted'
        history = get(origin, '/api/history?id=song')
        assert history['source'] == 'song'
        assert [version['piece_id'] for version in history['versions']] == [saved_id]

    with running_studio(music) as reopened_origin:
        queue = get(reopened_origin, '/api/proposals')
        assert queue['ok'] is True and queue['proposals'] == []
        history_by_version = get(reopened_origin, '/api/history?' + urlencode({'id': saved_id}))
        assert history_by_version == history
        saved = get(reopened_origin, '/api/piece/' + quote(saved_id, safe=''))
        assert saved['id'] == saved_id and saved['rev'] and saved['note_count'] == 2
        assert [row[:4] for row in saved['tracks'][0]['notes']] == [
            [0.0, 0.25, 62, 88], [1.0, 0.25, 67, 100],
        ]


def test_stale_base_cannot_submit_or_accept(origin, music):
    payload = proposal_body(origin)
    proposal_id = propose(origin, payload)['id']
    source = music.root / 'song.mid'
    changed = mido.MidiFile(source)
    changed.tracks[0].append(mido.MetaMessage('marker', text='External revision'))
    changed.save(source)
    assert get(origin, '/api/rev')['files']['song'] != payload['base']
    baseline = files_under(music.root)

    client_error(request(origin, '/api/proposals', payload), {400, 409, 422})
    queue = get(origin, '/api/proposals')
    assert [p['id'] for p in queue['proposals']] == [proposal_id]
    client_error(decide(origin, proposal_id, 'accept'), {409})
    assert get(origin, '/api/history?id=song')['versions'] == []
    assert files_under(music.root) == baseline


@pytest.mark.parametrize('invalid', ['missing-base', 'update-id', 'delete-id', 'track-edit'])
def test_invalid_proposals_leave_queue_and_files_unchanged(origin, music, invalid):
    payload = proposal_body(origin)
    baseline = files_under(music.root)
    if invalid == 'missing-base':
        del payload['base']
    elif invalid == 'update-id':
        payload['patch']['updates'][0]['id'] = '99:99'
    elif invalid == 'delete-id':
        payload['patch']['deletes'] = ['99:99']
    else:
        payload['patch']['track_edits'] = [{'index': 0, 'name': 'Strings'}]
    client_error(request(origin, '/api/proposals', payload), {400, 409, 422})
    queue = get(origin, '/api/proposals')
    assert queue['ok'] is True and queue['proposals'] == []
    assert files_under(music.root) == baseline


@pytest.mark.parametrize('headers', [
    {'Origin': 'http://localhost:1'},
    {'Content-Type': 'text/plain'},
], ids=['cross-origin', 'non-json'])
def test_decision_requires_same_origin_json(origin, music, headers):
    payload = proposal_body(origin)
    proposal_id = propose(origin, payload)['id']
    baseline = files_under(music.root)
    client_error(decide(origin, proposal_id, 'accept', headers=headers), {400, 403, 415})
    assert proposal_detail(origin, proposal_id)['status'] == 'pending'
    assert files_under(music.root) == baseline

    status, body = decide(origin, proposal_id, 'reject')
    assert status == 200 and body['ok'] is True, body
    assert body['proposal']['status'] == 'rejected'
    assert files_under(music.root) == baseline


def test_decision_accepts_same_origin_on_registered_non_loopback_host(origin):
    payload = proposal_body(origin)
    proposal_id = propose(origin, payload)['id']
    addr = urlsplit(origin)
    host = f'192.0.2.44:{addr.port}'
    status, body = decide(origin, proposal_id, 'accept',
                          headers={'Origin': f'http://{host}', 'Host': host})
    assert status == 200 and body['proposal']['status'] == 'accepted'


def test_cached_piece_revision_tracks_exact_midi_bytes(origin, music):
    before = get(origin, '/api/piece/song')
    source = music.root / 'song.mid'
    old_stat = source.stat()
    replacement = mido.MidiFile(source)
    next(e for e in replacement.tracks[0] if e.type == 'note_on').note = 61
    alternate = music.root / 'replacement.mid'
    replacement.save(alternate)
    assert alternate.stat().st_size == old_stat.st_size
    alternate.replace(source)
    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    after = get(origin, '/api/piece/song')
    assert after['rev'] == before['rev']  # stat token intentionally stays cheap
    assert after['proposal_rev'] != before['proposal_rev']
    assert after['tracks'][0]['notes'][0][2] == 61
    body = proposal_body(origin)
    body['base'] = before['proposal_rev']
    client_error(request(origin, '/api/proposals', body), {409})


@pytest.mark.parametrize('next_decision', ['accept', 'reject'])
def test_accept_recovers_after_lineage_write_failure(origin, music, monkeypatch, next_decision):
    proposal_id = propose(origin, proposal_body(origin))['id']
    original = server.project.link
    calls = {'n': 0}

    def fail_once(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise OSError('simulated lineage disk failure')
        return original(*args, **kwargs)

    monkeypatch.setattr(server.project, 'link', fail_once)
    status, _ = decide(origin, proposal_id, 'accept')
    assert status == 500
    assert proposal_detail(origin, proposal_id)['status'] == 'pending'
    assert list(music.edits.glob('*.mid')) == []
    monkeypatch.setattr(server.project, 'link', original)
    status, body = decide(origin, proposal_id, next_decision)
    assert status == 200
    history = get(origin, '/api/history?id=song')
    if next_decision == 'reject':
        assert body['proposal']['status'] == 'rejected'
        assert history['versions'] == []
        assert list(music.edits.glob('*.mid')) == []
    else:
        assert body['proposal']['status'] == 'accepted'
        assert [v['piece_id'] for v in history['versions']] == [body['proposal']['piece_id']]


def test_note_edit_refuses_ambiguous_overlapping_same_pitch(tmp_path):
    source = tmp_path / 'overlap.mid'
    mid = mido.MidiFile(ticks_per_beat=480)
    tr = mid.add_track('Overlap')
    tr.extend([
        mido.Message('note_on', note=60, velocity=80, time=0),
        mido.Message('note_on', note=60, velocity=70, time=120),
        mido.Message('note_off', note=60, velocity=0, time=120),
        mido.Message('note_off', note=60, velocity=0, time=240),
    ])
    mid.save(source)
    doc = midi.build(source)
    first = doc['tracks'][0]['notes'][0]
    from studio.edit import save_patch
    second = doc['tracks'][0]['notes'][1]
    with pytest.raises(ValueError, match='overlap ambiguously'):
        save_patch(source, {'updates': [{'id': first[4], 'pitch': 62}]}, tmp_path / 'out.mid')
    with pytest.raises(ValueError, match='overlap ambiguously'):
        save_patch(source, {'updates': [{'id': second[4], 'duration_ticks': 600}]},
                   tmp_path / 'out-second.mid')
    assert not (tmp_path / 'out.mid').exists()
    assert not (tmp_path / 'out-second.mid').exists()


def test_browser_patch_rejects_same_stat_replacement(origin, music):
    before = get(origin, '/api/piece/song')
    source = music.root / 'song.mid'
    old_stat = source.stat()
    changed = mido.MidiFile(source)
    next(e for e in changed.tracks[0] if e.type == 'note_on').note = 61
    replacement = music.root / 'same-stat.mid'
    changed.save(replacement)
    assert replacement.stat().st_size == old_stat.st_size
    replacement.replace(source)
    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    status, body = request(origin, '/api/patch', {
        'piece': 'song', 'base': before['proposal_rev'],
        'patch': {'updates': [{'id': before['tracks'][0]['notes'][0][4], 'velocity': 99}]},
    })
    assert status == 409 and body['error'] == 'conflict'
    assert list(music.edits.glob('*.mid')) == []


def test_proposal_rejects_new_overlapping_note(origin):
    body = proposal_body(origin)
    body['patch'] = {'adds': [{'track': 0, 'start_tick': 120,
                               'duration_ticks': 480, 'pitch': 60, 'velocity': 70}]}
    status, result = request(origin, '/api/proposals', body)
    assert status == 400 and 'overlapping notes' in result['detail']
    assert get(origin, '/api/proposals')['proposals'] == []


def test_normal_patch_publication_failure_rolls_back_file_and_history(origin, music, monkeypatch):
    body = proposal_body(origin)
    original = server.project.link
    calls = {'n': 0}

    def fail_once(*args, **kwargs):
        calls['n'] += 1
        if calls['n'] == 1:
            raise OSError('simulated lineage failure')
        return original(*args, **kwargs)

    monkeypatch.setattr(server.project, 'link', fail_once)
    status, _ = request(origin, '/api/patch', {
        'piece': body['piece'], 'base': body['base'], 'patch': body['patch']})
    assert status == 500
    assert list(music.edits.glob('*.mid')) == []
    assert get(origin, '/api/history?id=song')['versions'] == []
    monkeypatch.setattr(server.project, 'link', original)
    status, result = request(origin, '/api/patch', {
        'piece': body['piece'], 'base': body['base'], 'patch': body['patch']})
    assert status == 200 and result['ok'] is True
    assert len(list(music.edits.glob('*.mid'))) == 1


def test_delete_and_add_same_tick_is_safe(origin):
    body = proposal_body(origin)
    old_id = body['patch']['updates'][0]['id']
    body['patch'] = {'deletes': [old_id], 'adds': [{'track': 0, 'start_tick': 0,
                                                    'duration_ticks': 240,
                                                    'pitch': 62, 'velocity': 80}]}
    status, result = request(origin, '/api/proposals', body)
    assert status == 201, result
