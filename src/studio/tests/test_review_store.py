"""Restart, corruption, and interrupted writes in the local review queues."""
import hashlib
import io
import json
from dataclasses import replace

import mido
import pytest

from studio import annotations, review_store
from studio.annotations import AnnotationStore
from studio.collaboration import Proposal, stage
from studio.review_store import ReviewStore


def _proposal(uid, status='pending'):
    midi = mido.MidiFile()
    track = midi.add_track('Lead')
    track.append(mido.Message('note_on', note=60, velocity=74))
    track.append(mido.Message('note_off', note=60, time=240))
    data = io.BytesIO()
    midi.save(file=data)
    source = data.getvalue()
    base = hashlib.sha256(source).hexdigest()
    raw, counts, preview, changes = stage(source, {'adds': [
        {'track': 0, 'start_tick': 480, 'duration_ticks': 240, 'pitch': 64, 'velocity': 72},
    ]})
    info = {'id': uid, 'piece': 'song', 'base': base, 'status': status, 'title': 'Lead',
            'summary': '第二拍加音', 'counts': counts, 'preview': preview, 'listen_start': 0.25}
    return Proposal(info, base, raw, changes)


def _fail_replace(src, dst):
    raise OSError('simulated replace failure')


def test_over_capacity_cannot_restore_a_queue_that_cannot_be_saved(tmp_path, monkeypatch):
    store = ReviewStore(tmp_path)
    store.save_proposals({'p': _proposal('p')})
    prior = store.path.read_bytes()
    monkeypatch.setattr(review_store, 'MAX_PENDING', 0)
    with pytest.raises(ValueError, match='capacity'):
        store.load_proposals()
    assert prior == store.path.read_bytes()


def test_missing_title_rejected_before_approval(tmp_path):
    store = ReviewStore(tmp_path)
    proposal = _proposal('p')
    del proposal.info['title']
    with pytest.raises(ValueError, match='metadata'):
        store.save_proposals({'p': proposal})
    assert not store.path.exists()


def test_idle_queues_do_not_create_files(tmp_path):
    data = tmp_path / 'reviews' / 'root'
    store = ReviewStore(data)
    assert store.load_proposals() == {}
    store.save_proposals({})
    markers = AnnotationStore(data_dir=data)
    assert markers.list() == []
    assert markers.context()['pending_count'] == 0
    with pytest.raises(ValueError):
        markers.create('song', start_tick=-1)
    AnnotationStore().create('song', comment='session only')
    assert not data.exists()


def test_restart_preserves_candidates_and_discards_decided_raw(tmp_path):
    store = ReviewStore(tmp_path)
    queued = {'z': _proposal('z'), 'a': _proposal('a', 'accepted'),
              'b': _proposal('b', 'rejected')}
    store.save_proposals(queued)
    recovered = ReviewStore(tmp_path).load_proposals()
    assert list(recovered) == list(queued)
    assert recovered['z'] == queued['z']
    assert recovered['z'].raw.startswith(b'MThd')
    assert recovered['z'].id_changes['id_map'] and recovered['z'].id_changes['added_ids']
    for uid in ('a', 'b'):
        assert recovered[uid] == replace(queued[uid], raw=b'')
    rows = json.loads(store.path.read_bytes())['items']
    assert [row['info']['id'] for row in rows if 'raw' in row] == ['z']
    store.save_proposals({})
    assert store.load_proposals() == {}


def test_markers_restore_context_version_and_decision(tmp_path):
    markers = AnnotationStore(tmp_path)
    first = markers.create('song', comment='轻一点', note_ids=['x'], start_tick=240)
    aid = first['id']
    markers.update(aid, comment='再轻一点', context={'note_count': 1})
    done = markers.decide(aid, action='complete', request_version=2, note='已调整')
    other = markers.create('other', comment='保留')
    reloaded = AnnotationStore(tmp_path)
    assert reloaded.list() == [other, done]
    assert reloaded.context()['markers'][0]['id'] == other['id']
    assert reloaded.decide(aid, action='complete', request_version=2) == done
    reopened = reloaded.update(aid, comment='第一拍也轻一点')
    assert reopened['request_version'] == 3 and reopened['completion'] is None
    assert AnnotationStore(tmp_path).list('song', 'pending') == [reopened]


@pytest.mark.parametrize('name', ['annotations.json', 'proposals.json'])
@pytest.mark.parametrize('invalid', [b'{', b'{}', b'\xff'])
def test_corrupt_snapshot_is_reported_and_left_intact(tmp_path, name, invalid):
    path = tmp_path / name
    path.write_bytes(invalid)
    with pytest.raises(ValueError, match=name):
        if name == 'annotations.json':
            AnnotationStore(tmp_path)
        else:
            ReviewStore(tmp_path).load_proposals()
    assert path.read_bytes() == invalid


def test_valid_json_with_modified_candidate_is_rejected(tmp_path):
    store = ReviewStore(tmp_path)
    store.save_proposals({'p': _proposal('p')})
    doc = json.loads(store.path.read_bytes())
    doc['items'][0]['raw'] = 'AAAA'
    store.path.write_bytes(json.dumps(doc).encode())
    with pytest.raises(ValueError, match='checksum'):
        store.load_proposals()


def test_proposal_write_failure_keeps_previous_snapshot(tmp_path, monkeypatch):
    store = ReviewStore(tmp_path)
    queued = {'p': _proposal('p')}
    store.save_proposals(queued)
    with monkeypatch.context() as patch:
        patch.setattr(review_store.os, 'replace', _fail_replace)
        with pytest.raises(OSError, match='replace failure'):
            store.save_proposals({})
    assert list(tmp_path.iterdir()) == [store.path]
    assert store.load_proposals() == queued


def test_marker_failed_mutations_do_not_change_memory_or_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(annotations, 'MAX_PENDING', 1)
    markers = AnnotationStore(tmp_path)
    prior = markers.create('song', comment='keep')
    aid = prior['id']
    with monkeypatch.context() as patch:
        patch.setattr(review_store.os, 'replace', _fail_replace)
        assert markers.update(aid, comment='keep') == prior
        with pytest.raises(OSError, match='replace failure'):
            markers.create('song', comment='would evict prior')
        with pytest.raises(OSError, match='replace failure'):
            markers.update(aid, comment='different')
        with pytest.raises(OSError, match='replace failure'):
            markers.decide(aid, action='dismiss')
    assert markers.list() == [prior] == AnnotationStore(tmp_path).list()
    assert list(tmp_path.iterdir()) == [tmp_path / 'annotations.json']
    dismissed = markers.decide(aid, action='dismiss')
    assert AnnotationStore(tmp_path).get(aid) == dismissed
