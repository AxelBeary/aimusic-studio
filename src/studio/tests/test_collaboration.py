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


def assert_only_review_changed(music, baseline):
    current = files_under(music.root)
    snapshots = list((music.data / 'reviews').glob('*/proposals.json'))
    assert len(snapshots) == 1
    key = snapshots[0].relative_to(music.root)
    assert current.pop(key) != baseline.get(key)
    assert current == {k: v for k, v in baseline.items() if k != key}


def test_proposal_and_rejection_write_only_review_state(origin, music):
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
    assert_only_review_changed(music, baseline)

    for _ in range(2):
        status, body = decide(origin, proposal_id, 'reject')
        assert status == 200 and body['ok'] is True, body
        rejected = body['proposal']
        assert rejected['id'] == proposal_id and rejected['status'] == 'rejected'
        assert_only_review_changed(music, baseline)
    client_error(decide(origin, proposal_id, 'accept'), {409})
    assert proposal_detail(origin, proposal_id)['status'] == 'rejected'
    assert get(origin, '/api/history?id=song') == history
    assert_only_review_changed(music, baseline)


def test_accept_saves_one_reopenable_version_and_remembers_decision(music):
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
        assert queue['ok'] is True
        assert [(p['id'], p['status']) for p in queue['proposals']] == [(proposal_id, 'accepted')]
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
        payload['patch']['track_edits'] = [{'index': 0, 'channel': 99}]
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
    assert_only_review_changed(music, baseline)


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


def test_overlapping_same_pitch_notes_are_editable(tmp_path):
    """Overlapping same-pitch notes are editable and stay independent.

    This used to assert the opposite: the writer refused any id in an overlap
    group because the reader and the writer paired the events differently.
    With one shared pairing rule (edit.scan_track) there is nothing to
    reconcile, so each note can be edited on its own.
    """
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
    notes = doc['tracks'][0]['notes']
    assert len(notes) == 2, 'both overlapping notes must survive parsing'
    first, second = notes[0], notes[1]
    assert first[4] != second[4], 'overlapping notes need distinct ids'

    from studio.edit import save_patch
    out = tmp_path / 'out.mid'
    save_patch(source, {'updates': [{'id': first[4], 'velocity': 99}]}, out)
    assert out.exists()
    after = midi.build(out)['tracks'][0]['notes']
    by_id = {n[4]: n for n in after}
    # the edited note changed, the other one did not
    assert by_id[first[4]][3] == 99
    assert by_id[second[4]][3] == second[3]
    # editing one note of an overlap group must not drop the other
    assert len(after) == 2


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



def test_patch_migrates_sample_bindings_with_the_new_version(origin, music):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    binding = {'source': 'samples/kick.wav', 'gain': 1.0}
    server.project.save_bindings(music.data, 'song', {old_id: binding})
    status, result = request(origin, '/api/patch', {
        'piece': 'song', 'base': doc['proposal_rev'],
        'patch': {'updates': [{'id': old_id, 'pitch': 62}]}})
    assert status == 200, result
    new_id = result['id_map'][old_id]
    assert new_id != old_id
    assert server.project.load_bindings(music.data, result['piece_id']) == {
        new_id: binding}


def test_patch_drops_bindings_for_deleted_notes(origin, music):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    server.project.save_bindings(music.data, 'song', {old_id: {'gain': 1.0}})
    status, result = request(origin, '/api/patch', {
        'piece': 'song', 'base': doc['proposal_rev'],
        'patch': {'deletes': [old_id]}})
    assert status == 200, result
    assert result['deleted_ids'] == [old_id]
    assert server.project.load_bindings(music.data, result['piece_id']) == {}



def test_accepting_a_proposal_migrates_bindings(origin, music):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    binding = {'source': 'samples/snare.wav', 'gain': 0.5}
    server.project.save_bindings(music.data, 'song', {old_id: binding})
    prop = propose(origin, {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 're-pitch',
        'patch': {'updates': [{'id': old_id, 'pitch': 62}]}})
    status, result = decide(origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    accepted = result['proposal']
    saved_doc = get(origin, '/api/piece/' + quote(accepted['piece_id']))
    new_id = next(n[4] for t in saved_doc['tracks'] for n in t['notes']
                  if n[2] == 62)
    assert server.project.load_bindings(music.data, accepted['piece_id']) == {
        new_id: binding}



def test_patch_all_deleted_bindings_writes_no_sidecar(origin, music):
    doc = get(origin, '/api/piece/song')
    ids = [n[4] for t in doc['tracks'] for n in t['notes']]
    server.project.save_bindings(
        music.data, 'song', {nid: {'gain': 1.0} for nid in ids})
    status, result = request(origin, '/api/patch', {
        'piece': 'song', 'base': doc['proposal_rev'],
        'patch': {'deletes': ids}})
    assert status == 200, result
    assert server.project.load_bindings(music.data, result['piece_id']) == {}
    assert not list((music.data / 'projects').glob('edits_*.json'))


def test_unplaceable_bindings_are_reported_not_dropped(origin, music):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    unknown = '0:999:60:0:0'
    server.project.save_bindings(music.data, 'song', {
        old_id: {'gain': 1.0}, unknown: {'gain': 2.0}})
    status, result = request(origin, '/api/patch', {
        'piece': 'song', 'base': doc['proposal_rev'],
        'patch': {'updates': [{'id': old_id, 'pitch': 62}]}})
    assert status == 200, result
    new_id = result['id_map'][old_id]
    assert result['orphan_bindings'] == {unknown: {'gain': 2.0}}
    assert server.project.load_bindings(music.data, result['piece_id']) == {
        new_id: {'gain': 1.0}}




@pytest.fixture
def zero_origin(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Zero')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_off', note=60, velocity=0, time=0))
    track.append(mido.Message('note_on', note=64, velocity=80, time=480))
    track.append(mido.Message('note_off', note=64, velocity=0, time=240))
    mid.save(tmp_path / 'zero.mid')
    paths = Paths(tmp_path, tmp_path / DATA_DIR_NAME, None, None)
    with running_studio(paths) as url:
        yield url


def test_accepting_a_pitch_change_keeps_zero_length(zero_origin):
    doc = get(zero_origin, '/api/piece/zero')
    zero = next(n for t in doc['tracks'] for n in t['notes'] if n[6] == 0)
    prop = propose(zero_origin, {
        'piece': 'zero', 'base': doc['proposal_rev'], 'summary': 're-pitch',
        'patch': {'updates': [{'id': zero[4], 'pitch': 62}]}})
    status, result = decide(zero_origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    saved = get(zero_origin, '/api/piece/' + quote(result['proposal']['piece_id']))
    changed = next(n for t in saved['tracks'] for n in t['notes'] if n[2] == 62)
    assert changed[6] == 0


def test_accept_response_reports_orphan_bindings(origin, music):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    unknown = '0:999:60:0:0'
    server.project.save_bindings(music.data, 'song', {
        old_id: {'gain': 1.0}, unknown: {'gain': 2.0}})
    prop = propose(origin, {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 're-pitch',
        'patch': {'updates': [{'id': old_id, 'pitch': 62}]}})
    status, result = decide(origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    accepted = result['proposal']
    assert accepted['orphan_bindings'] == {unknown: {'gain': 2.0}}
    assert server.project.load_bindings(music.data, accepted['piece_id']) == {
        n[4]: {'gain': 1.0}
        for t in get(origin, '/api/piece/' + quote(accepted['piece_id']))['tracks']
        for n in t['notes'] if n[2] == 62}


def test_binding_sidecar_rolls_back_when_publication_fails(origin, music, monkeypatch):
    doc = get(origin, '/api/piece/song')
    old_id = doc['tracks'][0]['notes'][0][4]
    server.project.save_bindings(music.data, 'song', {old_id: {'gain': 1.0}})
    def fail_link(*args, **kwargs):
        raise OSError('simulated lineage failure')

    monkeypatch.setattr(server.project, 'link', fail_link)
    status, _ = request(origin, '/api/patch', {
        'piece': 'song', 'base': doc['proposal_rev'],
        'patch': {'updates': [{'id': old_id, 'pitch': 62}]}})
    assert status == 500
    assert list(music.edits.glob('*.mid')) == []
    assert server.project.load_bindings(music.data, 'song') == {
        old_id: {'gain': 1.0}}
    assert not list((music.data / 'projects').glob('edits_*.json'))



def test_propose_track_edit_and_accept(origin):
    doc = get(origin, '/api/piece/song')
    track = doc['tracks'][0]
    prop = propose(origin, {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'rename track',
        'patch': {'track_edits': [{'index': track['index'], 'name': 'Keys',
                                   'program': 4}]}})
    assert prop['preview']['track_changes'][0]['index'] == track['index']
    status, result = decide(origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    saved = get(origin, '/api/piece/' + quote(result['proposal']['piece_id']))
    changed = next(t for t in saved['tracks'] if t['index'] == track['index'])
    assert changed['name'] == 'Keys' and changed['program'] == 4
    assert saved['note_count'] == doc['note_count']



def test_propose_meta_tempo_and_accept(origin):
    doc = get(origin, '/api/piece/song')
    prop = propose(origin, {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'slow it down',
        'patch': {'meta_edits': {'tempo': [{'tick': 0, 'bpm': 90}]}}})
    assert prop['preview']['meta_changes']['tempo']['before_bpm'] == 120
    assert prop['preview']['meta_changes']['tempo']['after_bpm'] == 90
    status, result = decide(origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    saved = get(origin, '/api/piece/' + quote(result['proposal']['piece_id']))
    assert round(saved['tempos'][0][1]) == 90


def test_proposal_meta_noop_is_rejected(origin):
    doc = get(origin, '/api/piece/song')
    bpm = doc['tempos'][0][1]
    status, result = request(origin, '/api/proposals', {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'same tempo',
        'patch': {'meta_edits': {'tempo': [{'tick': 0, 'bpm': bpm}]}}})
    assert status == 400 and 'no audible, track, CC or meta changes' in result['detail']


def test_propose_cc_edit_and_accept(origin):
    doc = get(origin, '/api/piece/song')
    track = doc['tracks'][0]
    prop = propose(origin, {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'lower volume',
        'patch': {'cc_edits': [{'index': track['index'], 'controller': 7,
                                'points': [[0, 80]]}]}})
    assert prop['preview']['cc_changes'][0]['controller'] == '7'
    status, result = decide(origin, prop['id'], 'accept')
    assert status == 200 and result['ok'] is True, result
    saved = get(origin, '/api/piece/' + quote(result['proposal']['piece_id']))
    changed = next(t for t in saved['tracks'] if t['index'] == track['index'])
    assert changed['volume'] == 80



def test_proposal_meta_malformed_entries_are_rejected(origin):
    doc = get(origin, '/api/piece/song')
    bad_patches = [
        {'meta_edits': {'tempo': [123]}},
        {'meta_edits': {'markers': [None]}},
        {'meta_edits': {'tempo': [{'tick': 0}]}},
        {'meta_edits': {'tempo': [{'tick': 0, 'bpm': 0}]}},
        {'meta_edits': {'time_signatures': [{'numerator': 3, 'denominator': 0}]}},
        {'meta_edits': {'key_signatures': [{'fifths': 9}]}},
    ]
    for patch in bad_patches:
        status, result = request(origin, '/api/proposals', {
            'piece': 'song', 'base': doc['proposal_rev'],
            'summary': 'bad meta', 'patch': patch})
        assert status == 400, (patch, result)
    assert get(origin, '/api/proposals')['proposals'] == []

def test_proposal_meta_and_cc_validation(origin):
    doc = get(origin, '/api/piece/song')
    bad_meta = request(origin, '/api/proposals', {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'bad key',
        'patch': {'meta_edits': {'swing': []}}})
    assert bad_meta[0] == 400
    bad_cc = request(origin, '/api/proposals', {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'bad cc',
        'patch': {'cc_edits': [{'index': 0, 'controller': 200,
                                'points': [[0, 1]]}]}})
    assert bad_cc[0] == 400

def test_proposal_track_edit_noop_is_rejected(origin):
    doc = get(origin, '/api/piece/song')
    track = doc['tracks'][0]
    status, result = request(origin, '/api/proposals', {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'same',
        'patch': {'track_edits': [{'index': track['index'],
                                   'program': track['program']}]}})
    assert status == 400 and 'no audible, track, CC or meta changes' in result['detail']


def test_proposal_track_edit_ranges_are_checked(origin):
    doc = get(origin, '/api/piece/song')
    status, result = request(origin, '/api/proposals', {
        'piece': 'song', 'base': doc['proposal_rev'], 'summary': 'bad channel',
        'patch': {'track_edits': [{'index': 0, 'channel': 99}]}})
    assert status == 400 and 'channel must be an integer in 0..15' in result['detail']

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
@pytest.fixture
def overlap_origin(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    track = mid.add_track('Pair')
    track.append(mido.Message('note_on', note=60, velocity=80, time=0))
    track.append(mido.Message('note_on', note=60, velocity=70, time=0))
    track.append(mido.Message('note_off', note=60, time=240))
    track.append(mido.Message('note_off', note=60, time=240))
    mid.save(tmp_path / 'pair.mid')
    paths = Paths(tmp_path, tmp_path / DATA_DIR_NAME, None, None)
    with running_studio(paths) as url:
        yield url


def test_moving_an_existing_overlap_pair_is_allowed(overlap_origin):
    # rev-cowrite O-1: the old guard keyed overlap by absolute onset tick, so
    # moving a pair that was already overlapping looked like a new overlap.
    doc = get(overlap_origin, '/api/piece/pair')
    notes = doc['tracks'][0]['notes']
    assert len(notes) == 2
    patch = {'updates': [{'id': n[4], 'start_tick': n[5] + 480,
                          'duration_ticks': n[6]} for n in notes]}
    status, result = request(overlap_origin, '/api/proposals', {
        'piece': 'pair', 'base': doc['proposal_rev'],
        'summary': 'move the whole overlap pair', 'patch': patch})
    assert status == 201, result


@pytest.fixture
def two_track_origin(tmp_path):
    mid = mido.MidiFile(ticks_per_beat=480)
    lead = mid.add_track('Lead')
    lead.append(mido.Message('note_on', note=60, velocity=80, time=0))
    lead.append(mido.Message('note_off', note=60, time=480))
    mid.add_track('Pad')
    mid.save(tmp_path / 'two.mid')
    paths = Paths(tmp_path, tmp_path / DATA_DIR_NAME, None, None)
    with running_studio(paths) as url:
        yield url


def test_cross_track_new_overlap_is_rejected(two_track_origin):
    # rev-cowrite O-2: same channel/pitch on another track still sounds
    # together, so the peak must be compared across the whole file.
    doc = get(two_track_origin, '/api/piece/two')
    status, result = request(two_track_origin, '/api/proposals', {
        'piece': 'two', 'base': doc['proposal_rev'],
        'summary': 'add an overlapping note on another track',
        'patch': {'adds': [{'track': 1, 'start_tick': 120,
                            'duration_ticks': 240, 'pitch': 60,
                            'velocity': 70}]}})
    assert status == 400 and 'overlapping notes' in result['detail']
    assert get(two_track_origin, '/api/proposals')['proposals'] == []

