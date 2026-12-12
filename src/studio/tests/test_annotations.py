"""Tests for the annotation (marker) store and its agent context."""
import sys
from pathlib import Path

import mido
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from studio import annotations, midi  # noqa: E402


def _doc():
    mid = mido.MidiFile(ticks_per_beat=480)
    meta = mido.MidiTrack()
    mid.tracks.append(meta)
    meta.append(mido.MetaMessage('set_tempo', tempo=mido.bpm2tempo(120), time=0))
    meta.append(mido.MetaMessage('time_signature', numerator=4, denominator=4, time=0))
    lead = mido.MidiTrack()
    mid.tracks.append(lead)
    lead.append(mido.MetaMessage('track_name', name='Lead', time=0))
    for pitch in (60, 62, 64, 65):
        lead.append(mido.Message('note_on', note=pitch, velocity=90, time=0))
        lead.append(mido.Message('note_off', note=pitch, velocity=0, time=480))
    chords = mido.MidiTrack()
    mid.tracks.append(chords)
    chords.append(mido.MetaMessage('track_name', name='Chords', time=0))
    for pitch in (48, 52, 55):
        chords.append(mido.Message('note_on', note=pitch, velocity=64, time=0))
        chords.append(mido.Message('note_off', note=pitch, velocity=0, time=1920))
    return midi.document(mid)


def test_build_context_is_musical_not_a_note_dump():
    doc = _doc()
    ids = [n[4] for t in doc['tracks'] for n in t['notes'] if t['index'] == 1]
    ctx = annotations.build_context(doc, ids, 0, 1920, 1)
    assert ctx['key']['root_name'] == 'C' and ctx['key']['ok']
    assert ctx['bar_beat']['start'] == [1, 1]
    assert ctx['note_count'] == 4
    assert ctx['track']['index'] == 1
    assert ctx['chords'] and ctx['chords'][0]['label']
    assert 'degree_histogram' in ctx


def test_create_list_get():
    store = annotations.AnnotationStore()
    a = store.create('song', comment='too busy here', note_ids=['0:1'],
                     start_tick=0, end_tick=480, track=0)
    assert a['status'] == 'pending' and a['request_version'] == 1
    assert store.get(a['id'])['comment'] == 'too busy here'
    assert [x['id'] for x in store.list('song')] == [a['id']]
    assert [x['id'] for x in store.list('song', 'pending')] == [a['id']]
    assert store.list('song', 'completed') == []
    assert store.list('other') == []


def test_version_bumps_only_when_instruction_changes():
    store = annotations.AnnotationStore()
    a = store.create('song', comment='x', start_tick=0, end_tick=480)
    assert store.update(a['id'], comment='y')['request_version'] == 2
    # context is a snapshot, not an instruction
    assert store.update(a['id'], context={'key': 'C'})['request_version'] == 2
    assert store.update(a['id'], end_tick=960)['request_version'] == 3


def test_complete_needs_the_current_version():
    store = annotations.AnnotationStore()
    a = store.create('song', comment='x', start_tick=0, end_tick=480)
    done = store.decide(a['id'], action='complete', request_version=1)
    assert done['status'] == 'completed'
    assert store.decide(a['id'], action='complete', request_version=1)['status'] == 'completed'
    with pytest.raises(annotations.ConflictError):
        store.decide(a['id'], action='complete', request_version=2)
    # a new instruction reopens it
    reopened = store.update(a['id'], comment='new ask')
    assert reopened['status'] == 'pending' and reopened['completion'] is None
    assert reopened['request_version'] == 2


def test_dismiss_is_terminal_but_idempotent():
    store = annotations.AnnotationStore()
    a = store.create('song', comment='x')
    assert store.decide(a['id'], action='dismiss')['status'] == 'dismissed'
    assert store.decide(a['id'], action='dismiss')['status'] == 'dismissed'
    with pytest.raises(annotations.ConflictError):
        store.decide(a['id'], action='complete', request_version=a['request_version'])


def test_validation_rejects_bad_input():
    store = annotations.AnnotationStore()
    with pytest.raises(ValueError):
        store.create('', comment='x')
    with pytest.raises(ValueError):
        store.create('song', comment='x', start_tick=-1)
    with pytest.raises(ValueError):
        store.create('song', comment='x', start_tick=100, end_tick=10)
    with pytest.raises(ValueError):
        store.create('song', comment='x', time_space='bogus')
    with pytest.raises(ValueError):
        store.create('song', comment='x' * 4001)
    a = store.create('song', comment='x')
    with pytest.raises(ValueError):
        store.update(a['id'], nonsense=1)
    with pytest.raises(KeyError):
        store.get('missing')


def test_limits_trim_the_queue():
    store = annotations.AnnotationStore()
    for i in range(annotations.MAX_PENDING + 5):
        store.create('song', comment=f'n{i}')
    assert len(store.list('song', 'pending')) == annotations.MAX_PENDING
    for a in store.list('song', 'pending'):
        store.decide(a['id'], action='dismiss')
    for i in range(annotations.MAX_FINISHED + 5):
        store.create('song', comment=f'm{i}')
        store.decide(store.list('song', 'pending')[0]['id'], action='dismiss')
    assert len([a for a in store.list('song') if a['status'] != 'pending']) <= annotations.MAX_FINISHED


def test_context_budget_never_claims_complete():
    store = annotations.AnnotationStore()
    for i in range(5):
        store.create('song', comment=('long ' * 200) + str(i))
    tight = store.context('song', budget=300)
    assert tight['complete'] is False and tight['markers'] == []
    again = store.context('song', budget=300)
    assert again['unchanged'] is True and again['complete'] is False
    roomy = store.context('song', budget=annotations.CONTEXT_BUDGET)
    assert roomy['complete'] is True and len(roomy['markers']) == 5
    with pytest.raises(ValueError):
        store.context('song', budget=10)


def test_context_lists_only_pending():
    store = annotations.AnnotationStore()
    keep = store.create('song', comment='keep')
    drop = store.create('song', comment='drop')
    store.decide(drop['id'], action='dismiss')
    ids = [m['id'] for m in store.context('song')['markers']]
    assert ids == [keep['id']]
