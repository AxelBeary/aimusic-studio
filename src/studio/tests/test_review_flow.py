"""Cross restart and API contracts for local listening sessions."""
import base64

import pytest

from studio import library, server

from .test_collaboration import (
    decide,
    get,
    proposal_body,
    proposal_detail,
    propose,
    request,
    running_studio,
)
from .test_collaboration import music as music


def test_restore_feedback_and_two_alternatives(music):
    original = (music.root / 'song.mid').read_bytes()
    with running_studio(music) as url:
        status, body = request(url, '/api/annotations', dict(
            piece='song', comment='这拍踩空', start_tick=0, end_tick=480))
        assert status == 201, body
        mark = body['annotation']
        payload = proposal_body(url)
        a = propose(url, payload)
        b = propose(url, {**payload, 'patch': {'track_edits': [{'index': 0, 'program': 4}]}})
        assert decide(url, a['id'], 'reject')[0] == 200
    with running_studio(music) as url:
        assert get(url, '/api/annotations?piece=song')['annotations'] == [mark]
        assert proposal_detail(url, a['id'])['status'] == 'rejected'
        assert proposal_detail(url, b['id']) == b
        status, accepted = decide(url, b['id'], 'accept')
        assert status == 200, accepted
    with running_studio(music) as url:
        assert decide(url, b['id'], 'accept') == (200, accepted)
        assert len(get(url, '/api/history?id=song')['versions']) == 1
    assert (music.root / 'song.mid').read_bytes() == original
    assert len(list(music.edits.glob('*.mid'))) == 1


def test_review_cannot_become_a_stale_or_silent_comparison(music, monkeypatch):
    with running_studio(music) as url:
        payload = proposal_body(url)
        payload['patch'] = {'cc_edits': [{'index': 0, 'controller': 7, 'points': [[0, 60]]}]}
        p = propose(url, payload)
        endpoint = '/api/proposals/audio'
        data = {'id': p['id'], 'start': 0, 'seconds': 8}
        def compare(**changes):
            return request(url, endpoint, {**data, **changes}, headers={'Origin': url})
        assert compare()[0] == 503
        music.fluidsynth = music.root / 'fs'
        music.soundfont = music.root / 'sample.sf2'
        assert compare(start=-1)[0] == compare(seconds=True)[0] == 400
        original = music.root / 'song.mid'
        def render(a, b, fs, sf, **kwargs):
            assert a == original.read_bytes() and a != b
            assert kwargs == {'start': 0, 'seconds': 8}
            return b'first', b'second'
        monkeypatch.setattr(server.review_audio, 'render_pair', render)
        status, result = compare()
        assert status == 200 and result['soundfont'] == 'sample.sf2'
        assert [base64.b64decode(result[k]) for k in ('before', 'after')] == [b'first', b'second']
        def change_during_render(*args, **kwargs):
            original.write_bytes(original.read_bytes() + b'changed')
            return b'first', b'second'
        monkeypatch.setattr(server.review_audio, 'render_pair', change_during_render)
        assert compare()[0] == 409
        assert decide(url, p['id'], 'accept')[0] == 409
        assert not list(music.edits.glob('*.mid'))


@pytest.mark.parametrize('patch', [
    {'track_edits': [{'index': 0, 'program': 73}]},
    {'cc_edits': [{'index': 0, 'controller': 7, 'points': [[0, 55]]}]},
])
def test_shared_melody_without_soundfont(music, patch):
    with running_studio(music) as url:
        p = propose(url, {**proposal_body(url), 'patch': patch})
        data = {'id': p['id'], 'sketch': 'melody'}
        endpoint = '/api/proposals/audio'
        status, result = request(url, endpoint, data, headers={'Origin': url})
        assert status == 200 and [n[2] for n in result['notes']] == [60, 64]
        (music.root / 'song.mid').write_bytes(b'changed')
        assert request(url, endpoint, data, headers={'Origin': url})[0] == 409


def test_marker_context_commits_once_or_not_at_all(music, monkeypatch):
    writes = []
    original = server.annotations.write_snapshot

    def capture(path, items):
        writes.append(items)
        if len(writes) == 1:
            raise OSError('disk full')
        return original(path, items)

    monkeypatch.setattr(server.annotations, 'write_snapshot', capture)
    with running_studio(music) as url:
        body = dict(piece='song', comment='听这一拍', start_tick=0, end_tick=240)
        assert request(url, '/api/annotations', body)[0] == 500
        assert get(url, '/api/annotations?piece=song')['annotations'] == []
        status, result = request(url, '/api/annotations', body)
        assert status == 201 and len(writes) == 2
        aid = result['annotation']['id']
        assert request(url, '/api/annotations', dict(body, id=aid, end_tick=480))[0] == 200
        assert len(writes) == 3 and all(row[0]['context'] for row in writes)
    with running_studio(music) as url:
        items = get(url, '/api/annotations?piece=song')['annotations']
        assert len(items) == 1 and items[0]['end_tick'] == 480 and items[0]['request_version'] == 2


def test_orphaned_pending_proposal_can_be_dismissed(music):
    with running_studio(music) as url:
        p = propose(url, proposal_body(url))
    (music.root / 'song.mid').rename(music.root / 'moved.mid')
    with running_studio(music) as url:
        assert decide(url, p['id'], 'accept')[0] == 409
        assert decide(url, p['id'], 'reject')[0] == 200
    assert not list(music.edits.glob('*.mid'))
    assert (music.root / 'moved.mid').exists()


def test_review_write_failure_rolls_back_acceptance(music, monkeypatch):
    with running_studio(music) as url:
        p = propose(url, proposal_body(url))
    app = server.App(music, library.discover(music.root))
    def fail(_):
        raise OSError('disk full')
    monkeypatch.setattr(app.reviews, 'save_proposals', fail)
    with pytest.raises(OSError, match='disk full'):
        app.decide(p['id'], 'accept')
    assert app.proposal_list(p['id'])['proposal'] == p
    assert not list(music.edits.glob('*.mid'))
    assert list(app.by_id) == ['song']
    with running_studio(music) as url:
        assert proposal_detail(url, p['id']) == p
        assert get(url, '/api/history?id=song')['versions'] == []
        assert decide(url, p['id'], 'accept')[0] == 200
